"""End-to-end acceptance tests for EventVoice API, MCP pagination, grounding, exports, and persistence."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.database import init_db
from app.main import app
from app.services.transcript_service import parse_transcript_segments
from app.services.wispr_auth import DatabaseTokenStorage
from app.services.wispr_mcp_client import (
    _build_schema_args,
    _extract_continuation_info,
    fetch_full_wispr_transcript,
    select_best_tool,
)
from mcp.shared.auth import OAuthToken


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_eventvoice.db"
    data_dir = tmp_path / "data"
    uploads_dir = tmp_path / "uploads"
    data_dir.mkdir(parents=True, exist_ok=True)
    uploads_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(settings, "database_path", db_file)
    monkeypatch.setattr(settings, "data_dir", data_dir)
    monkeypatch.setattr(settings, "uploads_dir", uploads_dir)
    monkeypatch.setattr(settings, "openai_api_key", "")
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "anthropic_api_key", "")
    init_db(db_file)
    return db_file


def test_encrypted_token_storage_and_secret_redaction(isolated_env: Path) -> None:
    """Verify tokens persist encrypted in SQLite and are never exposed in public API responses."""
    storage = DatabaseTokenStorage(isolated_env)
    token = OAuthToken(access_token="super-secret-token-value", refresh_token="secret-refresh", scope="openid offline_access")
    asyncio.run(storage.set_tokens(token))
    loaded = asyncio.run(storage.get_tokens())
    assert loaded is not None
    assert loaded.access_token == "super-secret-token-value"

    with TestClient(app) as client:
        status_resp = client.get("/api/wispr/status")
        assert status_resp.status_code == 200
        body = status_resp.text
        assert "super-secret-token-value" not in body
        assert "secret-refresh" not in body
        assert status_resp.json()["has_tokens"] is True


def test_dynamic_tool_selection_and_pagination_continuation(monkeypatch: pytest.MonkeyPatch, isolated_env: Path) -> None:
    """Verify Notetaker tool preference over dictation and multi-page transcript continuation."""
    discovered_tools = [
        {
            "name": "get_dictation_history",
            "description": "Retrieve ordinary Caps Lock dictation snippets",
            "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer"}}},
        },
        {
            "name": "search_notetaker_meetings",
            "description": "Search Wispr Notetaker recordings and meetings by query or date",
            "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "date": {"type": "string"}}},
        },
        {
            "name": "get_meeting_transcript",
            "description": "Fetch full transcript for a Notetaker meeting with cursor pagination",
            "inputSchema": {
                "type": "object",
                "properties": {"meeting_id": {"type": "string"}, "cursor": {"type": "string"}},
                "required": ["meeting_id"],
            },
        },
    ]

    search_tool = select_best_tool(discovered_tools, "search_notes")
    assert search_tool["name"] == "search_notetaker_meetings"
    assert _build_schema_args(search_tool, query="Prize", recording_date="2026-11-30") == {
        "query": "Prize",
        "date": "2026-11-30",
    }

    fetch_tool = select_best_tool(discovered_tools, "fetch_transcript")
    assert fetch_tool["name"] == "get_meeting_transcript"

    # Simulate a two-page paginated MCP session
    call_log: list[dict] = []

    class _FakeSession:
        async def list_tools(self):
            import mcp_types

            return mcp_types.ListToolsResult(
                tools=[
                    mcp_types.Tool(
                        name=t["name"],
                        description=t["description"],
                        input_schema=t["inputSchema"],
                    )
                    for t in discovered_tools
                ]
            )

        async def call_tool(self, name: str, args: dict):
            import mcp_types

            call_log.append({"name": name, "args": args})
            if not args.get("cursor"):
                payload = {
                    "title": "Annual Prize Distribution Ceremony",
                    "segments": [
                        {"speaker_id": "spk_1", "speaker_name": "Host", "start_time": "00:00:10", "text": "Welcome everyone."}
                    ],
                    "next_cursor": "page-2",
                }
            else:
                payload = {
                    "segments": [
                        {"speaker_id": "spk_2", "speaker_name": "Principal", "start_time": "00:05:00", "text": "Annual report."}
                    ],
                    "has_more": False,
                }
            return mcp_types.CallToolResult(
                is_error=False,
                structured_content=payload,
                content=[mcp_types.TextContent(type="text", text=json.dumps(payload))],
            )

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _fake_open_session():
        yield _FakeSession(), "https://api.wisprflow.ai/connect/mcp"

    monkeypatch.setattr("app.services.wispr_mcp_client.open_authenticated_wispr_session", _fake_open_session)

    result = asyncio.run(fetch_full_wispr_transcript(wispr_recording_id="rec-123"))
    assert result["tool_used"] == "get_meeting_transcript"
    assert result["pages_fetched"] == 2
    assert result["completeness_status"] == "complete"
    assert len(result["segments"]) == 2
    assert "Welcome everyone." in result["original_text"]
    assert "Annual report." in result["original_text"]
    assert call_log[0]["args"] == {"meeting_id": "rec-123"}
    assert call_log[1]["args"] == {"meeting_id": "rec-123", "cursor": "page-2"}


def test_missing_timestamps_never_invented() -> None:
    """Verify segments without timestamps preserve order and keep start_time=None."""
    raw = "Speaker 1: Opening prayer started.\nSpeaker 2: Principal welcomed students."
    segs = parse_transcript_segments(raw)
    assert len(segs) == 2
    assert segs[0]["start_time"] is None
    assert segs[1]["start_time"] is None
    assert segs[0]["speaker_label"] == "Speaker 1"
    assert segs[1]["speaker_label"] == "Speaker 2"


def test_full_newsroom_workflow_and_persistence(isolated_env: Path) -> None:
    """Test Steps 1, 5, 6, 7, Editorial Workspace, Export, and SQLite persistence across restarts."""
    with TestClient(app) as client:
        # Health check works without any API keys
        h = client.get("/api/health")
        assert h.status_code == 200
        assert h.json()["llm_mode"] == "deterministic_demo"

        # Test 1: Create event
        ev_resp = client.post(
            "/api/events",
            json={
                "title": "Annual Prize Distribution Ceremony",
                "category": "Educational / College Event",
                "venue": "College Auditorium",
                "institution": "ABC College",
                "event_date": "2026-11-30",
                "description": "College annual awards ceremony",
                "output_language": "English",
                "consent_confirmed": True,
            },
        )
        assert ev_resp.status_code == 201
        event = ev_resp.json()
        event_id = event["id"]

        # Load clearly labelled sample recording
        sample_resp = client.post(f"/api/transcripts/load-sample/{event_id}")
        assert sample_resp.status_code == 200
        tr = sample_resp.json()["transcript"]
        assert tr["word_count"] > 200
        assert len(tr["segments"]) == 10

        # Test 7 & 8: Analyse transcript -> timeline + speakers + intelligence
        ana_resp = client.post(f"/api/intelligence/analyze/{event_id}")
        assert ana_resp.status_code == 200
        ana = ana_resp.json()
        assert len(ana["timeline"]) == 10
        assert ana["timeline"][0]["start_time"] == "00:00:12"
        assert len(ana["speakers"]) >= 5
        assert len(ana["intelligence"]["announcements"]) >= 2
        assert len(ana["intelligence"]["awards"]) >= 2
        assert len(ana["intelligence"]["quotes"]) >= 1

        # Rename speaker manually
        sp_id = ana["speakers"][0]["id"]
        sp_upd = client.patch(
            f"/api/intelligence/speakers/{event_id}/{sp_id}",
            json={"display_name": "Prof. Kavita Rao", "speaker_role": "Host"},
        )
        assert sp_upd.status_code == 200
        assert sp_upd.json()["display_name"] == "Prof. Kavita Rao"

        # Test 9: Generate all required news formats
        for fmt in ("full_article", "short_news", "bulletin_script", "chronological_report", "social_post"):
            gen = client.post(
                "/api/news/generate",
                json={"event_id": event_id, "format": fmt, "language": "English"},
            )
            assert gen.status_code == 201, gen.text
            art = gen.json()
            assert len(art["evidence_map"]) >= 5
            if fmt == "short_news":
                wc = len(art["content"].split())
                assert 40 <= wc <= 70, f"short_news word count was {wc}"

        # Honest language check: Marathi without LLM key must fail cleanly, never claim success
        bad_lang = client.post(
            "/api/news/generate",
            json={"event_id": event_id, "format": "short_news", "language": "Marathi"},
        )
        assert bad_lang.status_code == 400

        # Test 11: Edit, approve, and export TXT & PDF
        articles = client.get(f"/api/news/articles?event_id={event_id}").json()
        full_art = next(a for a in articles if a["format"] == "full_article")
        edited = client.patch(
            f"/api/news/articles/{full_art['id']}",
            json={
                "headline": "ABC College Celebrates Annual Prize Distribution Ceremony",
                "editorial_status": "Approved for publication",
            },
        )
        assert edited.status_code == 200
        assert edited.json()["editorial_status"] == "Approved for publication"

        txt_dl = client.get(f"/api/news/articles/{full_art['id']}/export/txt")
        assert txt_dl.status_code == 200
        assert "ABC College Celebrates Annual Prize Distribution Ceremony" in txt_dl.text

        pdf_dl = client.get(f"/api/news/articles/{full_art['id']}/export/pdf")
        assert pdf_dl.status_code == 200
        assert pdf_dl.content.startswith(b"%PDF")

    # Test 12: Simulate restart (new TestClient against same DB) and verify persistence
    with TestClient(app) as client2:
        events_after = client2.get("/api/events").json()
        assert len(events_after) == 1
        assert events_after[0]["title"] == "Annual Prize Distribution Ceremony"
        arts_after = client2.get(f"/api/news/articles?event_id={event_id}").json()
        assert any(a["editorial_status"] == "Approved for publication" for a in arts_after)
