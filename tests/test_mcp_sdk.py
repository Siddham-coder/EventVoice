"""Minimal MCP SDK v2.3.0 verification tests (imports, OAuthClientProvider, and Streamable HTTP)."""

from __future__ import annotations

import asyncio
from pydantic import AnyUrl

from mcp import ClientSession
from mcp.client.auth import AuthorizationCodeResult, OAuthClientProvider, TokenStorage
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from mcp.shared.auth import (
    AuthorizationCodeResult as SharedAuthorizationCodeResult,
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthToken,
)


class _MemoryStorage(TokenStorage):
    def __init__(self) -> None:
        self._tokens: OAuthToken | None = None
        self._client: OAuthClientInformationFull | None = None

    async def get_tokens(self) -> OAuthToken | None:
        return self._tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self._tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self._client

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._client = client_info


class _StopAfterRedirect(BaseException):
    pass


def test_mcp_sdk_auth_imports_compatible() -> None:
    """Verify AuthorizationCodeResult and OAuth symbols match mcp==2.3.0."""
    assert AuthorizationCodeResult is SharedAuthorizationCodeResult
    res = AuthorizationCodeResult(code="abc", state="xyz", iss="https://mcp-auth.wisprflow.com")
    assert res.code == "abc"
    assert res.state == "xyz"
    assert res.iss == "https://mcp-auth.wisprflow.com"
    assert callable(streamable_http_client)
    assert callable(create_mcp_http_client)
    assert ClientSession is not None


def test_wispr_oauth_discovery_and_redirect_url_generation() -> None:
    """Verify OAuthClientProvider discovers Wispr Flow's official OAuth metadata and builds a real auth URL."""

    async def _probe() -> str:
        captured_url: list[str] = []

        async def on_redirect(url: str) -> None:
            captured_url.append(url)

        async def on_callback() -> AuthorizationCodeResult:
            raise _StopAfterRedirect("captured redirect URL")

        provider = OAuthClientProvider(
            server_url="https://api.wisprflow.ai/connect/mcp",
            client_metadata=OAuthClientMetadata(
                client_name="EventVoice SDK Probe",
                redirect_uris=[AnyUrl("http://localhost:8000/api/wispr/oauth/callback")],
                scope="openid offline_access",
            ),
            storage=_MemoryStorage(),
            redirect_handler=on_redirect,
            callback_handler=on_callback,
        )

        try:
            async with create_mcp_http_client(auth=provider) as http_client:
                async with streamable_http_client("https://api.wisprflow.ai/connect/mcp", http_client=http_client) as (
                    read_stream,
                    write_stream,
                ):
                    async with ClientSession(read_stream, write_stream) as session:
                        await asyncio.wait_for(session.initialize(), timeout=15.0)
        except BaseException:
            if not captured_url:
                raise
        return captured_url[0] if captured_url else ""

    auth_url = asyncio.run(_probe())
    assert auth_url.startswith("https://mcp-auth.wisprflow.com/oauth2/authorize?")
    assert "code_challenge=" in auth_url
    assert "code_challenge_method=S256" in auth_url
    assert "redirect_uri=http%3A%2F%2Flocalhost%3A8000%2Fapi%2Fwispr%2Foauth%2Fcallback" in auth_url
