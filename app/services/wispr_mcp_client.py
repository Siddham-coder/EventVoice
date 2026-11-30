"""Official Wispr Flow Remote MCP client with dynamic tool discovery and paginated transcript retrieval."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import mcp_types as types
from mcp import ClientSession
from mcp.client.auth import AuthorizationCodeResult, OAuthFlowError, OAuthTokenError
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

from app.config import settings
from app.services.wispr_auth import (
    DatabaseTokenStorage,
    _format_exception_message,
    get_wispr_config_row,
    oauth_coordinator,
    set_wispr_status,
)

logger = logging.getLogger(__name__)

_CHAR_OFFSET_MARKER_RE = re.compile(
    r"(?:start_char\s*[=:]\s*|offset\s*[=:]\s*|continuation offset\s*(?:of\s*)?)(\d+)",
    re.IGNORECASE,
)


class WisprMCPError(Exception):
    """Raised when Wispr MCP communication, authorization, or tool invocation fails."""

    def __init__(self, message: str, *, code: str = "wispr_mcp_error", status_code: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code


class _ReauthRequiredError(WisprMCPError):
    pass


@asynccontextmanager
async def open_authenticated_wispr_session() -> AsyncIterator[tuple[ClientSession, str]]:
    """Open an authenticated MCP ClientSession using persisted OAuth tokens.

    Raises WisprMCPError if the user has not authorized yet or if tokens are expired/invalid.
    """
    cfg = get_wispr_config_row()
    server_url = (cfg.get("mcp_server_url") or settings.wispr_mcp_server_url).rstrip("/")
    storage = DatabaseTokenStorage()
    tokens = await storage.get_tokens()
    if not tokens:
        set_wispr_status("wispr_not_connected", last_error="Not authorized with Wispr Flow yet.")
        raise WisprMCPError(
            "Wispr Flow is not connected. Please authorize via Wispr Connection first.",
            code="wispr_not_connected",
            status_code=401,
        )

    async def no_interactive_redirect(auth_url: str) -> None:
        raise _ReauthRequiredError(
            "Wispr authorization has expired or been revoked. Please reconnect via Wispr Connection.",
            code="auth_expired",
            status_code=401,
        )

    async def no_interactive_callback() -> AuthorizationCodeResult:
        raise _ReauthRequiredError(
            "Wispr authorization requires browser re-authentication.",
            code="auth_expired",
            status_code=401,
        )

    provider = oauth_coordinator.build_oauth_provider(
        server_url=server_url,
        redirect_uri=settings.wispr_oauth_redirect_uri,
        storage=storage,
        redirect_handler=no_interactive_redirect,
        callback_handler=no_interactive_callback,
    )

    try:
        async with create_mcp_http_client(
            auth=provider,
            timeout=settings.wispr_request_timeout_seconds,
        ) as http_client:
            async with streamable_http_client(server_url, http_client=http_client) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await asyncio.wait_for(session.initialize(), timeout=20.0)
                    yield session, server_url
    except WisprMCPError:
        raise
    except BaseException as exc:
        msg = _format_exception_message(exc)
        if "auth_expired" in msg or isinstance(exc, (OAuthTokenError, OAuthFlowError)) or "401" in msg:
            set_wispr_status("wispr_not_connected", last_error=msg)
            raise WisprMCPError(
                f"Wispr authorization expired or rejected ({msg}). Please reconnect Wispr Flow.",
                code="auth_expired",
                status_code=401,
            ) from exc
        if "403" in msg or "insufficient_scope" in msg:
            set_wispr_status("wispr_not_connected", last_error=msg)
            raise WisprMCPError(
                f"Missing Wispr MCP permissions ({msg}). Please reconnect and grant requested scopes.",
                code="insufficient_permissions",
                status_code=403,
            ) from exc
        if isinstance(exc, asyncio.TimeoutError) or "Timeout" in msg:
            raise WisprMCPError(
                f"Wispr MCP request timed out: {msg}",
                code="timeout",
                status_code=504,
            ) from exc
        set_wispr_status("wispr_not_connected", last_error=msg)
        raise WisprMCPError(f"Wispr MCP connection failed: {msg}", code="connection_failed", status_code=502) from exc


def serialize_mcp_tool(tool: Any) -> dict[str, Any]:
    """Serialize an mcp_types.Tool across SDK field naming variants (input_schema / inputSchema)."""
    schema = getattr(tool, "input_schema", None)
    if schema is None:
        schema = getattr(tool, "inputSchema", None)
    return {
        "name": tool.name,
        "description": getattr(tool, "description", None) or "",
        "inputSchema": schema or {},
    }


def tools_result_list(tools_res: types.ListToolsResult) -> list[types.Tool]:
    return list(tools_res.tools or [])


async def test_and_discover_tools() -> dict[str, Any]:
    """Connect to the configured Wispr MCP server, initialize session, and inspect tools dynamically."""
    async with open_authenticated_wispr_session() as (session, server_url):
        tools_result = await asyncio.wait_for(session.list_tools(), timeout=20.0)
        tools = [serialize_mcp_tool(tool) for tool in tools_result_list(tools_result)]
        set_wispr_status("wispr_connected", last_error=None, tools=tools, verified=True)
        return {
            "connected": True,
            "server_url": server_url,
            "tools_count": len(tools),
            "tools": tools,
        }


def _score_tool(tool: dict[str, Any], intent: str) -> int:
    """Rank a dynamically discovered MCP tool for 'search_notes' or 'fetch_transcript' without hardcoding names."""
    name = (tool.get("name") or "").lower()
    desc = (tool.get("description") or "").lower()
    props = " ".join((tool.get("inputSchema") or {}).get("properties", {}).keys()).lower()
    haystack = f"{name} {desc} {props}"

    score = 0
    for penalty_kw in ("dictat", "snippet", "dictionary", "vocab", "stats", "streak"):
        if penalty_kw in name or penalty_kw in desc:
            score -= 50

    for notetaker_kw in ("notetaker", "meeting", "note", "recording", "event", "session", "transcript"):
        if notetaker_kw in name:
            score += 20
        if notetaker_kw in desc:
            score += 10

    if intent == "search_notes":
        for kw in ("search", "list", "find", "get_meetings", "get_notes", "query", "recent"):
            if kw in name:
                score += 25
            elif kw in desc:
                score += 10
        if any(p in props for p in ("query", "search", "date", "limit", "cursor", "filter")):
            score += 10
    elif intent == "fetch_transcript":
        for kw in ("transcript", "detail", "get_meeting", "get_note", "read", "fetch", "content"):
            if kw in name:
                score += 25
            elif kw in desc:
                score += 10
        if any(p in props for p in ("id", "note_id", "meeting_id", "recording_id", "transcript_id", "cursor", "view_transcript")):
            score += 15

    return score


def select_best_tool(tools: list[dict[str, Any]], intent: str, preferred_name: str | None = None) -> dict[str, Any]:
    """Select the requested tool or the highest-scoring discovered Notetaker tool."""
    if preferred_name:
        for tool in tools:
            if tool.get("name") == preferred_name:
                return tool
        raise WisprMCPError(
            f"Requested MCP tool '{preferred_name}' was not found among discovered Wispr tools.",
            code="tool_not_found",
            status_code=400,
        )

    if not tools:
        raise WisprMCPError(
            "No MCP tools were discovered from the Wispr server.",
            code="no_tools_discovered",
            status_code=502,
        )

    ranked = sorted(tools, key=lambda t: _score_tool(t, intent), reverse=True)
    return ranked[0]


def _view_transcript_arg(tool: dict[str, Any], start_char: int = 0, char_limit: int = 12000) -> dict[str, int]:
    """Build a valid view_transcript object respecting the discovered schema bounds."""
    vt_schema = (((tool.get("inputSchema") or {}).get("properties") or {}).get("view_transcript")) or {}
    vt_props = vt_schema.get("properties") or {}
    max_limit = vt_props.get("char_limit", {}).get("maximum", 40000)
    clamped_limit = max(1, min(int(char_limit), int(max_limit)))
    return {
        "start_char": max(0, int(start_char)),
        "char_limit": clamped_limit,
    }


def _build_schema_args(
    tool: dict[str, Any],
    *,
    query: str = "",
    recording_date: str = "",
    recording_id: str = "",
    cursor: str | int | None = None,
    offset: int | None = None,
    start_char: int | None = None,
    char_limit: int = 12000,
    include_transcript: bool = False,
) -> dict[str, Any]:
    """Build tool arguments strictly from keys declared in the tool's discovered inputSchema."""
    schema = tool.get("inputSchema") or {}
    props: dict[str, Any] = schema.get("properties") or {}
    args: dict[str, Any] = {}

    if query:
        for key in ("query", "search", "search_query", "q", "keyword", "keywords", "title", "filter", "text"):
            if key in props and key not in args:
                args[key] = query
                break

    if recording_date:
        for key in ("date", "recording_date", "start_date", "from_date", "after", "created_after"):
            if key in props and key not in args:
                args[key] = recording_date
                break

    if recording_id:
        for key in (
            "meeting_id",
            "id",
            "note_id",
            "recording_id",
            "transcript_id",
            "session_id",
            "document_id",
            "uuid",
        ):
            if key in props and key not in args:
                args[key] = recording_id
                break

    if include_transcript and "view_transcript" in props:
        args["view_transcript"] = _view_transcript_arg(
            tool,
            start_char=start_char or 0,
            char_limit=char_limit,
        )
    elif start_char is not None:
        for key in ("start_char", "char_offset"):
            if key in props and key not in args:
                args[key] = max(0, int(start_char))
                break

    if cursor is not None:
        for key in ("cursor", "next_cursor", "page_token", "next_page_token", "continuation_token", "after_cursor"):
            if key in props and key not in args:
                args[key] = cursor
                break

    if offset is not None:
        for key in ("offset", "skip", "page", "part", "chunk"):
            if key in props and key not in args:
                args[key] = offset
                break

    return args


def _extract_payload_from_call_result(result: types.CallToolResult) -> tuple[Any, str]:
    """Extract structured JSON (if available) and raw text from an MCP CallToolResult."""
    is_err = getattr(result, "is_error", None)
    if is_err is None:
        is_err = getattr(result, "isError", False)
    if is_err:
        text_parts = [
            getattr(item, "text", str(item)) for item in (result.content or [])
        ]
        raise WisprMCPError(
            "Wispr MCP tool returned an error: " + (" ".join(text_parts) or "unknown error"),
            code="tool_execution_error",
            status_code=502,
        )

    structured = getattr(result, "structured_content", None)
    if structured is None:
        structured = getattr(result, "structuredContent", None)
    text_blocks: list[str] = []
    parsed_items: list[Any] = []

    for item in result.content or []:
        text_val = getattr(item, "text", None)
        if text_val is not None:
            text_blocks.append(text_val)
            stripped = text_val.strip()
            if stripped.startswith("{") or stripped.startswith("["):
                try:
                    parsed_items.append(json.loads(stripped))
                except json.JSONDecodeError:
                    pass

    raw_text = "\n".join(text_blocks).strip()
    if structured is not None:
        return structured, raw_text
    if len(parsed_items) == 1:
        return parsed_items[0], raw_text
    if parsed_items:
        return parsed_items, raw_text
    return raw_text, raw_text


def _normalize_recording_list(payload: Any, raw_text: str) -> list[dict[str, Any]]:
    """Normalize arbitrary Wispr Notetaker list/search output into consistent recording summaries."""
    items: list[Any] = []
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        for key in ("meetings", "notes", "recordings", "results", "items", "data", "events"):
            val = payload.get(key)
            if isinstance(val, list):
                items = val
                break
        if not items and any(k in payload for k in ("id", "meeting_id", "note_id", "title")):
            items = [payload]

    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        if isinstance(item, dict):
            rec_id = str(
                item.get("id")
                or item.get("meeting_id")
                or item.get("note_id")
                or item.get("recording_id")
                or item.get("uuid")
                or f"item-{idx + 1}"
            )
            title = str(
                item.get("title")
                or item.get("name")
                or item.get("subject")
                or item.get("meeting_title")
                or f"Wispr Recording {rec_id}"
            )
            started_at = (
                item.get("started_at")
                or item.get("start_time")
                or item.get("created_at")
                or item.get("date")
            )
            ended_at = item.get("ended_at") or item.get("end_time")
            normalized.append(
                {
                    "wispr_recording_id": rec_id,
                    "title": title,
                    "started_at": str(started_at) if started_at else None,
                    "ended_at": str(ended_at) if ended_at else None,
                    "status": str(item.get("status") or "completed"),
                    "summary": str(item.get("summary") or item.get("preview") or ""),
                    "raw_metadata": item,
                }
            )
    return normalized


async def search_wispr_recordings(
    *,
    query: str = "",
    recording_date: str = "",
    tool_name: str | None = None,
) -> dict[str, Any]:
    """Search Wispr Notetaker recordings via dynamically discovered MCP tools."""
    async with open_authenticated_wispr_session() as (session, _):
        tools_res = await asyncio.wait_for(session.list_tools(), timeout=20.0)
        tools = [serialize_mcp_tool(t) for t in tools_result_list(tools_res)]
        set_wispr_status("wispr_connected", last_error=None, tools=tools, verified=True)

        selected = select_best_tool(tools, "search_notes", preferred_name=tool_name)
        args = _build_schema_args(selected, query=query, recording_date=recording_date)
        result = await asyncio.wait_for(session.call_tool(selected["name"], args), timeout=30.0)
        payload, raw_text = _extract_payload_from_call_result(result)
        recordings = _normalize_recording_list(payload, raw_text)

        return {
            "tool_used": selected["name"],
            "arguments_sent": args,
            "recordings": recordings,
            "raw_preview": raw_text[:1000] if not recordings and raw_text else "",
        }


def _extract_continuation_info(
    result: types.CallToolResult,
    payload: Any,
    raw_text: str = "",
) -> tuple[str | None, int | None, int | None, bool]:
    """Inspect MCP result, JSON payload, and text markers for cursors, offsets, or start_char."""
    if isinstance(payload, dict):
        for key in ("next_start_char", "nextStartChar", "continuation_start_char"):
            val = payload.get(key)
            if isinstance(val, int) and val >= 0:
                return None, None, val, True

    search_blob = raw_text or (json.dumps(payload) if isinstance(payload, (dict, list)) else "")
    if search_blob and any(token in search_blob.lower() for token in ("truncated", "continuation", "start_char")):
        match = _CHAR_OFFSET_MARKER_RE.search(search_blob)
        if match:
            return None, None, int(match.group(1)), True

    next_cursor = getattr(result, "next_cursor", None) or getattr(result, "nextCursor", None)
    if next_cursor:
        return str(next_cursor), None, None, True

    if isinstance(payload, dict):
        for key in ("next_cursor", "nextCursor", "cursor", "next_page_token", "nextPageToken", "continuation_token"):
            val = payload.get(key)
            if val:
                return str(val), None, None, True

        has_more = bool(payload.get("has_more") or payload.get("hasMore"))
        next_offset = payload.get("next_offset") or payload.get("nextOffset")
        if next_offset is not None:
            return None, int(next_offset), None, True

        part = payload.get("part") or payload.get("chunk") or payload.get("page")
        total_parts = payload.get("total_parts") or payload.get("total_chunks") or payload.get("total_pages")
        if isinstance(part, int) and isinstance(total_parts, int) and part < total_parts:
            return None, part + 1, None, True

        if has_more:
            return None, None, None, True

    return None, None, None, False


def _extract_transcript_chunk(payload: Any, raw_text: str) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """Extract plain transcript text, structured segments (preserving speakers & timestamps), and metadata."""
    segments: list[dict[str, Any]] = []
    text_parts: list[str] = []
    meta: dict[str, Any] = {}

    if isinstance(payload, dict):
        for k in ("title", "started_at", "ended_at", "start_time", "end_time", "status", "duration", "participants", "attendees", "has_transcript"):
            if k in payload and payload[k] is not None:
                meta[k] = payload[k]

        raw_segs = None
        for key in ("segments", "transcript_segments", "utterances", "turns", "entries", "lines"):
            if isinstance(payload.get(key), list):
                raw_segs = payload[key]
                break

        if raw_segs is None and isinstance(payload.get("transcript"), list):
            raw_segs = payload["transcript"]

        if raw_segs:
            for seg in raw_segs:
                if isinstance(seg, dict):
                    speaker = str(
                        seg.get("speaker_name")
                        or seg.get("speaker")
                        or seg.get("speaker_label")
                        or seg.get("speaker_id")
                        or "Unknown Speaker"
                    )
                    speaker_id = str(seg.get("speaker_id") or speaker)
                    start_t = seg.get("start_time") or seg.get("start") or seg.get("timestamp")
                    end_t = seg.get("end_time") or seg.get("end")
                    seg_text = str(seg.get("text") or seg.get("content") or seg.get("utterance") or "").strip()
                    if seg_text:
                        segments.append(
                            {
                                "speaker_id": speaker_id,
                                "speaker_label": speaker,
                                "start_time": str(start_t) if start_t is not None else None,
                                "end_time": str(end_t) if end_t is not None else None,
                                "text": seg_text,
                            }
                        )
                        ts_prefix = f"[{start_t}] " if start_t else ""
                        text_parts.append(f"{ts_prefix}{speaker}: {seg_text}")
        else:
            for key in ("transcript", "transcript_text", "full_transcript", "text"):
                val = payload.get(key)
                if isinstance(val, str) and val.strip():
                    text_parts.append(val.strip())
                    break
            if not text_parts and raw_text:
                text_parts.append(raw_text)
    elif isinstance(payload, list):
        for seg in payload:
            if isinstance(seg, dict) and (seg.get("text") or seg.get("content")):
                speaker = str(seg.get("speaker_name") or seg.get("speaker") or "Speaker")
                start_t = seg.get("start_time") or seg.get("timestamp")
                seg_text = str(seg.get("text") or seg.get("content") or "").strip()
                segments.append(
                    {
                        "speaker_id": str(seg.get("speaker_id") or speaker),
                        "speaker_label": speaker,
                        "start_time": str(start_t) if start_t is not None else None,
                        "end_time": str(seg.get("end_time")) if seg.get("end_time") else None,
                        "text": seg_text,
                    }
                )
                ts_prefix = f"[{start_t}] " if start_t else ""
                text_parts.append(f"{ts_prefix}{speaker}: {seg_text}")
    elif raw_text:
        text_parts.append(raw_text)

    return "\n".join(text_parts).strip(), segments, meta


async def fetch_full_wispr_transcript(
    *,
    wispr_recording_id: str,
    tool_name: str | None = None,
) -> dict[str, Any]:
    """Retrieve the complete transcript for a Wispr recording, following pagination or start_char offsets."""
    async with open_authenticated_wispr_session() as (session, _):
        tools_res = await asyncio.wait_for(session.list_tools(), timeout=20.0)
        tools = [serialize_mcp_tool(t) for t in tools_result_list(tools_res)]
        selected = select_best_tool(tools, "fetch_transcript", preferred_name=tool_name)

        all_text_chunks: list[str] = []
        all_segments: list[dict[str, Any]] = []
        combined_meta: dict[str, Any] = {}
        seen_cursors: set[str] = set()
        seen_start_chars: set[int] = set()

        cursor: str | None = None
        offset: int | None = None
        start_char: int = 0
        page_count = 0
        max_pages = 100
        completeness_status = "complete"

        while page_count < max_pages:
            page_count += 1
            args = _build_schema_args(
                selected,
                recording_id=wispr_recording_id,
                cursor=cursor,
                offset=offset,
                start_char=start_char,
                char_limit=12000,
                include_transcript=True,
            )
            try:
                result = await asyncio.wait_for(session.call_tool(selected["name"], args), timeout=30.0)
                payload, raw_text = _extract_payload_from_call_result(result)
                chunk_text, chunk_segs, chunk_meta = _extract_transcript_chunk(payload, raw_text)
            except WisprMCPError:
                raise
            except Exception as exc:
                raise WisprMCPError(
                    f"Failed reading transcript from Wispr tool '{selected['name']}': {_format_exception_message(exc)}",
                    code="transcript_parse_error",
                    status_code=502,
                ) from exc

            combined_meta.update(chunk_meta)
            if chunk_text:
                all_text_chunks.append(chunk_text)
            if chunk_segs:
                all_segments.extend(chunk_segs)

            next_cursor, next_offset, next_start_char, has_more = _extract_continuation_info(
                result, payload, raw_text
            )
            if not has_more:
                break

            if next_start_char is not None:
                if next_start_char <= start_char or next_start_char in seen_start_chars:
                    break
                seen_start_chars.add(next_start_char)
                start_char = next_start_char
                cursor = None
                offset = None
            elif next_cursor:
                if next_cursor in seen_cursors:
                    break
                seen_cursors.add(next_cursor)
                cursor = next_cursor
                offset = None
            elif next_offset is not None:
                if offset == next_offset:
                    break
                offset = next_offset
                cursor = None
            else:
                completeness_status = "partial"
                break

        if page_count >= max_pages:
            completeness_status = "partial"

        full_text = "\n".join(part for part in all_text_chunks if part).strip()
        if not full_text:
            raise WisprMCPError(
                f"Wispr tool '{selected['name']}' returned no transcript content for recording '{wispr_recording_id}'. "
                "Confirm the recording has a transcript ready in Wispr Flow Notetaker.",
                code="transcript_unavailable",
                status_code=404,
            )

        return {
            "tool_used": selected["name"],
            "pages_fetched": page_count,
            "completeness_status": completeness_status,
            "original_text": full_text,
            "segments": all_segments,
            "metadata": combined_meta,
        }