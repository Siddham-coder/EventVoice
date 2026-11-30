# EventVoice — AI-Powered Conversational Newsroom Using Wispr Flow

**Tagline:** *From live events to publish-ready stories.*

EventVoice is a full-stack conversational newsroom application built for the **Scaler × Wispr Flow Hackathon**. Instead of asking a journalist to remember an event or dictate summaries manually, EventVoice connects to **Wispr Flow Notetaker** via Wispr's official remote **Model Context Protocol (MCP)** server, retrieves the complete event transcript with pagination support, extracts chronological timelines, speakers, announcements, quotes, and entities, and generates editable, evidence-backed news formats.

---

## Core Workflow

```
REPORTER -> WISPR NOTETAKER -> ACTUAL EVENT RECORDING -> WISPR TRANSCRIPT
-> EVENTVOICE MCP RETRIEVAL -> EVENT INTELLIGENCE -> CHRONOLOGICAL TIMELINE
-> SPEAKER ANALYSIS -> ONE-CLICK NEWS GENERATION -> EDITORIAL APPROVAL -> EXPORT
```

1. **Create Event Workspace**: Set event title, category, venue, date, institution, output language, and recording consent confirmation.
2. **Record with Wispr Flow Notetaker**: Follow the guided in-person recording instructions (or use the Windows `wispr-flow://` launcher). *Note: Wispr MCP is read-only and cannot start/stop Notetaker; EventVoice never fakes active recording status.*
3. **Connect Official Wispr Flow Remote MCP**: Configure `https://api.wisprflow.ai/connect/mcp` (no trailing slash), authorize via browser OAuth 2.1 (PKCE), dynamically discover MCP tools (`list_tools()`), and inspect exact `inputSchema`s.
4. **Retrieve Full Transcript**: Search Wispr Notetaker recordings by title/date, select the recording, and fetch the complete transcript across paginated/continued MCP responses while preserving original text, speaker labels, and timestamps.
5. **Event Intelligence & Timeline**: Analyse the transcript into a chronological sequence, speaker contributions (with manual renaming), entities, announcements, awards, verbatim quotes, and editorial verification flags.
6. **News Studio & Editorial Workspace**: Generate 5 formats (Full Newspaper Article, ~60-word Short News Brief, Broadcast Bulletin Script, Chronological Report, Social Media Post), inspect transcript evidence behind claims, edit/approve, and export to `.txt` or `.pdf`.

---

## Tech Stack & SDK Compatibility

- **Backend**: Python 3.13, FastAPI, SQLite (`WAL` mode + foreign keys)
- **MCP Integration**: Official `mcp==2.3.0` (`OAuthClientProvider`, `streamable_http_client`, `ClientSession`, `httpx2==2.16.2`, `AuthorizationCodeResult` from `mcp.client.auth` / `mcp.shared.auth`)
- **Frontend**: Responsive HTML / CSS / JavaScript newsroom dashboard (dark navy sidebar, white workspace, blue accent)
- **Export**: Plain-text (`.txt`) and ReportLab PDF (`.pdf`)

---

## Quick Start with Docker Compose (Windows PowerShell)

A fresh clone starts immediately without any API keys (runs in clearly labelled **Deterministic Demo Mode** for transcript analysis/news generation until an LLM key is configured, and shows `Wispr not connected` until you complete browser OAuth).

```powershell
# 1. Optional: copy .env.example to .env and add OPENAI_API_KEY / GEMINI_API_KEY / ANTHROPIC_API_KEY
Copy-Item .env.example .env

# 2. Build and start EventVoice
docker compose up --build
```

Open **http://localhost:8000** in your browser.

To stop and restart while verifying SQLite + upload persistence in `./data` and `./uploads`:

```powershell
docker compose down
docker compose up
```

---

## Local Development (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Run automated tests:

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

---

## Security & Grounding Guarantees

- **Zero exposed secrets**: OAuth tokens and dynamic client registrations are encrypted at rest with Fernet in SQLite and never returned to browser JavaScript.
- **No fabricated data**: Timestamps are never invented when absent; speakers are never guessed from voice alone; claims link back to supporting transcript excerpts; Hindi/Marathi translation refuses to run without an LLM instead of faking a translation.


# EventVoice — AI-Powered Conversational Newsroom Using Wispr Flow

EventVoice turns recorded real-world events captured with **Wispr Flow Notetaker** and retrieved via **Wispr Flow's official remote MCP server** into structured timelines, speaker breakdowns, event intelligence, and editable news formats (full newspaper article, ~60-word short news brief, news bulletin script, chronological event report, and social media post).

## Quick Start (Docker Compose)

No API keys are required to start EventVoice or load its main dashboard.

1. Open a terminal in the project root (`eventvoice`).
2. Start the application with Docker Compose:

```powershell
docker compose up --build -d