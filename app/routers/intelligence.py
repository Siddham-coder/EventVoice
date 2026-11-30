"""Event intelligence, chronological timeline, and speaker analysis API routes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.database import db_session, row_to_dict
from app.models import SpeakerUpdateRequest
from app.services.event_analysis import analyze_event_transcript, get_event_intelligence
from app.services.speaker_service import list_speakers, update_speaker
from app.services.timeline_service import get_timeline
from app.services.transcript_service import get_latest_transcript

router = APIRouter(prefix="/api/intelligence", tags=["intelligence"])


@router.post("/analyze/{event_id}")
async def analyze_event(event_id: int) -> dict:
    """Analyse the saved event transcript and generate timeline, speakers, and intelligence."""
    with db_session() as conn:
        event_row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    event = row_to_dict(event_row)
    if not event:
        raise HTTPException(status_code=404, detail=f"Event {event_id} not found.")

    transcript = get_latest_transcript(event_id)
    if not transcript:
        raise HTTPException(
            status_code=400,
            detail="No transcript saved for this event yet. Retrieve a transcript from Wispr first.",
        )

    return await analyze_event_transcript(event, transcript)


@router.get("/event/{event_id}")
def get_intelligence(event_id: int) -> dict:
    """Retrieve stored intelligence, speakers, and timeline for an event."""
    with db_session() as conn:
        event_row = conn.execute("SELECT id FROM events WHERE id = ?", (event_id,)).fetchone()
        if not event_row:
            raise HTTPException(status_code=404, detail=f"Event {event_id} not found.")

    return {
        "event_id": event_id,
        "intelligence": get_event_intelligence(event_id),
        "speakers": list_speakers(event_id),
        "timeline": get_timeline(event_id),
    }


@router.get("/speakers/{event_id}")
def get_event_speakers(event_id: int) -> list[dict]:
    """Retrieve speaker contributions and statements for an event."""
    return list_speakers(event_id)


@router.patch("/speakers/{event_id}/{speaker_id}")
def edit_speaker(event_id: int, speaker_id: int, payload: SpeakerUpdateRequest) -> dict:
    """Allow the reporter to manually rename a speaker or assign their role."""
    try:
        return update_speaker(
            event_id,
            speaker_id,
            display_name=payload.display_name,
            speaker_role=payload.speaker_role,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/timeline/{event_id}")
def get_event_timeline(event_id: int) -> list[dict]:
    """Retrieve the chronological timeline for an event."""
    return get_timeline(event_id)
