"""Chronological timeline persistence and retrieval service."""

from __future__ import annotations

from typing import Any

from app.database import db_session, row_to_dict


def save_timeline(event_id: int, entries: list[dict[str, Any]], speakers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replace and persist chronological timeline entries linked to speakers and evidence."""
    speaker_lookup = {s["wispr_speaker_id"]: s for s in speakers}
    speaker_by_name = {s["display_name"].lower(): s for s in speakers}

    with db_session() as conn:
        conn.execute("DELETE FROM timeline WHERE event_id = ?", (event_id,))
        for idx, entry in enumerate(entries, start=1):
            sp_ref = str(entry.get("speaker_ref") or entry.get("speaker_name") or "").strip()
            matched = speaker_lookup.get(sp_ref) or speaker_by_name.get(sp_ref.lower())
            speaker_id = matched["id"] if matched else None
            speaker_name = matched["display_name"] if matched else sp_ref
            if matched and matched.get("speaker_role"):
                speaker_name = f"{matched['display_name']} ({matched['speaker_role']})"

            conn.execute(
                """
                INSERT INTO timeline (
                    event_id, sequence_number, title, description,
                    start_time, end_time, speaker_id, speaker_name,
                    transcript_evidence, confidence
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    int(entry.get("sequence_number") or idx),
                    str(entry.get("title") or f"Segment {idx}").strip(),
                    str(entry.get("description") or "").strip(),
                    entry.get("start_time") or None,
                    entry.get("end_time") or None,
                    speaker_id,
                    speaker_name,
                    str(entry.get("transcript_evidence") or "").strip(),
                    str(entry.get("confidence") or "verified"),
                ),
            )

    return get_timeline(event_id)


def get_timeline(event_id: int) -> list[dict[str, Any]]:
    """Return ordered timeline entries for an event."""
    with db_session() as conn:
        rows = conn.execute(
            "SELECT * FROM timeline WHERE event_id = ? ORDER BY sequence_number ASC, id ASC",
            (event_id,),
        ).fetchall()
    return [row_to_dict(r) for r in rows if r is not None]
