"""SQLite persistence layer with schema migrations, foreign keys, and indexes."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.config import settings


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    """Open a configured SQLite connection with foreign keys enabled."""
    target = db_path or settings.database_path
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


@contextmanager
def db_session(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """Context manager that commits on success and rolls back on exception."""
    conn = get_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    venue TEXT NOT NULL,
    institution TEXT NOT NULL,
    event_date TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    output_language TEXT NOT NULL DEFAULT 'English',
    consent_confirmed INTEGER NOT NULL DEFAULT 0,
    recording_status TEXT NOT NULL DEFAULT 'waiting_for_recording',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_created_at ON events(created_at DESC);

CREATE TABLE IF NOT EXISTS recordings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    wispr_recording_id TEXT,
    recording_title TEXT NOT NULL,
    recording_started_at TEXT,
    recording_ended_at TEXT,
    source_type TEXT NOT NULL DEFAULT 'wispr_mcp',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'completed',
    created_at TEXT NOT NULL,
    FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_recordings_event_id ON recordings(event_id);
CREATE INDEX IF NOT EXISTS idx_recordings_wispr_id ON recordings(wispr_recording_id);

CREATE TABLE IF NOT EXISTS transcripts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    recording_id INTEGER,
    original_text TEXT NOT NULL,
    processed_text TEXT NOT NULL,
    segments_json TEXT NOT NULL DEFAULT '[]',
    retrieved_at TEXT NOT NULL,
    word_count INTEGER NOT NULL DEFAULT 0,
    completeness_status TEXT NOT NULL DEFAULT 'complete',
    source_info_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE,
    FOREIGN KEY (recording_id) REFERENCES recordings(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_transcripts_event_id ON transcripts(event_id);

CREATE TABLE IF NOT EXISTS speakers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    wispr_speaker_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    speaker_role TEXT NOT NULL DEFAULT '',
    contribution_count INTEGER NOT NULL DEFAULT 0,
    statements_json TEXT NOT NULL DEFAULT '[]',
    FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_speakers_event_id ON speakers(event_id);

CREATE TABLE IF NOT EXISTS timeline (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    sequence_number INTEGER NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    start_time TEXT,
    end_time TEXT,
    speaker_id INTEGER,
    speaker_name TEXT NOT NULL DEFAULT '',
    transcript_evidence TEXT NOT NULL,
    confidence TEXT NOT NULL DEFAULT 'verified',
    FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE,
    FOREIGN KEY (speaker_id) REFERENCES speakers(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_timeline_event_seq ON timeline(event_id, sequence_number);

CREATE TABLE IF NOT EXISTS event_intelligence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL UNIQUE,
    overview TEXT NOT NULL DEFAULT '',
    highlights_json TEXT NOT NULL DEFAULT '[]',
    announcements_json TEXT NOT NULL DEFAULT '[]',
    achievements_json TEXT NOT NULL DEFAULT '[]',
    awards_json TEXT NOT NULL DEFAULT '[]',
    quotes_json TEXT NOT NULL DEFAULT '[]',
    entities_json TEXT NOT NULL DEFAULT '{}',
    outcomes_json TEXT NOT NULL DEFAULT '[]',
    closing_remarks TEXT NOT NULL DEFAULT '',
    verification_flags_json TEXT NOT NULL DEFAULT '[]',
    analysis_mode TEXT NOT NULL DEFAULT 'deterministic_demo',
    analyzed_at TEXT NOT NULL,
    FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS articles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    format TEXT NOT NULL,
    headline TEXT NOT NULL,
    subheadline TEXT NOT NULL DEFAULT '',
    dateline TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'English',
    editorial_status TEXT NOT NULL DEFAULT 'Draft',
    evidence_map_json TEXT NOT NULL DEFAULT '[]',
    generation_mode TEXT NOT NULL DEFAULT 'deterministic_demo',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_articles_event_id ON articles(event_id);

CREATE TABLE IF NOT EXISTS wispr_config (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    mcp_server_url TEXT NOT NULL,
    client_info_json TEXT,
    tokens_json TEXT,
    discovered_tools_json TEXT NOT NULL DEFAULT '[]',
    connection_status TEXT NOT NULL DEFAULT 'wispr_not_connected',
    last_verified_at TEXT,
    last_error TEXT
);
"""


def init_db(db_path: Path | None = None) -> None:
    """Create tables and ensure default wispr_config row exists."""
    with db_session(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        existing = conn.execute("SELECT id FROM wispr_config WHERE id = 1").fetchone()
        if not existing:
            conn.execute(
                """
                INSERT INTO wispr_config (id, mcp_server_url, discovered_tools_json, connection_status)
                VALUES (1, ?, ?, 'wispr_not_connected')
                """,
                (settings.wispr_mcp_server_url, json.dumps([])),
            )


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    """Convert a sqlite3.Row to a plain dictionary."""
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}
