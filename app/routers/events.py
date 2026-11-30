"""Event workspace management API routes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.database import db_session, row_to_dict, utc_now_iso
from app.models import EventCreate, EventUpdate
from app.services.wispr_auth import get_wispr_config_row

router = APIRouter(prefix="/api/events", tags=["events"])


def _enrich_event(conn, row_dict: dict) -> dict:
    eid = row_dict["id"]
    tr = conn.execute(
        "SELECT id, word_count, completeness_status, retrieved_at, source_info_json FROM transcripts WHERE event_id = ? ORDER BY id DESC LIMIT 1",
        (eid,),
    ).fetchone()
    sp_count = conn.execute("SELECT COUNT(*) FROM speakers WHERE event_id = ?", (eid,)).fetchone()[0]
    tl_count = conn.execute("SELECT COUNT(*) FROM timeline WHERE event_id = ?", (eid,)).fetchone()[0]
    art_count = conn.execute("SELECT COUNT(*) FROM articles WHERE event_id = ?", (eid,)).fetchone()[0]
    rec = conn.execute(
        "SELECT id, wispr_recording_id, recording_title, source_type, status, created_at FROM recordings WHERE event_id = ? ORDER BY id DESC LIMIT 1",
        (eid,),
    ).fetchone()

    row_dict["consent_confirmed"] = bool(row_dict.get("consent_confirmed"))
    row_dict["has_transcript"] = tr is not None
    row_dict["transcript_summary"] = row_to_dict(tr)
    row_dict["latest_recording"] = row_to_dict(rec)
    row_dict["speakers_count"] = sp_count
    row_dict["timeline_count"] = tl_count
    row_dict["articles_count"] = art_count
    return row_dict


@router.post("", status_code=201)
def create_event(payload: EventCreate) -> dict:
    """Create a dedicated event workspace."""
    now = utc_now_iso()
    wispr_cfg = get_wispr_config_row()
    initial_status = (
        "waiting_for_recording"
        if wispr_cfg.get("connection_status") == "wispr_connected"
        else "wispr_not_connected"
    )
    with db_session() as conn:
        cur = conn.execute(
            """
            INSERT INTO events (
                title, category, venue, institution, event_date,
                description, output_language, consent_confirmed,
                recording_status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.title.strip(),
                payload.category.strip(),
                payload.venue.strip(),
                payload.institution.strip(),
                payload.event_date.strip(),
                payload.description.strip(),
                payload.output_language,
                1 if payload.consent_confirmed else 0,
                initial_status,
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM events WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _enrich_event(conn, row_to_dict(row) or {})


@router.get("")
def list_events() -> list[dict]:
    """List all event workspaces with dashboard summary metrics."""
    with db_session() as conn:
        rows = conn.execute("SELECT * FROM events ORDER BY id DESC").fetchall()
        return [_enrich_event(conn, row_to_dict(r) or {}) for r in rows]


@router.get("/{event_id}")
def get_event(event_id: int) -> dict:
    """Retrieve a single event workspace by ID."""
    with db_session() as conn:
        row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Event {event_id} not found.")
        return _enrich_event(conn, row_to_dict(row) or {})


@router.patch("/{event_id}")
def update_event(event_id: int, payload: EventUpdate) -> dict:
    """Update event details, recording consent, or honest recording status."""
    with db_session() as conn:
        row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Event {event_id} not found.")
        current = row_to_dict(row) or {}

        # Never allow setting recording_in_progress unless consent is confirmed
        new_consent = (
            (1 if payload.consent_confirmed else 0)
            if payload.consent_confirmed is not None
            else current["consent_confirmed"]
        )
        if payload.recording_status == "recording_in_progress" and not new_consent:
            raise HTTPException(
                status_code=400,
                detail="Confirm recording consent before marking recording in progress.",
            )

        conn.execute(
            """
            UPDATE events SET
                title = ?,
                category = ?,
                venue = ?,
                institution = ?,
                event_date = ?,
                description = ?,
                output_language = ?,
                consent_confirmed = ?,
                recording_status = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                payload.title.strip() if payload.title is not None else current["title"],
                payload.category.strip() if payload.category is not None else current["category"],
                payload.venue.strip() if payload.venue is not None else current["venue"],
                payload.institution.strip() if payload.institution is not None else current["institution"],
                payload.event_date.strip() if payload.event_date is not None else current["event_date"],
                payload.description.strip() if payload.description is not None else current["description"],
                payload.output_language if payload.output_language is not None else current["output_language"],
                new_consent,
                payload.recording_status if payload.recording_status is not None else current["recording_status"],
                utc_now_iso(),
                event_id,
            ),
        )
        updated = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return _enrich_event(conn, row_to_dict(updated) or {})


@router.delete("/{event_id}")
def delete_event(event_id: int) -> dict:
    """Delete an event workspace and all cascaded records."""
    with db_session() as conn:
        row = conn.execute("SELECT id FROM events WHERE id = ?", (event_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Event {event_id} not found.")
        conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
    return {"deleted": True, "event_id": event_id}
