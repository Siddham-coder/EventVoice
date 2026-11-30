"""Wispr Flow MCP connection, OAuth callback, tool discovery, and recording search routes."""

from __future__ import annotations

import json
from html import escape

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import HTMLResponse

from app.config import settings
from app.models import WisprConfigUpdate, WisprSearchRequest
from app.services.os_integration import detect_wispr_desktop_environment, launch_wispr_desktop_app
from app.services.wispr_auth import (
    clear_wispr_credentials,
    get_public_wispr_status,
    get_wispr_config_row,
    oauth_coordinator,
    update_wispr_server_url,
)
from app.services.wispr_mcp_client import (
    WisprMCPError,
    search_wispr_recordings,
    test_and_discover_tools,
)

router = APIRouter(prefix="/api/wispr", tags=["wispr"])


@router.get("/status")
async def wispr_status() -> dict:
    """Return non-secret Wispr MCP connection status and OS desktop integration info."""
    status = await get_public_wispr_status()
    status["desktop_environment"] = detect_wispr_desktop_environment()
    return status


@router.put("/config")
async def update_config(payload: WisprConfigUpdate) -> dict:
    """Configure the remote Wispr MCP server URL."""
    cleaned = update_wispr_server_url(payload.mcp_server_url)
    status = await get_public_wispr_status()
    status["message"] = f"Wispr MCP URL updated to {cleaned}."
    return status


@router.post("/connect")
async def connect_wispr() -> dict:
    """Initiate Wispr Flow MCP connection and browser OAuth flow if needed."""
    cfg = get_wispr_config_row()
    server_url = (cfg.get("mcp_server_url") or settings.wispr_mcp_server_url).rstrip("/")
    result = await oauth_coordinator.start_connect(server_url, settings.wispr_oauth_redirect_uri)
    if result.get("status") == "error":
        raise HTTPException(status_code=502, detail=result.get("error") or "Wispr MCP connection failed.")
    return result


@router.get("/oauth/callback", response_class=HTMLResponse)
async def oauth_callback(
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    iss: str | None = Query(default=None),
    error: str | None = Query(default=None),
    error_description: str | None = Query(default=None),
) -> HTMLResponse:
    """Handle OAuth 2.1 browser redirect callback from Wispr Flow."""
    res = await oauth_coordinator.complete_callback(
        code=code,
        state=state,
        iss=iss,
        error=error,
        error_description=error_description,
    )
    if res.get("ok"):
        return HTMLResponse(
            f"""<!doctype html>
<html><head><title>EventVoice — Wispr Flow Connected</title>
<style>body{{font-family:system-ui,sans-serif;background:#0f172a;color:#f8fafc;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}}
.card{{background:#1e293b;border:1px solid #334155;border-radius:12px;padding:32px;max-width:460px;text-align:center}}
h1{{color:#38bdf8;font-size:20px;margin-top:0}}p{{color:#cbd5e1;line-height:1.5}}</style></head>
<body><div class="card">
<h1>Wispr Flow Connected</h1>
<p>{escape(str(res.get("message", "Authorization succeeded.")))} ({int(res.get("tools_count", 0))} MCP tools discovered).</p>
<p>You can close this tab and return to EventVoice.</p>
<script>if(window.opener){{try{{window.opener.postMessage({{type:'wispr-oauth-done',ok:true}},'*');}}catch(e){{}}}}</script>
</div></body></html>""",
            status_code=200,
        )

    return HTMLResponse(
        f"""<!doctype html>
<html><head><title>EventVoice — Wispr Authorization Failed</title>
<style>body{{font-family:system-ui,sans-serif;background:#0f172a;color:#f8fafc;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}}
.card{{background:#1e293b;border:1px solid #7f1d1d;border-radius:12px;padding:32px;max-width:480px;text-align:center}}
h1{{color:#f87171;font-size:20px;margin-top:0}}p{{color:#cbd5e1;line-height:1.5}}</style></head>
<body><div class="card">
<h1>Wispr Authorization Failed</h1>
<p>{escape(str(res.get("error", "Authorization did not complete.")))}</p>
<p>Return to EventVoice and check Wispr Connection.</p>
</div></body></html>""",
        status_code=400,
    )


@router.post("/disconnect")
async def disconnect_wispr() -> dict:
    """Clear stored Wispr OAuth credentials and mark disconnected."""
    clear_wispr_credentials()
    status = await get_public_wispr_status()
    status["message"] = "Disconnected from Wispr Flow and cleared stored OAuth tokens."
    return status


@router.post("/test")
async def test_wispr_connection() -> dict:
    """Perform a live authenticated MCP session check and refresh discovered tools."""
    try:
        return await test_and_discover_tools()
    except WisprMCPError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.get("/tools")
async def get_discovered_tools(refresh: bool = False) -> dict:
    """Return discovered Wispr MCP tools and their exact inputSchemas."""
    if refresh:
        try:
            return await test_and_discover_tools()
        except WisprMCPError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    cfg = get_wispr_config_row()
    tools = json.loads(cfg.get("discovered_tools_json") or "[]")
    return {
        "connection_status": cfg.get("connection_status"),
        "tools_count": len(tools),
        "tools": tools,
    }


@router.post("/recordings/search")
async def search_recordings(payload: WisprSearchRequest) -> dict:
    """Search Wispr Flow Notetaker recordings via live MCP."""
    try:
        return await search_wispr_recordings(
            query=payload.query,
            recording_date=payload.recording_date,
            tool_name=payload.tool_name,
        )
    except WisprMCPError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.post("/desktop/launch")
def launch_desktop() -> dict:
    """Launch Wispr Flow desktop app via verified OS protocol when running on Windows."""
    return launch_wispr_desktop_app()
