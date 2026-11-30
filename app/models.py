"""Pydantic request and response schemas for EventVoice."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


RecordingStatus = Literal[
    "wispr_not_connected",
    "wispr_connected",
    "waiting_for_recording",
    "recording_in_progress",
    "recording_completed",
    "transcript_processing",
    "transcript_ready",
    "transcript_retrieval_failed",
]

EditorialStatus = Literal["Draft", "Needs verification", "Approved for publication"]

NewsFormat = Literal[
    "full_article",
    "short_news",
    "bulletin_script",
    "chronological_report",
    "social_post",
]


class EventCreate(BaseModel):
    title: str = Field(..., min_length=2, max_length=200)
    category: str = Field(..., min_length=2, max_length=120)
    venue: str = Field(..., min_length=2, max_length=200)
    institution: str = Field(..., min_length=2, max_length=200)
    event_date: str = Field(..., min_length=4, max_length=40)
    description: str = Field(default="", max_length=2000)
    output_language: Literal["English", "Hindi", "Marathi"] = "English"
    consent_confirmed: bool = False


class EventUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=200)
    category: str | None = Field(default=None, min_length=2, max_length=120)
    venue: str | None = Field(default=None, min_length=2, max_length=200)
    institution: str | None = Field(default=None, min_length=2, max_length=200)
    event_date: str | None = Field(default=None, min_length=4, max_length=40)
    description: str | None = Field(default=None, max_length=2000)
    output_language: Literal["English", "Hindi", "Marathi"] | None = None
    consent_confirmed: bool | None = None
    recording_status: RecordingStatus | None = None


class WisprConfigUpdate(BaseModel):
    mcp_server_url: str = Field(..., min_length=8, max_length=500)

    @field_validator("mcp_server_url")
    @classmethod
    def validate_mcp_url(cls, v: str) -> str:
        cleaned = v.strip().rstrip("/")
        if not (cleaned.startswith("https://") or cleaned.startswith("http://")):
            raise ValueError("MCP server URL must start with https:// or http://")
        return cleaned


class WisprSearchRequest(BaseModel):
    query: str = ""
    recording_date: str = ""
    tool_name: str | None = None


class WisprFetchTranscriptRequest(BaseModel):
    event_id: int
    wispr_recording_id: str
    recording_title: str = ""
    recording_started_at: str | None = None
    recording_ended_at: str | None = None
    tool_name: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ManualTranscriptImportRequest(BaseModel):
    event_id: int
    recording_title: str = Field(..., min_length=1, max_length=250)
    transcript_text: str = Field(..., min_length=20)
    source_type: Literal["manual_fallback", "sample_demo"] = "manual_fallback"


class SpeakerUpdateRequest(BaseModel):
    display_name: str = Field(..., min_length=1, max_length=120)
    speaker_role: str = Field(default="", max_length=120)


class NewsGenerateRequest(BaseModel):
    event_id: int
    format: NewsFormat
    language: Literal["English", "Hindi", "Marathi"] = "English"


class ArticleUpdateRequest(BaseModel):
    headline: str | None = Field(default=None, min_length=2, max_length=300)
    subheadline: str | None = Field(default=None, max_length=400)
    dateline: str | None = Field(default=None, max_length=150)
    content: str | None = Field(default=None, min_length=10)
    language: Literal["English", "Hindi", "Marathi"] | None = None
    editorial_status: EditorialStatus | None = None


class ArticleActionRequest(BaseModel):
    action: Literal[
        "regenerate_headline",
        "regenerate_article",
        "shorten",
        "expand",
        "translate",
    ]
    target_language: Literal["English", "Hindi", "Marathi"] | None = None
