"""Speaker extraction, attribution, and editorial renaming service."""

from __future__ import annotations

import json
from collections import OrderedDict
from typing import Any

from app.database import db_session, row_to_dict


def rebuild_speakers_from_segments(
    event_id: int,
    segments: list[dict[str, Any]],
    speaker_hints: dict[str, dict[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """Persist speaker profiles directly from transcript speaker labels without voice-based guessing."""
    hints = speaker_hints or {}
    grouped: OrderedDict[str, dict[str, Any]] = OrderedDict()

    for seg in segments:
        sid = str(seg.get("speaker_id") or seg.get("speaker_label") or "Speaker 1").strip()
        label = str(seg.get("speaker_label") or sid).strip()
        if sid not in grouped:
            hint = hints.get(sid, {})
            grouped[sid] = {
                "wispr_speaker_id": sid,
                "display_name": hint.get("display_name") or label,
                "speaker_role": hint.get("speaker_role") or "",
                "statements": [],
            }
        grouped[sid]["statements"].append(
            {
                "segment_index": seg.get("index"),
                "timestamp": seg.get("start_time"),
                "text": seg.get("text", ""),
            }
        )

    with db_session() as conn:
        # Preserve any reporter-edited speaker names for matching wispr_speaker_id
        existing_rows = conn.execute(
            "SELECT wispr_speaker_id, display_name, speaker_role FROM speakers WHERE event_id = ?",
            (event_id,),
        ).fetchall()
        existing_map = {r["wispr_speaker_id"]: (r["display_name"], r["speaker_role"]) for r in existing_rows}

        conn.execute("DELETE FROM speakers WHERE event_id = ?", (event_id,))
        for sid, info in grouped.items():
            prev_name, prev_role = existing_map.get(sid, (None, None))
            display_name = prev_name if (prev_name and prev_name != sid) else info["display_name"]
            role = prev_role if prev_role else info["speaker_role"]
            conn.execute(
                """
                INSERT INTO speakers (
                    event_id, wispr_speaker_id, display_name, speaker_role,
                    contribution_count, statements_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    sid,
                    display_name,
                    role,
                    len(info["statements"]),
                    json.dumps(info["statements"]),
                ),
            )

    return list_speakers(event_id)


def list_speakers(event_id: int) -> list[dict[str, Any]]:
    """Return all speakers and their timestamped statements for an event."""
    with db_session() as conn:
        rows = conn.execute(
            "SELECT * FROM speakers WHERE event_id = ? ORDER BY id ASC",
            (event_id,),
        ).fetchall()
    result: list[dict[str, Any]] = []
    for r in rows:
        d = row_to_dict(r)
        if d:
            d["statements"] = json.loads(d.get("statements_json") or "[]")
            result.append(d)
    return result


def update_speaker(event_id: int, speaker_id: int, *, display_name: str, speaker_role: str) -> dict[str, Any]:
    """Allow the reporter to manually edit a speaker's name and role."""
    with db_session() as conn:
        row = conn.execute(
            "SELECT * FROM speakers WHERE id = ? AND event_id = ?",
            (speaker_id, event_id),
        ).fetchone()
        if not row:
            raise ValueError(f"Speaker {speaker_id} not found for event {event_id}.")

        conn.execute(
            "UPDATE speakers SET display_name = ?, speaker_role = ? WHERE id = ?",
            (display_name.strip(), speaker_role.strip(), speaker_id),
        )
        # Keep timeline speaker_name synchronized
        label = display_name.strip() + (f" ({speaker_role.strip()})" if speaker_role.strip() else "")
        conn.execute(
            "UPDATE timeline SET speaker_name = ? WHERE event_id = ? AND speaker_id = ?",
            (label, event_id, speaker_id),
        )
        updated = conn.execute("SELECT * FROM speakers WHERE id = ?", (speaker_id,)).fetchone()
    d = row_to_dict(updated) or {}
    d["statements"] = json.loads(d.get("statements_json") or "[]")
    return d
