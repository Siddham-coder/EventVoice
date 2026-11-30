"""Secure Wispr Flow OAuth credential storage and browser authorization coordinator."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from pydantic import AnyUrl

from mcp import ClientSession
from mcp.client.auth import AuthorizationCodeResult, OAuthClientProvider, TokenStorage
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

from app.config import settings
from app.database import db_session, row_to_dict, utc_now_iso

logger = logging.getLogger(__name__)


def _get_fernet() -> Fernet:
    """Return a Fernet cipher backed by EVENTVOICE_SECRET_KEY or a persistent local key file."""
    if settings.secret_key:
        digest = hashlib.sha256(settings.secret_key.encode("utf-8")).digest()
        return Fernet(base64.urlsafe_b64encode(digest))

    key_path: Path = settings.data_dir / ".token_key"
    if key_path.exists():
        key_bytes = key_path.read_bytes().strip()
    else:
        key_bytes = Fernet.generate_key()
        key_path.write_bytes(key_bytes)
        try:
            key_path.chmod(0o600)
        except OSError:
            pass
    return Fernet(key_bytes)


def _encrypt_json(data: dict[str, Any] | None) -> str | None:
    if data is None:
        return None
    raw = json.dumps(data).encode("utf-8")
    return _get_fernet().encrypt(raw).decode("utf-8")


def _decrypt_json(token_str: str | None) -> dict[str, Any] | None:
    if not token_str:
        return None
    try:
        raw = _get_fernet().decrypt(token_str.encode("utf-8"))
        return json.loads(raw.decode("utf-8"))
    except (InvalidToken, json.JSONDecodeError):
        logger.warning("Failed to decrypt stored Wispr credential payload; ignoring stale record.")
        return None


class DatabaseTokenStorage(TokenStorage):
    """Encrypted SQLite-backed TokenStorage implementation for mcp.client.auth.OAuthClientProvider."""

    def __init__(self, db_path: Path | None = None) -> None:
        self._db_path = db_path

    async def get_tokens(self) -> OAuthToken | None:
        with db_session(self._db_path) as conn:
            row = conn.execute("SELECT tokens_json FROM wispr_config WHERE id = 1").fetchone()
        if not row or not row["tokens_json"]:
            return None
        payload = _decrypt_json(row["tokens_json"])
        if not payload:
            return None
        try:
            return OAuthToken.model_validate(payload)
        except Exception:
            return None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        encrypted = _encrypt_json(tokens.model_dump(mode="json"))
        with db_session(self._db_path) as conn:
            conn.execute(
                "UPDATE wispr_config SET tokens_json = ? WHERE id = 1",
                (encrypted,),
            )

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        with db_session(self._db_path) as conn:
            row = conn.execute("SELECT client_info_json FROM wispr_config WHERE id = 1").fetchone()
        if not row or not row["client_info_json"]:
            return None
        payload = _decrypt_json(row["client_info_json"])
        if not payload:
            return None
        try:
            return OAuthClientInformationFull.model_validate(payload)
        except Exception:
            return None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        encrypted = _encrypt_json(client_info.model_dump(mode="json"))
        with db_session(self._db_path) as conn:
            conn.execute(
                "UPDATE wispr_config SET client_info_json = ? WHERE id = 1",
                (encrypted,),
            )


def get_wispr_config_row(db_path: Path | None = None) -> dict[str, Any]:
    """Read the server-side wispr_config row."""
    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM wispr_config WHERE id = 1").fetchone()
    return row_to_dict(row) or {
        "mcp_server_url": settings.wispr_mcp_server_url,
        "discovered_tools_json": "[]",
        "connection_status": "wispr_not_connected",
        "last_verified_at": None,
        "last_error": None,
    }


def update_wispr_server_url(server_url: str, db_path: Path | None = None) -> str:
    """Update MCP server URL and clear server-bound credentials if URL changed."""
    cleaned = server_url.strip().rstrip("/")
    current = get_wispr_config_row(db_path)
    with db_session(db_path) as conn:
        if current.get("mcp_server_url") != cleaned:
            conn.execute(
                """
                UPDATE wispr_config
                SET mcp_server_url = ?,
                    client_info_json = NULL,
                    tokens_json = NULL,
                    discovered_tools_json = '[]',
                    connection_status = 'wispr_not_connected',
                    last_error = NULL
                WHERE id = 1
                """,
                (cleaned,),
            )
        else:
            conn.execute("UPDATE wispr_config SET mcp_server_url = ? WHERE id = 1", (cleaned,))
    return cleaned


def clear_wispr_credentials(db_path: Path | None = None) -> None:
    """Disconnect Wispr by clearing stored OAuth tokens and reset status."""
    with db_session(db_path) as conn:
        conn.execute(
            """
            UPDATE wispr_config
            SET tokens_json = NULL,
                discovered_tools_json = '[]',
                connection_status = 'wispr_not_connected',
                last_error = NULL
            WHERE id = 1
            """
        )


def set_wispr_status(
    status: str,
    *,
    last_error: str | None = None,
    tools: list[dict[str, Any]] | None = None,
    verified: bool = False,
    db_path: Path | None = None,
) -> None:
    """Persist Wispr connection state and optionally discovered tools."""
    with db_session(db_path) as conn:
        if tools is not None and verified:
            conn.execute(
                """
                UPDATE wispr_config
                SET connection_status = ?,
                    last_error = ?,
                    discovered_tools_json = ?,
                    last_verified_at = ?
                WHERE id = 1
                """,
                (status, last_error, json.dumps(tools), utc_now_iso()),
            )
        elif tools is not None:
            conn.execute(
                """
                UPDATE wispr_config
                SET connection_status = ?,
                    last_error = ?,
                    discovered_tools_json = ?
                WHERE id = 1
                """,
                (status, last_error, json.dumps(tools)),
            )
        elif verified:
            conn.execute(
                """
                UPDATE wispr_config
                SET connection_status = ?,
                    last_error = ?,
                    last_verified_at = ?
                WHERE id = 1
                """,
                (status, last_error, utc_now_iso()),
            )
        else:
            conn.execute(
                """
                UPDATE wispr_config
                SET connection_status = ?,
                    last_error = ?
                WHERE id = 1
                """,
                (status, last_error),
            )


async def get_public_wispr_status(db_path: Path | None = None) -> dict[str, Any]:
    """Return safe, non-secret Wispr connection details for the frontend."""
    row = get_wispr_config_row(db_path)
    storage = DatabaseTokenStorage(db_path)
    tokens = await storage.get_tokens()
    tools = json.loads(row.get("discovered_tools_json") or "[]")
    pending = oauth_coordinator.pending_auth_summary()
    return {
        "mcp_server_url": row.get("mcp_server_url") or settings.wispr_mcp_server_url,
        "connection_status": row.get("connection_status") or "wispr_not_connected",
        "connected": row.get("connection_status") == "wispr_connected" and tokens is not None,
        "has_tokens": tokens is not None,
        "token_scope": tokens.scope if tokens else None,
        "has_refresh_token": bool(tokens and tokens.refresh_token),
        "discovered_tools_count": len(tools),
        "discovered_tools": tools,
        "last_verified_at": row.get("last_verified_at"),
        "last_error": row.get("last_error"),
        "oauth_pending": pending,
    }


@dataclass
class _PendingOAuthSession:
    server_url: str
    redirect_uri: str
    authorization_url: str | None = None
    redirect_event: asyncio.Event = field(default_factory=asyncio.Event)
    callback_event: asyncio.Event = field(default_factory=asyncio.Event)
    callback_result: AuthorizationCodeResult | None = None
    callback_error: str | None = None
    flow_task: asyncio.Task[Any] | None = None
    completed: bool = False
    error: str | None = None
    tools: list[dict[str, Any]] = field(default_factory=list)


class WisprOAuthCoordinator:
    """Coordinates browser-based OAuth authorization for the FastAPI web backend."""

    def __init__(self) -> None:
        self._session: _PendingOAuthSession | None = None
        self._lock = asyncio.Lock()

    def pending_auth_summary(self) -> dict[str, Any] | None:
        if not self._session or self._session.completed:
            return None
        return {
            "authorization_url": self._session.authorization_url,
            "redirect_uri": self._session.redirect_uri,
            "waiting_for_browser": bool(self._session.authorization_url and not self._session.callback_event.is_set()),
        }

    def build_oauth_provider(
        self,
        server_url: str,
        redirect_uri: str,
        storage: DatabaseTokenStorage,
        redirect_handler: Any = None,
        callback_handler: Any = None,
    ) -> OAuthClientProvider:
        return OAuthClientProvider(
            server_url=server_url,
            client_metadata=OAuthClientMetadata(
                client_name="EventVoice Newsroom",
                redirect_uris=[AnyUrl(redirect_uri)],
                scope=settings.wispr_oauth_scopes,
            ),
            storage=storage,
            redirect_handler=redirect_handler,
            callback_handler=callback_handler,
        )

    async def start_connect(self, server_url: str, redirect_uri: str) -> dict[str, Any]:
        """Start connection & OAuth flow if needed; returns status or authorization_url."""
        async with self._lock:
            if self._session and self._session.flow_task and not self._session.flow_task.done():
                self._session.flow_task.cancel()

            session_state = _PendingOAuthSession(server_url=server_url, redirect_uri=redirect_uri)
            self._session = session_state
            storage = DatabaseTokenStorage()

            async def on_redirect(auth_url: str) -> None:
                session_state.authorization_url = auth_url
                session_state.redirect_event.set()

            async def on_callback() -> AuthorizationCodeResult:
                try:
                    await asyncio.wait_for(session_state.callback_event.wait(), timeout=300.0)
                except asyncio.TimeoutError as exc:
                    raise RuntimeError("Timed out waiting for Wispr browser OAuth authorization (5 minutes).") from exc
                if session_state.callback_error:
                    raise RuntimeError(session_state.callback_error)
                if not session_state.callback_result:
                    raise RuntimeError("No OAuth authorization code received.")
                return session_state.callback_result

            async def _run_connect() -> None:
                provider = self.build_oauth_provider(
                    server_url=server_url,
                    redirect_uri=redirect_uri,
                    storage=storage,
                    redirect_handler=on_redirect,
                    callback_handler=on_callback,
                )
                try:
                    async with create_mcp_http_client(
                        auth=provider,
                        timeout=settings.wispr_request_timeout_seconds,
                    ) as http_client:
                        async with streamable_http_client(server_url, http_client=http_client) as (
                            read_stream,
                            write_stream,
                        ):
                            async with ClientSession(read_stream, write_stream) as mcp_session:
                                await asyncio.wait_for(mcp_session.initialize(), timeout=30.0)
                                tools_res = await asyncio.wait_for(mcp_session.list_tools(), timeout=20.0)
                                tools = [
                                    {
                                        "name": t.name,
                                        "description": getattr(t, "description", None) or "",
                                        "inputSchema": (
                                            getattr(t, "input_schema", None)
                                            or getattr(t, "inputSchema", None)
                                            or {}
                                        ),
                                    }
                                    for t in tools_res.tools
                                ]
                                session_state.tools = tools
                                session_state.completed = True
                                set_wispr_status("wispr_connected", last_error=None, tools=tools, verified=True)
                                session_state.redirect_event.set()
                except BaseException as exc:
                    if isinstance(exc, asyncio.CancelledError):
                        return
                    msg = _format_exception_message(exc)
                    logger.warning("Wispr MCP connect flow failed: %s", msg)
                    session_state.error = msg
                    session_state.completed = True
                    set_wispr_status("wispr_not_connected", last_error=msg)
                    session_state.redirect_event.set()

            session_state.flow_task = asyncio.create_task(_run_connect())

        # Wait up to 20s for either immediate verified connection OR browser redirect URL OR error
        await asyncio.wait_for(session_state.redirect_event.wait(), timeout=20.0)

        if session_state.completed and not session_state.error:
            return {
                "status": "wispr_connected",
                "connected": True,
                "tools": session_state.tools,
                "message": f"Connected to Wispr Flow MCP ({len(session_state.tools)} tools discovered).",
            }
        if session_state.error:
            return {
                "status": "error",
                "connected": False,
                "error": session_state.error,
            }
        return {
            "status": "authorization_required",
            "connected": False,
            "authorization_url": session_state.authorization_url,
            "redirect_uri": redirect_uri,
            "message": "Complete browser authorization with your Wispr Flow account.",
        }

    async def complete_callback(
        self,
        *,
        code: str | None = None,
        state: str | None = None,
        iss: str | None = None,
        error: str | None = None,
        error_description: str | None = None,
    ) -> dict[str, Any]:
        """Deliver OAuth callback parameters from browser redirect to the awaiting OAuth flow."""
        if not self._session or self._session.completed:
            return {
                "ok": False,
                "error": "No active Wispr OAuth session is waiting for authorization. Please click Connect Wispr again.",
            }

        if error:
            msg = f"Wispr OAuth denied: {error}" + (f" ({error_description})" if error_description else "")
            self._session.callback_error = msg
            self._session.callback_event.set()
            if self._session.flow_task:
                try:
                    await asyncio.wait_for(self._session.flow_task, timeout=10.0)
                except Exception:
                    pass
            return {"ok": False, "error": msg}

        if not code:
            msg = "OAuth callback missing authorization code."
            self._session.callback_error = msg
            self._session.callback_event.set()
            return {"ok": False, "error": msg}

        self._session.callback_result = AuthorizationCodeResult(code=code, state=state, iss=iss)
        self._session.callback_event.set()

        if self._session.flow_task:
            try:
                await asyncio.wait_for(self._session.flow_task, timeout=25.0)
            except asyncio.TimeoutError:
                return {"ok": False, "error": "Timed out exchanging Wispr authorization code for token."}
            except Exception as exc:
                return {"ok": False, "error": _format_exception_message(exc)}

        if self._session.error:
            return {"ok": False, "error": self._session.error}

        return {
            "ok": True,
            "tools_count": len(self._session.tools),
            "message": "Wispr Flow MCP authorized and verified.",
        }


def _format_exception_message(exc: BaseException) -> str:
    """Flatten BaseExceptionGroup / OAuth exceptions into a clear human-readable message."""
    if isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        parts = [_format_exception_message(sub) for sub in exc.exceptions]
        return "; ".join(dict.fromkeys(parts))
    return f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__


oauth_coordinator = WisprOAuthCoordinator()
