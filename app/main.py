"""FastAPI entrypoint for EventVoice — AI-Powered Conversational Newsroom Using Wispr Flow."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.database import db_session, init_db
from app.routers import events, intelligence, news, transcripts, wispr
from app.services.wispr_auth import get_public_wispr_status


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="EventVoice",
    description="AI-Powered Conversational Newsroom Using Wispr Flow",
    version="1.0.0",
    lifespan=lifespan,
)

app.include_router(events.router)
app.include_router(wispr.router)
app.include_router(transcripts.router)
app.include_router(intelligence.router)
app.include_router(news.router)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/api/health")
async def health_check() -> dict:
    """Report real runtime health without exposing secrets."""
    with db_session() as conn:
        event_count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    wispr_status = await get_public_wispr_status()
    llm_mode = settings.resolved_llm_provider()
    return {
        "status": "ok",
        "app": settings.app_name,
        "database": "connected",
        "events_count": event_count,
        "llm_mode": "deterministic_demo" if llm_mode == "demo" else f"llm:{llm_mode}",
        "wispr_connection_status": wispr_status["connection_status"],
    }


@app.get("/api/settings")
async def public_settings() -> dict:
    """Expose safe non-secret configuration summary for the Settings page."""
    wispr_status = await get_public_wispr_status()
    llm_mode = settings.resolved_llm_provider()
    return {
        "app_name": settings.app_name,
        "wispr_mcp_server_url": wispr_status["mcp_server_url"],
        "wispr_oauth_redirect_uri": settings.wispr_oauth_redirect_uri,
        "wispr_oauth_scopes": settings.wispr_oauth_scopes,
        "llm_provider": llm_mode,
        "llm_demo_mode": llm_mode == "demo",
        "supported_languages": ["English", "Hindi", "Marathi"],
        "translation_available": llm_mode != "demo",
        "database_path": str(settings.database_path),
    }


@app.get("/")
def serve_index() -> FileResponse:
    """Serve the newsroom web dashboard."""
    return FileResponse(str(STATIC_DIR / "index.html"))
