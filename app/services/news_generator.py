"""Multi-format journalistic news generation and editorial workspace actions."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from app.config import settings
from app.database import db_session, row_to_dict, utc_now_iso
from app.services.event_analysis import call_configured_llm, get_event_intelligence
from app.services.speaker_service import list_speakers
from app.services.timeline_service import get_timeline
from app.services.transcript_service import get_latest_transcript

logger = logging.getLogger(__name__)

_FILLER_RE = re.compile(r"\b(?:uh+|um+|er+|ah+|you know|sort of|kind of)\b", re.IGNORECASE)
_INCOMPLETE_ENDING_RE = re.compile(
    r"\b(?:if|when|because|although|though|so that|in order to|and|or|but|to|of|for|with|at|in|on)\s*[.!?…]*$",
    re.IGNORECASE,
)


class NewsGenerationError(Exception):
    """Raised when news generation or translation cannot be completed honestly."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _clean_spoken_text(text: str) -> str:
    """Lightly clean spoken disfluencies without altering factual meaning."""
    cleaned = _FILLER_RE.sub(" ", text or "")
    cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
    cleaned = re.sub(r"([.!?])\1+", r"\1", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _is_incomplete_fragment(text: str) -> bool:
    """Detect trailing or isolated transcript fragments that cut off mid-thought."""
    s = (text or "").strip()
    if not s:
        return True
    if _INCOMPLETE_ENDING_RE.search(s):
        return True
    words = s.split()
    if len(words) <= 6 and not s.endswith((".", "!", "?")):
        return True
    return False


def _ensure_sentence_punct(text: str) -> str:
    s = (text or "").strip()
    if not s:
        return ""
    if s[-1] not in ".!?\"'”":
        return s + "."
    return s


def _build_evidence_map(timeline: list[dict[str, Any]], intel: dict[str, Any]) -> list[dict[str, Any]]:
    """Create claim-to-transcript evidence links for the editorial inspector."""
    evidence: list[dict[str, Any]] = []
    for item in timeline:
        evidence.append(
            {
                "claim": f"[{item['sequence_number']}] {item['title']}: {item['description']}",
                "speaker": item.get("speaker_name") or "Unattributed",
                "timestamp": item.get("start_time") or "Unavailable",
                "transcript_excerpt": item.get("transcript_evidence") or "",
            }
        )
    for q in (intel.get("quotes") or [])[:4]:
        evidence.append(
            {
                "claim": f'Quote: "{q.get("quote", "")}"',
                "speaker": q.get("speaker") or "Speaker",
                "timestamp": q.get("timestamp") or "Unavailable",
                "transcript_excerpt": q.get("evidence") or q.get("quote") or "",
            }
        )
    return evidence


def _trim_to_approx_60_words(text: str, min_words: int = 48, max_words: int = 66) -> str:
    """Keep short news brief concise (~60 words) on sentence boundaries where possible."""
    words = text.split()
    if len(words) <= max_words:
        return text
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
    selected: list[str] = []
    count = 0
    for sent in sentences:
        w = len(sent.split())
        if count + w <= max_words:
            selected.append(sent)
            count += w
        elif count < min_words:
            remaining = max_words - count
            clipped = " ".join(sent.split()[:remaining]).rstrip(",;:") + "."
            selected.append(clipped)
            break
        else:
            break
    return " ".join(selected).strip() or " ".join(words[:60])


def _speaker_label_map(speakers: list[dict[str, Any]]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for s in speakers or []:
        label = (s.get("display_name") or s.get("wispr_speaker_id") or "").strip()
        if label:
            if s.get("wispr_speaker_id"):
                mapping[str(s["wispr_speaker_id"]).lower()] = label
            if s.get("display_name"):
                mapping[str(s["display_name"]).lower()] = label
    return mapping


def _extract_transcript_turns(
    transcript: dict[str, Any] | None,
    speakers: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Extract clean, ordered speaker turns from saved segments or raw transcript text."""
    speaker_map = _speaker_label_map(speakers)
    turns: list[dict[str, str]] = []

    raw_segments = (transcript or {}).get("segments") or []
    if isinstance(raw_segments, list) and raw_segments:
        for seg in raw_segments:
            if not isinstance(seg, dict):
                continue
            raw_text = _clean_spoken_text(str(seg.get("text") or ""))
            if not raw_text:
                continue
            raw_sp = str(seg.get("speaker_label") or seg.get("speaker_id") or "Speaker").strip()
            sp = speaker_map.get(raw_sp.lower(), raw_sp)
            ts = str(seg.get("start_time") or "").strip()
            turns.append({"speaker": sp, "timestamp": ts, "text": raw_text})
        if turns:
            return turns

    raw_text = str((transcript or {}).get("original_text") or (transcript or {}).get("processed_text") or "")
    for line in raw_text.splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^(?:\[(?P<ts>[^\]]+)\]\s*)?(?P<sp>[A-Za-z0-9_ .()'-]{1,60}):\s+(?P<txt>.+)$", line)
        if m:
            raw_sp = (m.group("sp") or "Speaker").strip()
            sp = speaker_map.get(raw_sp.lower(), raw_sp)
            txt = _clean_spoken_text(m.group("txt") or "")
            if txt:
                turns.append({"speaker": sp, "timestamp": (m.group("ts") or "").strip(), "text": txt})
        else:
            cleaned = _clean_spoken_text(line)
            if cleaned:
                turns.append({"speaker": "Speaker", "timestamp": "", "text": cleaned})
    return turns


def _find_primary_subject(speakers: list[dict[str, Any]], turns: list[dict[str, str]], event_title: str) -> str:
    """Identify the primary interviewee/subject without inventing names."""
    for s in speakers or []:
        role = (s.get("speaker_role") or "").lower()
        name = (s.get("display_name") or "").strip()
        if name and not re.match(r"^speaker\s*\d+$", name, re.IGNORECASE):
            if any(k in role for k in ("guest", "speaker", "interviewee", "subject", "chief")):
                return name
    counts: dict[str, int] = {}
    for t in turns:
        sp = t["speaker"]
        if sp.lower() not in ("interviewer", "host", "moderator", "speaker", "unlabelled segment"):
            counts[sp] = counts.get(sp, 0) + 1
    if counts:
        return max(counts.items(), key=lambda kv: kv[1])[0]
    for s in speakers or []:
        name = (s.get("display_name") or "").strip()
        if name and not re.match(r"^speaker\s*\d+$", name, re.IGNORECASE):
            return name
    return event_title


def _deterministic_generate(
    *,
    event: dict[str, Any],
    intel: dict[str, Any],
    timeline: list[dict[str, Any]],
    speakers: list[dict[str, Any]],
    transcript: dict[str, Any] | None = None,
    fmt: str,
) -> dict[str, Any]:
    """Generate grounded, narrative journalistic content from verified transcript & event facts."""
    title = (event.get("title") or "Event Report").strip()
    institution = (event.get("institution") or "").strip()
    venue = (event.get("venue") or "").strip()
    event_date = (event.get("event_date") or "").strip()
    category = (event.get("category") or "").strip()

    place_label = ", ".join(p for p in (venue, institution) if p)
    dateline_parts = [p for p in (venue.upper() if venue else "", event_date) if p]
    dateline = " — ".join(dateline_parts)

    turns = _extract_transcript_turns(transcript, speakers)
    complete_turns = [t for t in turns if not _is_incomplete_fragment(t["text"])]
    subject_turns = [
        t for t in complete_turns if t["speaker"].lower() not in ("interviewer", "host", "moderator")
    ]
    if not subject_turns:
        subject_turns = complete_turns

    subject = _find_primary_subject(speakers, turns, title)
    announcements = [a for a in (intel.get("announcements") or []) if not _is_incomplete_fragment(a.get("statement", ""))]
    awards = [a for a in (intel.get("awards") or []) if not _is_incomplete_fragment(a.get("detail") or a.get("statement", ""))]
    achievements = [a for a in (intel.get("achievements") or []) if not _is_incomplete_fragment(a.get("detail") or a.get("statement", ""))]
    quotes = [q for q in (intel.get("quotes") or []) if not _is_incomplete_fragment(q.get("quote", ""))]

    raw_closing = str(intel.get("closing_remarks") or "").strip()
    has_cut_off_tail = bool(turns and _is_incomplete_fragment(turns[-1]["text"])) or _is_incomplete_fragment(raw_closing)
    closing = "" if _is_incomplete_fragment(raw_closing) else _ensure_sentence_punct(_clean_spoken_text(raw_closing))

    lead_context_bits = [f"recorded during {title}"]
    if place_label:
        lead_context_bits.append(f"at {place_label}")
    if event_date:
        lead_context_bits.append(f"on {event_date}")
    context_clause = " ".join(lead_context_bits)

    first_point = _ensure_sentence_punct(subject_turns[0]["text"]) if subject_turns else ""
    if not first_point and timeline:
        desc = _clean_spoken_text(timeline[0].get("description") or "")
        if not _is_incomplete_fragment(desc):
            first_point = _ensure_sentence_punct(desc)

    if fmt == "full_article":
        if subject and subject != title:
            headline = f"{subject} Recounts Key Moments in {title}"
        else:
            headline = f"Key Moments and Highlights from {title}"
        subheadline = (
            f"Report compiled from recorded proceedings ({context_clause})."
            if context_clause
            else f"Report compiled from recorded proceedings of {title}."
        )

        lead_prefix = f"{dateline} — " if dateline else ""
        if subject and subject != title and first_point:
            lead_para = f"{lead_prefix}In remarks {context_clause}, {subject} shared firsthand accounts, stating: {first_point}"
        elif first_point:
            lead_para = f"{lead_prefix}During {title}{(' at ' + place_label) if place_label else ''}{(' on ' + event_date) if event_date else ''}, {first_point[0].lower() + first_point[1:] if len(first_point) > 1 else first_point}"
        else:
            lead_para = f"{lead_prefix}Coverage of {title}{(' at ' + place_label) if place_label else ''}{(' on ' + event_date) if event_date else ''} based on the recorded transcript."

        paragraphs: list[str] = [lead_para]

        if len(subject_turns) > 1:
            body_sentences = [_ensure_sentence_punct(t["text"]) for t in subject_turns[1:]]
            narrative_body = " ".join(body_sentences)
            if subject and subject != title:
                paragraphs.append(f"According to {subject}, {narrative_body[0].lower() + narrative_body[1:] if len(narrative_body) > 1 else narrative_body}")
            else:
                paragraphs.append(narrative_body)

        if announcements:
            ann_lines = " ".join(_ensure_sentence_punct(_clean_spoken_text(a.get("statement", ""))) for a in announcements[:4])
            if ann_lines.strip():
                paragraphs.append(f"Key Announcements:\n{ann_lines.strip()}")

        if awards or achievements:
            aw_items = [
                _ensure_sentence_punct(_clean_spoken_text(item.get("detail") or item.get("statement") or ""))
                for item in (awards + achievements)[:5]
            ]
            aw_items = [x for x in dict.fromkeys(aw_items) if x]
            if aw_items:
                paragraphs.append("Honours and Achievements:\n" + " ".join(aw_items))

        if quotes:
            q0 = quotes[0]
            q_txt = _clean_spoken_text(q0.get("quote") or "")
            if q_txt and q_txt.lower() not in " ".join(paragraphs).lower():
                paragraphs.append(f'Notable Statement ({q0.get("speaker") or subject}): "{q_txt}"')

        if closing:
            paragraphs.append(f"Closing:\n{closing}")
        elif has_cut_off_tail:
            paragraphs.append(
                "Editorial Note: The recorded transcript ends abruptly before a formal closing statement was captured."
            )

        content = "\n\n".join(p.strip() for p in paragraphs if p and p.strip())

    elif fmt == "short_news":
        headline = f"{subject} Speaks on {title}" if subject and subject != title else f"{title} — News Brief"
        subheadline = "60-word news brief"
        core_parts = [
            f"{title}" + (f" at {place_label}" if place_label else "") + (f" on {event_date}" if event_date else "") + ".",
        ]
        if subject_turns:
            core_parts.append(
                f"{subject} recounted: " + " ".join(_ensure_sentence_punct(t["text"]) for t in subject_turns[:3])
            )
        if announcements:
            core_parts.append(_ensure_sentence_punct(_clean_spoken_text(announcements[0].get("statement", ""))))
        if closing:
            core_parts.append(closing)
        raw_short = re.sub(r"\s+", " ", " ".join(core_parts)).strip()
        content = _trim_to_approx_60_words(raw_short)

    elif fmt == "bulletin_script":
        headline = f"BROADCAST BULLETIN: {title}"
        subheadline = f"Spoken presenter script" + (f" • {event_date}" if event_date else "")
        highlight_lines = []
        for t in subject_turns[:4]:
            highlight_lines.append(f"- {t['speaker']}: {_ensure_sentence_punct(t['text'])}")
        if not highlight_lines:
            for item in timeline[:4]:
                desc = _clean_spoken_text(item.get("description") or "")
                if not _is_incomplete_fragment(desc):
                    highlight_lines.append(f"- {item.get('title') or 'Segment'}: {_ensure_sentence_punct(desc)}")
        quote_line = ""
        if quotes:
            q_txt = _clean_spoken_text(quotes[0].get("quote") or "")
            if q_txt:
                quote_line = f'"{q_txt}" — {quotes[0].get("speaker") or subject}'
        ann_line = (
            _ensure_sentence_punct(_clean_spoken_text(announcements[0].get("statement", "")))
            if announcements
            else "No formal policy announcements were recorded in the transcript."
        )
        closing_line = closing or "The available recording concludes here."
        content = (
            f"[PRESENTER INTRO]\n"
            f"Good evening. Here is coverage from {title}"
            + (f" at {place_label}" if place_label else "")
            + (f" on {event_date}" if event_date else "")
            + ".\n\n"
            f"[KEY ACCOUNT]\n"
            + ("\n".join(highlight_lines) if highlight_lines else "- Details drawn from the recorded session.")
            + "\n\n"
            f"[ANNOUNCEMENTS]\n{ann_line}\n\n"
            + (f"[FEATURED QUOTE]\n{quote_line}\n\n" if quote_line else "")
            + f"[CLOSING LINE]\n{closing_line} Back to the studio."
        )

    elif fmt == "chronological_report":
        headline = f"Chronological Event Report: {title}"
        subheadline = f"Sequential account from the recorded transcript" + (f" ({venue})" if venue else "")
        lines: list[str] = []
        if turns:
            for idx, t in enumerate(turns, start=1):
                ts = f"[{t['timestamp']}] " if t.get("timestamp") else ""
                note = " [Incomplete fragment in transcript]" if _is_incomplete_fragment(t["text"]) else ""
                lines.append(f"{idx}. {ts}{t['speaker']}: {_ensure_sentence_punct(t['text'])}{note}")
        else:
            for item in timeline:
                ts = f"[{item['start_time']}] " if item.get("start_time") else ""
                sp = f" ({item['speaker_name']})" if item.get("speaker_name") else ""
                desc = _clean_spoken_text(item.get("description") or "")
                lines.append(f"{item['sequence_number']}. {ts}{item['title']}{sp}\n{_ensure_sentence_punct(desc)}")
        content = "\n\n".join(lines)

    elif fmt == "social_post":
        headline = f"{title}" + (f" — {place_label}" if place_label else "")
        subheadline = "Social media news summary"
        post_bullets = [
            f"• {_ensure_sentence_punct(t['text'])}" for t in subject_turns[:3]
        ]
        if not post_bullets:
            post_bullets = [f"• {_clean_spoken_text(h)}" for h in (intel.get("highlights") or [])[:3] if not _is_incomplete_fragment(h)]
        ann_part = (
            f"\nKey Update: {_ensure_sentence_punct(_clean_spoken_text(announcements[0].get('statement', '')))}"
            if announcements
            else ""
        )
        tag_source = re.sub(r"[^A-Za-z0-9]", "", institution or title) or "EventVoice"
        content = (
            f"{headline}" + (f" ({event_date})" if event_date else "") + "\n\n"
            + ("\n".join(post_bullets) if post_bullets else "")
            + f"{ann_part}\n\n"
            + f"#{tag_source} #EventVoice"
        )
    else:
        raise NewsGenerationError(f"Unsupported news format: {fmt}")

    return {
        "headline": headline,
        "subheadline": subheadline,
        "dateline": dateline,
        "content": content,
        "generation_mode": "deterministic_demo",
    }


async def generate_news_article(
    *,
    event_id: int,
    fmt: str,
    language: str = "English",
) -> dict[str, Any]:
    """Generate and persist a news report in the requested format and language."""
    with db_session() as conn:
        event_row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    event = row_to_dict(event_row)
    if not event:
        raise NewsGenerationError(f"Event {event_id} not found.", status_code=404)

    transcript = get_latest_transcript(event_id)
    if not transcript:
        raise NewsGenerationError(
            "No transcript is available for this event yet. Retrieve or import a transcript before generating news.",
            status_code=400,
        )

    intel = get_event_intelligence(event_id)
    timeline = get_timeline(event_id)
    speakers = list_speakers(event_id)
    if not intel or not timeline:
        raise NewsGenerationError(
            "Event transcript has not been analysed yet. Run Event Intelligence analysis first.",
            status_code=400,
        )

    provider = settings.resolved_llm_provider()
    if language != "English" and provider == "demo":
        raise NewsGenerationError(
            f"Cannot generate or translate into {language} without a configured LLM API key "
            "(OPENAI_API_KEY, GEMINI_API_KEY, or ANTHROPIC_API_KEY). English deterministic mode is available without API keys.",
            status_code=400,
        )

    draft = _deterministic_generate(
        event=event,
        intel=intel,
        timeline=timeline,
        speakers=speakers,
        transcript=transcript,
        fmt=fmt,
    )

    if provider != "demo":
        llm_draft = await _llm_generate_news(
            event=event,
            intel=intel,
            timeline=timeline,
            speakers=speakers,
            transcript=transcript,
            fmt=fmt,
            language=language,
            fallback=draft,
        )
        if llm_draft:
            draft = llm_draft
            draft["generation_mode"] = f"llm:{provider}"
        elif language != "English":
            raise NewsGenerationError(
                f"Translation to {language} via '{provider}' did not succeed. Article was not saved in {language}.",
                status_code=502,
            )

    evidence_map = _build_evidence_map(timeline, intel)
    now = utc_now_iso()

    with db_session() as conn:
        cur = conn.execute(
            """
            INSERT INTO articles (
                event_id, format, headline, subheadline, dateline,
                content, language, editorial_status, evidence_map_json,
                generation_mode, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'Draft', ?, ?, ?, ?)
            """,
            (
                event_id,
                fmt,
                draft["headline"],
                draft["subheadline"],
                draft["dateline"],
                draft["content"],
                language,
                json.dumps(evidence_map),
                draft["generation_mode"],
                now,
                now,
            ),
        )
        saved = conn.execute("SELECT * FROM articles WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _hydrate_article(row_to_dict(saved))


async def _llm_generate_news(
    *,
    event: dict[str, Any],
    intel: dict[str, Any],
    timeline: list[dict[str, Any]],
    speakers: list[dict[str, Any]],
    transcript: dict[str, Any] | None,
    fmt: str,
    language: str,
    fallback: dict[str, Any],
) -> dict[str, Any] | None:
    format_instructions = {
        "full_article": (
            "Write a clear, accurate newspaper article in cohesive journalistic prose (lead paragraph, "
            "chronological narrative of what was stated/happened, key quotes/announcements if present, "
            "and a clean ending). Do not paste raw speaker labels for every line or invent attendees/events."
        ),
        "short_news": (
            "Write a concise news brief of approximately 60 words (50-65 words strictly), with a strong "
            "headline and who/what/when/where grounded strictly in the transcript and event metadata."
        ),
        "bulletin_script": (
            "Write a spoken broadcast news bulletin script with [PRESENTER INTRO], key points, "
            "notable statements/announcements if present, and [CLOSING LINE]."
        ),
        "chronological_report": (
            "Write a detailed chronological account of the recorded conversation/event in sequence, "
            "noting any incomplete/cut-off ending without inventing missing words."
        ),
        "social_post": "Write a concise social media news post with a headline and brief bullet highlights.",
    }[fmt]

    transcript_excerpt = str((transcript or {}).get("original_text") or "")[:12000]
    system_prompt = (
        "You are a senior newsroom editor. Write strictly from the verified transcript, speakers, "
        "timeline, and event metadata provided.\n"
        "NEVER fabricate quotes, names, designations, dates, statistics, attendees, or facts not present in the source.\n"
        "Do not treat a cut-off sentence fragment at the end of a transcript as a formal closing speech; note if the recording ended mid-thought.\n"
        f"Output language MUST be: {language}.\n"
        "Return JSON with keys: headline, subheadline, dateline, content."
    )
    user_prompt = json.dumps(
        {
            "instruction": format_instructions,
            "event": event,
            "speakers": speakers,
            "timeline": timeline,
            "intelligence": intel,
            "transcript": transcript_excerpt,
        }
    )
    try:
        raw = await call_configured_llm(system_prompt, user_prompt, json_mode=True)
        if not raw:
            return None
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.DOTALL)
        parsed = json.loads(cleaned)
        if not parsed.get("headline") or not parsed.get("content"):
            return None
        content = str(parsed["content"]).strip()
        if fmt == "short_news" and language == "English":
            content = _trim_to_approx_60_words(content)
        return {
            "headline": str(parsed["headline"]).strip(),
            "subheadline": str(parsed.get("subheadline") or fallback["subheadline"]).strip(),
            "dateline": str(parsed.get("dateline") or fallback["dateline"]).strip(),
            "content": content,
            "generation_mode": "llm",
        }
    except Exception as exc:
        logger.warning("LLM news generation failed: %s", exc)
        return None


async def apply_editorial_action(
    article_id: int,
    *,
    action: str,
    target_language: str | None = None,
) -> dict[str, Any]:
    """Perform editorial actions: regenerate_headline, regenerate_article, shorten, expand, translate."""
    with db_session() as conn:
        row = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
    article = _hydrate_article(row_to_dict(row))
    if not article:
        raise NewsGenerationError(f"Article {article_id} not found.", status_code=404)

    provider = settings.resolved_llm_provider()
    event_id = article["event_id"]

    if action == "translate":
        lang = target_language or "English"
        if lang == article["language"]:
            return article
        if provider == "demo":
            raise NewsGenerationError(
                f"Translation to {lang} requires a configured LLM API key. Cannot translate in offline demo mode.",
                status_code=400,
            )
        raw = await call_configured_llm(
            f"Translate this news report accurately into {lang} without adding or altering any facts. Return JSON: headline, subheadline, content.",
            json.dumps(
                {
                    "headline": article["headline"],
                    "subheadline": article["subheadline"],
                    "content": article["content"],
                }
            ),
            json_mode=True,
        )
        if not raw:
            raise NewsGenerationError(f"Translation to {lang} failed.", status_code=502)
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.DOTALL)
        parsed = json.loads(cleaned)
        if not parsed.get("content"):
            raise NewsGenerationError(f"Translation to {lang} returned empty content.", status_code=502)
        return update_article(
            article_id,
            headline=parsed.get("headline") or article["headline"],
            subheadline=parsed.get("subheadline") or article["subheadline"],
            content=parsed["content"],
            language=lang,
        )

    if action == "regenerate_article":
        new_art = await generate_news_article(
            event_id=event_id,
            fmt=article["format"],
            language=article["language"],
        )
        return update_article(
            article_id,
            headline=new_art["headline"],
            subheadline=new_art["subheadline"],
            content=new_art["content"],
        )

    if action == "regenerate_headline":
        with db_session() as conn:
            ev = row_to_dict(conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone())
        if provider != "demo":
            raw = await call_configured_llm(
                f"Write a crisp, accurate newspaper headline in {article['language']} grounded only in this article. Return only the headline text.",
                article["content"],
                json_mode=False,
            )
            if raw:
                return update_article(article_id, headline=raw.strip().strip('"'))
        alt_headline = f"{ev['title']}: Key Highlights and Remarks"
        if alt_headline == article["headline"]:
            alt_headline = f"Recorded Session Report — {ev['title']}"
        return update_article(article_id, headline=alt_headline)

    if action == "shorten":
        if provider != "demo":
            raw = await call_configured_llm(
                "Condense this news article by roughly 40% while keeping all key facts, names, and attributions intact.",
                article["content"],
                json_mode=False,
            )
            if raw:
                return update_article(article_id, content=raw.strip())
        shortened = _trim_to_approx_60_words(article["content"], min_words=55, max_words=95)
        return update_article(article_id, content=shortened)

    if action == "expand":
        intel = get_event_intelligence(event_id) or {}
        timeline = get_timeline(event_id)
        if provider != "demo":
            raw = await call_configured_llm(
                "Expand this news article with verified details from the timeline and intelligence JSON without inventing facts.",
                json.dumps({"article": article["content"], "timeline": timeline, "intelligence": intel}),
                json_mode=False,
            )
            if raw:
                return update_article(article_id, content=raw.strip())
        extra_lines = [
            f"{t['title']} ({t['start_time'] or 'Time unavailable'}): {_clean_spoken_text(t['description'])}"
            for t in timeline
            if t["description"] not in article["content"] and not _is_incomplete_fragment(t["description"])
        ]
        if extra_lines:
            expanded = article["content"] + "\n\nAdditional Recorded Details:\n" + "\n".join(extra_lines)
        else:
            overview = _clean_spoken_text(intel.get("overview") or "")
            expanded = article["content"] + (f"\n\nSummary:\n{_ensure_sentence_punct(overview)}" if overview and not _is_incomplete_fragment(overview) else "")
        return update_article(article_id, content=expanded.strip())

    raise NewsGenerationError(f"Unsupported editorial action: {action}")


def list_articles(event_id: int | None = None) -> list[dict[str, Any]]:
    """List saved articles (optionally filtered by event_id)."""
    with db_session() as conn:
        if event_id is not None:
            rows = conn.execute(
                "SELECT * FROM articles WHERE event_id = ? ORDER BY id DESC",
                (event_id,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM articles ORDER BY id DESC").fetchall()
    return [_hydrate_article(row_to_dict(r)) for r in rows if r is not None]


def get_article(article_id: int) -> dict[str, Any] | None:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
    return _hydrate_article(row_to_dict(row))


def update_article(
    article_id: int,
    *,
    headline: str | None = None,
    subheadline: str | None = None,
    dateline: str | None = None,
    content: str | None = None,
    language: str | None = None,
    editorial_status: str | None = None,
) -> dict[str, Any]:
    """Update editable fields or editorial approval status of an article."""
    with db_session() as conn:
        row = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
        if not row:
            raise NewsGenerationError(f"Article {article_id} not found.", status_code=404)
        current = row_to_dict(row) or {}
        conn.execute(
            """
            UPDATE articles SET
                headline = ?,
                subheadline = ?,
                dateline = ?,
                content = ?,
                language = ?,
                editorial_status = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                headline if headline is not None else current["headline"],
                subheadline if subheadline is not None else current["subheadline"],
                dateline if dateline is not None else current["dateline"],
                content if content is not None else current["content"],
                language if language is not None else current["language"],
                editorial_status if editorial_status is not None else current["editorial_status"],
                utc_now_iso(),
                article_id,
            ),
        )
        updated = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
    return _hydrate_article(row_to_dict(updated))


def _hydrate_article(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not row:
        return None
    row["evidence_map"] = json.loads(row.get("evidence_map_json") or "[]")
    row["word_count"] = len((row.get("content") or "").split())
    return row