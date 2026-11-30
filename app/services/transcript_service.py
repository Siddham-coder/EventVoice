"""Transcript parsing, preservation, and sample/fallback loading service."""

from __future__ import annotations

import json
import re
from typing import Any

from app.database import db_session, row_to_dict, utc_now_iso

# Pattern 1: [00:02:15] Speaker 1: Text...  or [00:02:15 - 00:03:00] Host: Text...
_TS_BRACKET_SPEAKER_RE = re.compile(
    r"^\[(?P<start>\d{1,2}:\d{2}(?::\d{2})?)(?:\s*[-–]\s*(?P<end>\d{1,2}:\d{2}(?::\d{2})?))?\]\s*"
    r"(?:(?P<speaker>[A-Za-z0-9_ .()'-]{1,60}):\s*)?(?P<text>.+)$"
)
# Pattern 2: Speaker 1 (00:02:15): Text...
_SPEAKER_TS_PAREN_RE = re.compile(
    r"^(?P<speaker>[A-Za-z0-9_ .'-]{1,60})\s*\((?P<start>\d{1,2}:\d{2}(?::\d{2})?)\):\s*(?P<text>.+)$"
)
# Pattern 3: Speaker 1: Text...
_SPEAKER_ONLY_RE = re.compile(r"^(?P<speaker>[A-Za-z][A-Za-z0-9_ .'-]{1,50}):\s+(?P<text>.+)$")


SAMPLE_CEREMONY_TRANSCRIPT = """[00:00:12] Speaker 1: Good morning respected dignitaries, faculty members, parents, and dear students. Welcome to the Annual Prize Distribution Ceremony at the College Auditorium of ABC College. We begin today's auspicious programme with the traditional lamp-lighting ceremony and opening prayer invoking the blessings of Lord Ganesha for wisdom and success.
[00:02:40] Speaker 1: Thank you. Now I warmly welcome our honourable Chief Guest Dr. Rajesh Kulkarni, Director of Innovation at Bharati Tech Foundation, our respected Principal Dr. Meera Deshmukh, heads of departments, prize winners, and students to this annual celebration of academic and co-curricular excellence.
[00:05:10] Speaker 2: A very good morning to everyone present in the auditorium. As Principal of ABC College, it gives me immense pride to present our annual progress report for 2025-26. This year, 94 percent of our graduating students cleared university examinations with distinction, and 42 students won state and national-level honours across robotics, debate, and athletics. Today, I am delighted to announce two new college initiatives starting next semester: a dedicated AI and Journalism Innovation Lab with 30 workstations, and a Merit-cum-Means Scholarship Fund of Rs. 15 lakh to support 50 deserving students. Remember, academic brilliance must always walk hand in hand with integrity and social responsibility.
[00:10:25] Speaker 3: Respected Principal Dr. Deshmukh, faculty, and young achievers, thank you for inviting me to ABC College. Looking at the energy in this auditorium reminds me that talent is everywhere, but consistency is what turns talent into lasting impact. Let me share one principle that has guided my career: "Discipline and curiosity are the two wings that carry a student from the classroom to real-world leadership." Do not measure success solely by trophies; measure it by the problems you solve for society. Congratulations to every award recipient today.
[00:16:00] Speaker 4: Attention students and faculty. Before we begin the award presentation, here are two important academic announcements from the Examination and Placement Cell: First, registration for the Summer Research Internship Programme opens on December 5 and closes on December 20 at the Academic Office. Second, the Inter-Collegiate Tech and Media Symposium will be hosted on campus on January 18, 2027.
[00:19:10] Speaker 1: We now move to the most awaited segment of the ceremony, the Prize Distribution. First, the Principal's Gold Medal for Overall Academic Excellence is awarded to Ananya Joshi from Final Year Computer Science, who secured a 9.82 CGPA. Next, the Best Innovation Project Award goes to Rohan Patil and Sneha Verma for their low-cost solar water purifier prototype. In sports, the College Championship Trophy is presented to the Women's Athletics Team for winning 6 gold medals at the University Meet.
[00:25:30] Speaker 5: Thank you so much for this honour. Speaking as a student recipient, winning the Gold Medal is not just my achievement; it belongs to my professors who stayed after hours in the lab and my parents who believed in me. My journey at ABC College taught me that failure in the first attempt is merely data for a better second attempt.
[00:28:15] Speaker 6: On behalf of our project team, thank you to the faculty mentors. Building the solar purifier taught us how classroom engineering can directly serve rural communities.
[00:30:40] Speaker 1: As we conclude today's ceremony, thank you to all guests, proud parents, and students for making this morning memorable. I now invite Prof. Arvind Nair to deliver the formal vote of thanks.
[00:31:50] Speaker 4: On behalf of the organising committee of ABC College, I extend our heartfelt gratitude to our Chief Guest Dr. Rajesh Kulkarni for his inspiring words, Principal Dr. Meera Deshmukh for her visionary leadership, our administrative staff, technical volunteers, and all students. The ceremony concludes with the National Anthem. Thank you."""


def parse_transcript_segments(
    raw_text: str,
    existing_segments: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Parse transcript text into ordered segments while preserving timestamps and speaker labels.

    Never invents timestamps: if none exist in the text or MCP payload, start_time and end_time remain None.
    """
    if existing_segments:
        normalized: list[dict[str, Any]] = []
        for idx, seg in enumerate(existing_segments):
            text = str(seg.get("text") or "").strip()
            if not text:
                continue
            speaker_label = str(seg.get("speaker_label") or seg.get("speaker_id") or "Speaker 1").strip()
            speaker_id = str(seg.get("speaker_id") or speaker_label).strip()
            normalized.append(
                {
                    "index": idx,
                    "speaker_id": speaker_id,
                    "speaker_label": speaker_label,
                    "start_time": seg.get("start_time"),
                    "end_time": seg.get("end_time"),
                    "text": text,
                }
            )
        if normalized:
            return normalized

    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    segments: list[dict[str, Any]] = []

    for line in lines:
        m1 = _TS_BRACKET_SPEAKER_RE.match(line)
        if m1:
            speaker = (m1.group("speaker") or "Speaker 1").strip()
            segments.append(
                {
                    "index": len(segments),
                    "speaker_id": speaker,
                    "speaker_label": speaker,
                    "start_time": m1.group("start"),
                    "end_time": m1.group("end"),
                    "text": m1.group("text").strip(),
                }
            )
            continue

        m2 = _SPEAKER_TS_PAREN_RE.match(line)
        if m2:
            speaker = m2.group("speaker").strip()
            segments.append(
                {
                    "index": len(segments),
                    "speaker_id": speaker,
                    "speaker_label": speaker,
                    "start_time": m2.group("start"),
                    "end_time": None,
                    "text": m2.group("text").strip(),
                }
            )
            continue

        m3 = _SPEAKER_ONLY_RE.match(line)
        if m3 and len(m3.group("speaker").split()) <= 5:
            speaker = m3.group("speaker").strip()
            segments.append(
                {
                    "index": len(segments),
                    "speaker_id": speaker,
                    "speaker_label": speaker,
                    "start_time": None,
                    "end_time": None,
                    "text": m3.group("text").strip(),
                }
            )
            continue

        # Append continuation or unlabelled line as a segment without inventing speaker/time
        if segments and not line.startswith("["):
            segments.append(
                {
                    "index": len(segments),
                    "speaker_id": "Unlabelled",
                    "speaker_label": "Unlabelled Segment",
                    "start_time": None,
                    "end_time": None,
                    "text": line,
                }
            )
        else:
            segments.append(
                {
                    "index": len(segments),
                    "speaker_id": "Speaker 1",
                    "speaker_label": "Speaker 1",
                    "start_time": None,
                    "end_time": None,
                    "text": line,
                }
            )

    return segments


def save_recording_and_transcript(
    *,
    event_id: int,
    recording_title: str,
    original_text: str,
    segments: list[dict[str, Any]] | None = None,
    wispr_recording_id: str | None = None,
    recording_started_at: str | None = None,
    recording_ended_at: str | None = None,
    source_type: str = "wispr_mcp",
    completeness_status: str = "complete",
    metadata: dict[str, Any] | None = None,
    source_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist a recording and its untouched original transcript for an event."""
    parsed_segments = parse_transcript_segments(original_text, segments)
    processed_text = "\n".join(
        (f"[{s['start_time']}] " if s.get("start_time") else "") + f"{s['speaker_label']}: {s['text']}"
        for s in parsed_segments
    )
    word_count = len(original_text.split())
    now = utc_now_iso()

    with db_session() as conn:
        event = conn.execute("SELECT id FROM events WHERE id = ?", (event_id,)).fetchone()
        if not event:
            raise ValueError(f"Event {event_id} not found.")

        rec_cur = conn.execute(
            """
            INSERT INTO recordings (
                event_id, wispr_recording_id, recording_title,
                recording_started_at, recording_ended_at,
                source_type, metadata_json, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                wispr_recording_id,
                recording_title,
                recording_started_at,
                recording_ended_at,
                source_type,
                json.dumps(metadata or {}),
                "completed",
                now,
            ),
        )
        recording_id = rec_cur.lastrowid

        tr_cur = conn.execute(
            """
            INSERT INTO transcripts (
                event_id, recording_id, original_text, processed_text,
                segments_json, retrieved_at, word_count, completeness_status, source_info_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                recording_id,
                original_text,
                processed_text,
                json.dumps(parsed_segments),
                now,
                word_count,
                completeness_status,
                json.dumps(source_info or {"source_type": source_type}),
            ),
        )
        transcript_id = tr_cur.lastrowid

        conn.execute(
            "UPDATE events SET recording_status = 'transcript_ready', updated_at = ? WHERE id = ?",
            (now, event_id),
        )

        saved = conn.execute("SELECT * FROM transcripts WHERE id = ?", (transcript_id,)).fetchone()
        rec_saved = conn.execute("SELECT * FROM recordings WHERE id = ?", (recording_id,)).fetchone()

    return {
        "recording": row_to_dict(rec_saved),
        "transcript": _hydrate_transcript(row_to_dict(saved)),
    }


def get_latest_transcript(event_id: int) -> dict[str, Any] | None:
    """Fetch the most recent saved transcript for an event."""
    with db_session() as conn:
        row = conn.execute(
            "SELECT * FROM transcripts WHERE event_id = ? ORDER BY id DESC LIMIT 1",
            (event_id,),
        ).fetchone()
    return _hydrate_transcript(row_to_dict(row))


def _hydrate_transcript(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not row:
        return None
    row["segments"] = json.loads(row.get("segments_json") or "[]")
    row["source_info"] = json.loads(row.get("source_info_json") or "{}")
    return row
