"""Event intelligence extraction, chronological structuring, and grounded verification."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

from app.config import settings
from app.database import db_session, row_to_dict, utc_now_iso
from app.services.speaker_service import rebuild_speakers_from_segments
from app.services.timeline_service import save_timeline

logger = logging.getLogger(__name__)

_INCOMPLETE_FRAGMENT_RE = re.compile(
    r"\b(?:if|when|because|although|though|so that|in order to|and|or|but|to|of|for|with|at|in|on)\s*[.!?…]*$",
    re.IGNORECASE,
)

_ACTIVITY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("Opening Prayer & Lamp-Lighting", ("prayer", "lamp", "ganesha", "invocation", "auspicious", "inaugurat")),
    ("Welcome Address", ("welcome", "warmly welcome", "delighted to welcome", "gathering")),
    ("Principal's Address & Annual Report", ("principal", "annual progress", "progress report", "college")),
    ("Chief Guest's Address", ("chief guest", "guest", "leadership", "career", "society")),
    ("Academic & Administrative Announcements", ("announcement", "registration", "symposium", "internship", "attention", "opens on")),
    ("Prize & Award Distribution", ("prize", "award", "gold medal", "trophy", "recipient", "honour", "certificate", "winner")),
    ("Student Speeches & Experiences", ("speaking as a student", "student recipient", "project team", "journey", "my parents", "faculty mentors")),
    ("Vote of Thanks", ("vote of thanks", "heartfelt gratitude", "grateful", "national anthem", "organising committee")),
]

_PERSON_PATTERN = re.compile(
    r"\b(?:Dr\.|Prof\.|Mr\.|Ms\.|Mrs\.|Shri|Smt\.)\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2}"
)
_CAPITAL_PAIR_AWARD_RE = re.compile(
    r"(?:awarded to|goes to|presented to)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2}(?:\s+and\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2})?)"
)
_ORG_PATTERN = re.compile(
    r"\b[A-Z][A-Za-z&.-]*(?:\s+[A-Z][A-Za-z&.-]*){0,4}\s+"
    r"(?:College|University|Foundation|Cell|Team|Committee|Office|Lab|Department|Symposium)\b"
)
_NUMBER_STAT_PATTERN = re.compile(
    r"(?:Rs\.?\s*\d+(?:,\d+)*(?:\.\d+)?(?:\s*(?:lakh|crore|million|thousand))?|"
    r"\b\d+(?:\.\d+)?\s*(?:percent|%|CGPA|workstations|medals?|students?|honours?)\b)",
    re.IGNORECASE,
)
_DATE_PATTERN = re.compile(
    r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December)"
    r"\s+\d{1,2}(?:,\s*\d{4})?|\b20\d{2}(?:-\d{2,4})?\b"
)
_QUOTE_PATTERN = re.compile(r'"([^"]{15,320})"')


def _is_cut_off_fragment(text: str) -> bool:
    s = (text or "").strip()
    if not s:
        return True
    if _INCOMPLETE_FRAGMENT_RE.search(s):
        return True
    if len(s.split()) <= 6 and not s.endswith((".", "!", "?")):
        return True
    return False


async def call_configured_llm(system_prompt: str, user_prompt: str, *, json_mode: bool = False) -> str | None:
    """Call whichever LLM provider is configured via environment variables, or return None in demo mode."""
    provider = settings.resolved_llm_provider()
    if provider == "demo":
        return None

    async with httpx.AsyncClient(timeout=60.0) as client:
        if provider in ("openai", "openai_compatible"):
            url = settings.openai_base_url.rstrip("/") + "/chat/completions"
            payload: dict[str, Any] = {
                "model": settings.openai_model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.2,
            }
            if json_mode:
                payload["response_format"] = {"type": "json_object"}
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {settings.openai_api_key}"},
                json=payload,
            )
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"]

        if provider == "gemini":
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{settings.gemini_model}:generateContent?key={settings.gemini_api_key}"
            )
            gen_cfg: dict[str, Any] = {"temperature": 0.2}
            if json_mode:
                gen_cfg["responseMimeType"] = "application/json"
            resp = await client.post(
                url,
                json={
                    "systemInstruction": {"parts": [{"text": system_prompt}]},
                    "contents": [{"parts": [{"text": user_prompt}]}],
                    "generationConfig": gen_cfg,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            return data["candidates"][0]["content"]["parts"][0]["text"]

        if provider == "anthropic":
            resp = await client.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": settings.anthropic_api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": settings.anthropic_model,
                    "max_tokens": 4096,
                    "temperature": 0.2,
                    "system": system_prompt,
                    "messages": [{"role": "user", "content": user_prompt}],
                },
            )
            resp.raise_for_status()
            return resp.json()["content"][0]["text"]

    return None


def _infer_activity_title(text: str, index: int, speaker_label: str) -> str:
    low = text.lower()
    sp_low = (speaker_label or "").lower()
    for title, keywords in _ACTIVITY_RULES:
        if any(kw in low for kw in keywords):
            return title
    if "interview" in sp_low or "question" in low or "?" in text:
        return f"Question by {speaker_label}" if speaker_label else f"Segment {index + 1}"
    return f"Remarks by {speaker_label}" if speaker_label else f"Event Segment {index + 1}"


def _infer_speaker_role_hint(speaker_label: str, text: str) -> str:
    sp_low = (speaker_label or "").lower()
    low = text.lower()
    if "interviewer" in sp_low or "host" in sp_low or "moderator" in sp_low:
        return "Interviewer / Host"
    if "as principal" in low:
        return "Principal"
    if "chief guest" in low and ("inviting me" in low or "guided my career" in low or "thank you for inviting" in low):
        return "Chief Guest"
    if "speaking as a student" in low or "student recipient" in low or "my journey" in low or "project team" in low:
        return "Student Recipient"
    if "vote of thanks" in low or "examination and placement" in low or "organising committee" in low:
        return "Professor / Organiser"
    if "welcome to the" in low or "we now move to" in low or "warmly welcome" in low:
        return "Host / Emcee"
    if speaker_label and not re.match(r"^speaker\s*\d+$", sp_low) and sp_low != "unlabelled segment":
        return "Featured Speaker"
    return ""


def _split_sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


def _deterministic_analyze(event: dict[str, Any], transcript: dict[str, Any]) -> dict[str, Any]:
    """Deterministic, zero-hallucination transcript analysis used when no LLM API key is configured."""
    segments: list[dict[str, Any]] = transcript.get("segments") or []
    full_text: str = transcript.get("original_text") or ""

    speaker_hints: dict[str, dict[str, str]] = {}
    timeline_entries: list[dict[str, Any]] = []
    announcements: list[dict[str, Any]] = []
    achievements: list[dict[str, Any]] = []
    awards: list[dict[str, Any]] = []
    quotes: list[dict[str, Any]] = []
    people: list[str] = []
    orgs: list[str] = []
    numbers_stats: list[str] = []
    dates: list[str] = []
    verification_flags: list[str] = []

    for seg in segments:
        sid = seg.get("speaker_id") or seg.get("speaker_label") or "Speaker 1"
        label = seg.get("speaker_label") or sid
        text = (seg.get("text") or "").strip()
        ts = seg.get("start_time")

        if sid not in speaker_hints:
            role_hint = _infer_speaker_role_hint(label, text)
            speaker_hints[sid] = {
                "display_name": label,
                "speaker_role": role_hint,
            }
            if sid.lower().startswith("speaker ") and not role_hint:
                verification_flags.append(
                    f"Speaker '{sid}' has no confirmed identity or role in the transcript; verify and rename manually."
                )

        is_frag = _is_cut_off_fragment(text)
        act_title = _infer_activity_title(text, len(timeline_entries), label)
        sentences = _split_sentences(text)
        summary_desc = " ".join(sentences[:2]) if sentences else text[:220]
        confidence = "needs_review" if is_frag else ("verified" if ts else "standard")

        timeline_entries.append(
            {
                "sequence_number": len(timeline_entries) + 1,
                "title": act_title,
                "description": summary_desc,
                "start_time": seg.get("start_time"),
                "end_time": seg.get("end_time"),
                "speaker_ref": sid,
                "transcript_evidence": text,
                "confidence": confidence,
            }
        )

        if is_frag:
            verification_flags.append(
                f"Segment {len(timeline_entries)} ({label}) appears cut off or incomplete in the transcript; verify before publishing."
            )

        for q in _QUOTE_PATTERN.findall(text):
            if not _is_cut_off_fragment(q):
                quotes.append(
                    {
                        "quote": q,
                        "speaker": label,
                        "timestamp": ts,
                        "evidence": text,
                        "segment_index": seg.get("index"),
                    }
                )

        for sent in sentences:
            if _is_cut_off_fragment(sent):
                continue
            low = sent.lower()
            if any(k in low for k in ("announce", "announcement", "opens on", "closes on", "hosted on", "starting next", "scholarship fund", "innovation lab")):
                announcements.append(
                    {
                        "statement": sent,
                        "speaker": label,
                        "timestamp": ts,
                        "segment_index": seg.get("index"),
                    }
                )
            if any(k in low for k in ("percent", "won ", "distinction", "honours", "cgpa", "gold medal", "trophy", "purifier")):
                achievements.append(
                    {
                        "statement": sent,
                        "speaker": label,
                        "timestamp": ts,
                        "segment_index": seg.get("index"),
                    }
                )
            if any(k in low for k in ("award", "medal", "trophy", "prize", "awarded to", "goes to", "presented to")):
                awards.append(
                    {
                        "detail": sent,
                        "speaker": label,
                        "timestamp": ts,
                        "segment_index": seg.get("index"),
                    }
                )

        people.extend(_PERSON_PATTERN.findall(text))
        people.extend(_CAPITAL_PAIR_AWARD_RE.findall(text))
        orgs.extend(_ORG_PATTERN.findall(text))
        numbers_stats.extend(_NUMBER_STAT_PATTERN.findall(text))
        dates.extend(_DATE_PATTERN.findall(text))

    if not quotes:
        for seg in segments:
            text = (seg.get("text") or "").strip()
            if _is_cut_off_fragment(text):
                continue
            for s in _split_sentences(text):
                if not _is_cut_off_fragment(s) and len(s) >= 35 and any(
                    w in s.lower() for w in ("taught", "remember", "measure", "discipline", "proud", "thank", "strategy", "responders")
                ):
                    quotes.append(
                        {
                            "quote": s,
                            "speaker": seg.get("speaker_label") or "Speaker",
                            "timestamp": seg.get("start_time"),
                            "evidence": text,
                            "segment_index": seg.get("index"),
                        }
                    )
                    break
            if len(quotes) >= 4:
                break

    def _dedup(seq: list[str]) -> list[str]:
        return list(dict.fromkeys(item.strip() for item in seq if item and item.strip()))

    people = _dedup(people)
    orgs = _dedup(orgs)
    numbers_stats = _dedup(numbers_stats)
    dates = _dedup(dates)

    complete_entries = [t for t in timeline_entries if not _is_cut_off_fragment(t.get("description") or "")]
    closing = complete_entries[-1]["description"] if complete_entries else ""
    highlights = [t["description"] for t in complete_entries[:5]] or [t["description"] for t in timeline_entries[:5]]

    place_bits = [p for p in (event.get("venue"), event.get("institution")) if p]
    place_str = f" at {', '.join(place_bits)}" if place_bits else ""
    date_str = f" on {event['event_date']}" if event.get("event_date") else ""
    overview = (
        f"{event['title']}{place_str}{date_str} includes {len(timeline_entries)} recorded segment(s) "
        f"across {len(speaker_hints)} speaker label(s) ({len(full_text.split())} words in transcript)."
    )

    return {
        "analysis_mode": "deterministic_demo",
        "speaker_hints": speaker_hints,
        "timeline": timeline_entries,
        "overview": overview,
        "highlights": highlights,
        "announcements": announcements,
        "achievements": achievements,
        "awards": awards,
        "quotes": quotes,
        "entities": {
            "people": people,
            "institutions": [o for o in orgs if any(w in o.lower() for w in ("college", "university", "foundation"))],
            "organisations": orgs,
            "dates": dates,
            "numbers_stats": numbers_stats,
        },
        "outcomes": [a["statement"] for a in announcements[:3]] + [a["detail"] for a in awards[:3]],
        "closing_remarks": closing,
        "verification_flags": list(dict.fromkeys(verification_flags)),
    }


async def analyze_event_transcript(event: dict[str, Any], transcript: dict[str, Any]) -> dict[str, Any]:
    """Analyse the saved event transcript using the configured LLM or deterministic demo analyzer."""
    det = _deterministic_analyze(event, transcript)
    provider = settings.resolved_llm_provider()

    if provider != "demo":
        try:
            llm_result = await _llm_analyze(event, transcript, det)
            if llm_result:
                det.update(llm_result)
                det["analysis_mode"] = f"llm:{provider}"
        except Exception as exc:
            logger.warning("LLM analysis failed (%s); falling back to deterministic analysis.", exc)
            det["verification_flags"].append(
                f"Configured LLM provider '{provider}' failed ({exc}); deterministic transcript extraction was used instead."
            )

    speakers = rebuild_speakers_from_segments(
        event["id"],
        transcript.get("segments") or [],
        det.get("speaker_hints"),
    )
    timeline = save_timeline(event["id"], det["timeline"], speakers)

    now = utc_now_iso()
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO event_intelligence (
                event_id, overview, highlights_json, announcements_json,
                achievements_json, awards_json, quotes_json, entities_json,
                outcomes_json, closing_remarks, verification_flags_json,
                analysis_mode, analyzed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(event_id) DO UPDATE SET
                overview = excluded.overview,
                highlights_json = excluded.highlights_json,
                announcements_json = excluded.announcements_json,
                achievements_json = excluded.achievements_json,
                awards_json = excluded.awards_json,
                quotes_json = excluded.quotes_json,
                entities_json = excluded.entities_json,
                outcomes_json = excluded.outcomes_json,
                closing_remarks = excluded.closing_remarks,
                verification_flags_json = excluded.verification_flags_json,
                analysis_mode = excluded.analysis_mode,
                analyzed_at = excluded.analyzed_at
            """,
            (
                event["id"],
                det["overview"],
                json.dumps(det["highlights"]),
                json.dumps(det["announcements"]),
                json.dumps(det["achievements"]),
                json.dumps(det["awards"]),
                json.dumps(det["quotes"]),
                json.dumps(det["entities"]),
                json.dumps(det["outcomes"]),
                det["closing_remarks"],
                json.dumps(det["verification_flags"]),
                det["analysis_mode"],
                now,
            ),
        )

    return {
        "intelligence": get_event_intelligence(event["id"]),
        "speakers": speakers,
        "timeline": timeline,
    }


async def _llm_analyze(
    event: dict[str, Any],
    transcript: dict[str, Any],
    fallback: dict[str, Any],
) -> dict[str, Any] | None:
    """Ask the configured LLM for structured event intelligence strictly grounded in transcript segments."""
    segments = transcript.get("segments") or []
    compact_segments = [
        {
            "index": s.get("index"),
            "speaker": s.get("speaker_label"),
            "start_time": s.get("start_time"),
            "end_time": s.get("end_time"),
            "text": s.get("text"),
        }
        for s in segments
    ]

    system_prompt = (
        "You are an investigative newsroom analyst. Analyze the provided event transcript strictly and factually.\n"
        "RULES:\n"
        "1. NEVER invent quotes, names, designations, numbers, statistics, or timestamps.\n"
        "2. If start_time/end_time is null in the segment, keep it null.\n"
        "3. Every timeline entry and extracted quote/announcement MUST cite exact verbatim text from the transcript.\n"
        "4. Return valid JSON matching the requested schema."
    )
    user_prompt = json.dumps(
        {
            "event": {
                "title": event["title"],
                "category": event["category"],
                "venue": event["venue"],
                "institution": event["institution"],
                "event_date": event["event_date"],
            },
            "segments": compact_segments,
            "required_json_keys": {
                "overview": "string",
                "highlights": ["string"],
                "announcements": [{"statement": "string", "speaker": "string", "timestamp": "string|null", "segment_index": "int"}],
                "achievements": [{"statement": "string", "speaker": "string", "timestamp": "string|null", "segment_index": "int"}],
                "awards": [{"detail": "string", "speaker": "string", "timestamp": "string|null", "segment_index": "int"}],
                "quotes": [{"quote": "exact verbatim string", "speaker": "string", "timestamp": "string|null", "evidence": "string", "segment_index": "int"}],
                "entities": {"people": ["string"], "institutions": ["string"], "organisations": ["string"], "dates": ["string"], "numbers_stats": ["string"]},
                "outcomes": ["string"],
                "closing_remarks": "string",
                "verification_flags": ["string"],
                "timeline": [{"sequence_number": "int", "title": "string", "description": "string", "start_time": "string|null", "end_time": "string|null", "speaker_ref": "string", "transcript_evidence": "verbatim excerpt", "confidence": "verified|needs_review"}],
            },
        }
    )
    raw = await call_configured_llm(system_prompt, user_prompt, json_mode=True)
    if not raw:
        return None
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.DOTALL)
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict) or not parsed.get("timeline"):
        return None
    return {
        "overview": parsed.get("overview") or fallback["overview"],
        "highlights": parsed.get("highlights") or fallback["highlights"],
        "announcements": parsed.get("announcements") or fallback["announcements"],
        "achievements": parsed.get("achievements") or fallback["achievements"],
        "awards": parsed.get("awards") or fallback["awards"],
        "quotes": parsed.get("quotes") or fallback["quotes"],
        "entities": parsed.get("entities") or fallback["entities"],
        "outcomes": parsed.get("outcomes") or fallback["outcomes"],
        "closing_remarks": parsed.get("closing_remarks") or fallback["closing_remarks"],
        "verification_flags": parsed.get("verification_flags") or fallback["verification_flags"],
        "timeline": parsed["timeline"],
    }


def get_event_intelligence(event_id: int) -> dict[str, Any] | None:
    """Retrieve stored event intelligence for an event."""
    with db_session() as conn:
        row = conn.execute("SELECT * FROM event_intelligence WHERE event_id = ?", (event_id,)).fetchone()
    d = row_to_dict(row)
    if not d:
        return None
    return {
        "id": d["id"],
        "event_id": d["event_id"],
        "overview": d["overview"],
        "highlights": json.loads(d["highlights_json"] or "[]"),
        "announcements": json.loads(d["announcements_json"] or "[]"),
        "achievements": json.loads(d["achievements_json"] or "[]"),
        "awards": json.loads(d["awards_json"] or "[]"),
        "quotes": json.loads(d["quotes_json"] or "[]"),
        "entities": json.loads(d["entities_json"] or "{}"),
        "outcomes": json.loads(d["outcomes_json"] or "[]"),
        "closing_remarks": d["closing_remarks"],
        "verification_flags": json.loads(d["verification_flags_json"] or "[]"),
        "analysis_mode": d["analysis_mode"],
        "analyzed_at": d["analyzed_at"]
    }