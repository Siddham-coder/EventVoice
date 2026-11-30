"""Transcript retrieval (Wispr MCP, optional fallback upload/import, and sample demo) routes."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from app.config import settings
from app.database import db_session, row_to_dict, utc_now_iso
from app.models import ManualTranscriptImportRequest, WisprFetchTranscriptRequest
from app.services.transcript_service import (
    SAMPLE_CEREMONY_TRANSCRIPT,
    get_latest_transcript,
    save_recording_and_transcript,
)
from app.services.wispr_mcp_client import WisprMCPError, fetch_full_wispr_transcript

router = APIRouter(prefix="/api/transcripts", tags=["transcripts"])

ALLOWED_UPLOAD_EXTENSIONS = {".txt", ".md", ".json", ".srt"}
MAX_UPLOAD_BYTES = 5 * 1024 * 1024


@router.post("/fetch-wispr")
async def fetch_transcript_from_wispr(payload: WisprFetchTranscriptRequest) -> dict:
    """Retrieve the full paginated transcript from Wispr Flow MCP and save it against the event."""
    with db_session() as conn:
        event_row = conn.execute("SELECT * FROM events WHERE id = ?", (payload.event_id,)).fetchone()
        if not event_row:
            raise HTTPException(status_code=404, detail=f"Event {payload.event_id} not found.")
        conn.execute(
            "UPDATE events SET recording_status = 'transcript_processing', updated_at = ? WHERE id = ?",
            (utc_now_iso(), payload.event_id),
        )

    try:
        fetched = await fetch_full_wispr_transcript(
            wispr_recording_id=payload.wispr_recording_id,
            tool_name=payload.tool_name,
        )
    except WisprMCPError as exc:
        with db_session() as conn:
            conn.execute(
                "UPDATE events SET recording_status = 'transcript_retrieval_failed', updated_at = ? WHERE id = ?",
                (utc_now_iso(), payload.event_id),
            )
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    rec_title = (
        payload.recording_title
        or fetched.get("metadata", {}).get("title")
        or f"Wispr Recording {payload.wispr_recording_id}"
    )
    saved = save_recording_and_transcript(
        event_id=payload.event_id,
        recording_title=rec_title,
        original_text=fetched["original_text"],
        segments=fetched.get("segments") or None,
        wispr_recording_id=payload.wispr_recording_id,
        recording_started_at=payload.recording_started_at or fetched.get("metadata", {}).get("started_at"),
        recording_ended_at=payload.recording_ended_at or fetched.get("metadata", {}).get("ended_at"),
        source_type="wispr_mcp",
        completeness_status=fetched.get("completeness_status", "complete"),
        metadata={**payload.metadata, **fetched.get("metadata", {})},
        source_info={
            "source_type": "wispr_mcp",
            "tool_used": fetched.get("tool_used"),
            "pages_fetched": fetched.get("pages_fetched", 1),
        },
    )
    return saved


@router.post("/import")
def import_manual_transcript(payload: ManualTranscriptImportRequest) -> dict:
    """Optional fallback transcript import when Wispr MCP retrieval is unavailable."""
    try:
        return save_recording_and_transcript(
            event_id=payload.event_id,
            recording_title=payload.recording_title.strip(),
            original_text=payload.transcript_text.strip(),
            source_type=payload.source_type,
            completeness_status="complete",
            source_info={"source_type": payload.source_type},
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/load-sample/{event_id}")
def load_sample_transcript(event_id: int) -> dict:
    """Load the clearly labelled Sample Prize Distribution Ceremony transcript for demo/offline testing."""
    try:
        return save_recording_and_transcript(
            event_id=event_id,
            recording_title="SAMPLE DEMO — Annual Prize Distribution Ceremony (ABC College)",
            original_text=SAMPLE_CEREMONY_TRANSCRIPT,
            wispr_recording_id="sample-demo-ceremony-001",
            source_type="sample_demo",
            completeness_status="complete",
            source_info={
                "source_type": "sample_demo",
                "note": "Clearly labelled sample recording for workflow verification when live Wispr OAuth is unavailable.",
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/upload")
async def upload_transcript_file(
    event_id: int = Form(...),
    recording_title: str = Form("Uploaded Fallback Transcript"),
    file: UploadFile = File(...),
) -> dict:
    """Upload a validated .txt/.md/.json/.srt transcript file as an optional fallback."""
    filename = file.filename or "transcript.txt"
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file extension '{ext}'. Allowed: {', '.join(sorted(ALLOWED_UPLOAD_EXTENSIONS))}",
        )

    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="Uploaded file exceeds 5 MB limit.")

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail="Uploaded file must be UTF-8 encoded text.") from exc

    safe_name = f"event_{event_id}_{Path(filename).name}"
    (settings.uploads_dir / safe_name).write_bytes(raw_bytes)

    segments = None
    if ext == ".json":
        try:
            data = json.loads(text)
            if isinstance(data, dict) and isinstance(data.get("segments"), list):
                segments = data["segments"]
                text = data.get("transcript") or "\n".join(
                    f"{s.get('speaker', 'Speaker')}: {s.get('text', '')}" for s in segments
                )
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON transcript file.") from exc

    try:
        return save_recording_and_transcript(
            event_id=event_id,
            recording_title=recording_title.strip() or filename,
            original_text=text.strip(),
            segments=segments,
            source_type="manual_fallback",
            completeness_status="complete",
            source_info={"source_type": "manual_fallback", "uploaded_filename": safe_name},
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/event/{event_id}")
def get_event_transcript(event_id: int) -> dict:
    """Return the saved transcript and recordings list for an event."""
    with db_session() as conn:
        event_row = conn.execute("SELECT id FROM events WHERE id = ?", (event_id,)).fetchone()
        if not event_row:
            raise HTTPException(status_code=404, detail=f"Event {event_id} not found.")
        recs = conn.execute(
            "SELECT * FROM recordings WHERE event_id = ? ORDER BY id DESC",
            (event_id,),
        ).fetchall()

    transcript = get_latest_transcript(event_id)
    return {
        "event_id": event_id,
        "transcript": transcript,
        "recordings": [row_to_dict(r) for r in recs],
    }
