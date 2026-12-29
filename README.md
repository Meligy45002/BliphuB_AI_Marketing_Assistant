# BliphuB — AI Marketing & Client Operations Platform

[Project page](https://meligy45002.github.io/BliphuB_AI_Marketing_Assistant/) · [Operator guide](COMPANY_HUB.md)

A self-hosted Flask workspace that brings **client project intake, a team console, an internal company hub, and a multi-provider AI workspace** together in one application. It is built around a free-first AI router (cloud free tiers or local Ollama) and human-in-the-loop controls for anything that touches ad spend or client deliverables.

> **Status:** working application — the client portal, team console and Company Hub described below are implemented in this repository. See [`COMPANY_HUB.md`](COMPANY_HUB.md) for the full operator guide and known limits.

---

## Overview

**Problem.** Small marketing teams juggle client briefs in chat threads, design revisions in scattered folders, internal tasks in another tool, and AI tools in a dozen browser tabs. Client data leaks between tools, and nothing is documented in one place.

**Solution.** One local-first web application with three surfaces sharing a single AI stack:

| Surface | Route | Audience |
| --- | --- | --- |
| Client Portal | `/` | Clients — chat with an AI assistant, upload assets, fill a project brief, request design updates, receive deliverables |
| Team Console | `/admin` | Team — review briefs, reply to revision requests, send updated designs, manage the knowledge base |
| Company Hub | `/hub`, `/workspace`, `/team`, `/ads`, `/connections` | Internal team — accounts & roles, team chat, tasks, AI Workspace, promo video studio, Telegram bot, Meta Ads dashboard |

---

## What each part does

### Client Portal (`/`)
- Conversational assistant (Ollama + retrieval over the company knowledge base) that asks for missing project details one or two at a time.
- Project brief that is auto-filled from the conversation and remains editable.
- File uploads (images / videos via picker, drag & drop, or paste).
- Design update requests with numbered statuses, and versioned deliverables sent back by the team.
- Project submission once the required brief fields are complete.

### Team Console (`/admin`)
- Client project list with status, file counts and open update requests.
- Brief review, file downloads, conversation history, replies to revision requests.
- Upload updated designs/videos back to the client.
- Knowledge-base management: add `.txt`, `.md`, `.pdf`, `.docx`, images (described with `VISION_MODEL`) and optionally audio/video (local transcription with `faster-whisper`), then rebuild the vector index.
- Design/video generation through Cloudflare Workers AI (see `.env.example`).

### Company Hub (`/hub`)
- **Accounts & roles** — Owner / Manager / Employee; PBKDF2-SHA256 passwords, signed HttpOnly sessions, CSRF-protected write endpoints, single-use expiring invite links, login rate limiting.
- **Team collaboration** — channels, direct messages, file attachments, tasks with priorities and due dates, unread notifications.
- **AI Workspace (`/workspace`)** — one composer with auto-detected modes:
  - *Answer* — routes to the best available text model, consulting the knowledge base when available.
  - *Design* — image generation with optional reference images.
  - *Video* — script generation, scene images, captions and voiceover rendered to MP4 on the CPU.
  - *Council* — asks up to three different models and merges their answers.
  - *Ads* — live Meta Ads numbers analysed by the best model (managers only).
- **Model router (`providers.py`)** — free-first, task-aware ranking, automatic fallback on errors/quota limits, paid providers opt-in only, local Ollama as fallback.
- **Video Studio (`video_maker.py`)** — Ken-Burns motion with Pillow, on-frame captions/CTA, free Microsoft Edge voices via `edge-tts`, H.264/AAC encoding with `ffmpeg` (falls back to animated WebP when no encoder is available).
- **Telegram bot (`telegram_bot.py`)** — long-polling bot (no public URL required) for AI chat, designs, videos, tasks and notifications; per-chat rate limiting and account linking codes.
- **Meta Ads (`meta_ads.py`, `/ads`)** — Marketing API overview metrics and campaign insights, AI strategist, and **paused** draft campaign creation. Nothing is published to Meta automatically; pause/activate requires explicit confirmation in the UI.

---

## Architecture

```mermaid
flowchart TB
    subgraph Surfaces
        P["Client Portal /"]
        A["Team Console /admin"]
        H["Company Hub /hub · /workspace · /team · /ads"]
        T["Telegram Bot"]
    end

    subgraph Flask["Flask application (app.py)"]
        R["REST routes & auth<br/>auth.py · hub.py · ai_routes.py · ads_routes.py"]
        AS["assistant.py<br/>conversation logic"]
        RAG["rag_core.py<br/>embeddings + ChromaDB retrieval"]
        AW["ai_workspace.py<br/>mode detection & handlers"]
        PR["providers.py<br/>multi-provider router"]
        VM["video_maker.py<br/>CPU video renderer"]
        MA["meta_ads.py<br/>Marketing API client"]
        ST["store.py · company.py<br/>projects & SQLite store"]
    end

    subgraph Data["Local storage"]
        D1["data/projects/<br/>briefs, uploads, deliverables"]
        D2["data/company.db<br/>users, chat, tasks, AI threads"]
        D3["db/chroma_db/<br/>vector index"]
        D4["docs/<br/>knowledge-base documents"]
    end

    subgraph External["Optional external services"]
        O["Ollama (local)"]
        AI["Free/paid AI providers<br/>Gemini · Groq · OpenRouter · Mistral ·<br/>Cerebras · GitHub Models · HF · Cloudflare · OpenAI/Anthropic"]
        M["Meta Marketing API"]
        TG["Telegram Bot API"]
    end

    P --> R
    A --> R
    H --> R
    T --> R
    R --> AS & AW & MA & ST
    AS --> RAG
    RAG --> D3
    RAG --> D4
    AW --> PR
    AW --> VM
    PR --> O & AI
    MA --> M
    T --> TG
    ST --> D1 & D2
```

---

## Tech stack

| Layer | Technology |
| --- | --- |
| Backend | Python 3.11+, Flask, SQLite (WAL) |
| Retrieval / RAG | ChromaDB, LangChain (`langchain-community`, `langchain-chroma`, `langchain-text-splitters`) |
| Local AI | Ollama (`llama3.2`, `nomic-embed-text`, optional `llama3.2-vision`) |
| Optional cloud AI | Google Gemini, Groq, OpenRouter, Mistral, Cerebras, GitHub Models, Hugging Face, Cloudflare Workers AI, OpenAI, Anthropic |
| Media | Pillow, `edge-tts`, `ffmpeg`, `pypdf`, `python-docx`, optional `faster-whisper` |
| Integrations | Meta Marketing API (Graph v23.0), Telegram Bot API |
| Frontend | Server-rendered Jinja templates + vanilla JavaScript/CSS (no build step) |

---

## Getting started

### Prerequisites
- Python 3.11+
- [Ollama](https://ollama.com/download) with at least:
  ```bash
  ollama pull nomic-embed-text
  ollama pull llama3.2
  ```
- Optional: an API key for any supported cloud provider (all optional — the app runs with local Ollama alone).
- Optional: `ffmpeg` on PATH for MP4 rendering in the Video Studio.

### Windows (one-click launcher)

1. Double-click **`run_windows.bat`**.
2. On first run it creates `venv\`, installs `requirements.txt`, and copies `.env.example` → `.env`.
3. Open:
   - Client Portal — <http://127.0.0.1:5000>
   - Company Hub — <http://127.0.0.1:5000/hub> (first visit redirects to `/setup`)
   - Team Console — <http://127.0.0.1:5000/admin>

### Manual setup (any OS)

```bash
python -m venv venv
# Windows: venv\Scripts\activate
# macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python app.py
```

### First run

1. Set at least `ADMIN_PASSWORD` in `.env` before exposing the app to anyone.
2. Open `/hub` → `/setup` and create the owner account using that password (or `TEAM_SETUP_CODE`).
3. In **Connections**, add any AI provider keys you want to use and click **Test AI**.
4. Create manager/employee accounts or invite links from **Team → People**.

---

## Configuration

All settings live in `.env` (see the fully documented [`.env.example`](.env.example)). The most important ones:

| Variable | Purpose |
| --- | --- |
| `ADMIN_PASSWORD` | Protects `/admin`; also the default first-run setup code |
| `TEAM_SETUP_CODE` | Optional separate setup code for the hub owner account |
| `LLM_MODEL`, `EMBED_MODEL`, `VISION_MODEL`, `OLLAMA_BASE_URL` | Local Ollama models and endpoint |
| `GEMINI_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `MISTRAL_API_KEY`, `CEREBRAS_API_KEY`, `GITHUB_TOKEN`, `HF_TOKEN`, `CF_ACCOUNT_ID`, `CF_API_TOKEN` | Optional free-tier AI providers |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `ALLOW_PAID` | Optional paid providers (opt-in only) |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_BOT_AUTOSTART`, `APP_URL` | Telegram bot |
| `META_ACCESS_TOKEN`, `META_AD_ACCOUNT_ID`, `META_PAGE_ID`, `META_API_VERSION` | Meta Ads |
| `HOST`, `PORT`, `FORCE_HTTPS` | Server binding and cookie security |
| `MAX_UPLOAD_MB`, `TEAM_UPLOAD_MB` | Upload limits |

---

## Project structure

```text
app.py               Flask entry point: client portal, team console, auth wiring
hub.py               Company Hub pages and team/task/settings/account APIs
ai_routes.py         AI Workspace APIs and private generated-file serving
ads_routes.py        Meta Ads APIs (managers only)
ai_workspace.py      Mode detection and handlers for chat/design/video/council/ads
providers.py         Multi-provider model router, council, env editor
assistant.py         Client chat logic: asks for details, reacts to files, fills brief
rag_core.py          Embeddings, knowledge-base indexing and retrieval
store.py             Client projects: brief, files, revisions, deliverables
generator.py         Team Console image/video generation (Cloudflare Workers AI)
company.py           SQLite store for hub users, messages, tasks, AI threads
auth.py              Password hashing, sessions, CSRF, setup/invite helpers
meta_ads.py          Meta Marketing API client + AI strategist
video_maker.py       CPU video studio (Pillow + ffmpeg + edge-tts)
telegram_bot.py      Telegram long-polling bot and notifications
templates/           Jinja templates (portal, console and hub pages)
static/              CSS, JavaScript and logo assets
workflows/           Cloudflare Workers AI workflow definitions
test_hub_smoke.py    Automated smoke test for the hub (temporary database)
COMPANY_HUB.md       Full Company Hub operator guide
requirements.txt     Python dependencies
run_windows.bat      Windows launcher
.env.example         Documented environment template
```

Runtime-only folders are created automatically and are **not** committed:
`data/` (projects, SQLite database, uploads, session secret), `db/chroma_db/` (vector index), `docs/` (your knowledge-base documents).

---

## Testing

```bash
python test_hub_smoke.py
```

The smoke test runs against a temporary SQLite database and temporary upload folders. It checks portal compatibility, setup/login, role permissions, CSRF enforcement, team chat, tasks, invites and settings visibility, and never touches a real database. It needs `ADMIN_PASSWORD` to be set in `.env` (or the environment).

---

## Security & privacy notes

- **No secrets in this repository.** `.env`, `data/`, `db/`, `docs/` and virtual environments are git-ignored; `.env.example` contains placeholders only. API keys are entered through `.env` or the Connections page and are never sent to the browser in clear text.
- **Company-only access:** no public sign-up. The first account requires the setup code; later accounts require a manager or a single-use invite.
- **Private AI chats:** each employee's chats and generated files are isolated per user.
- **CSRF + cookies:** all hub write endpoints require the `X-CSRF` header; cookies are `HttpOnly` and `SameSite=Lax` (marked `Secure` when `FORCE_HTTPS=true`).
- **Exposure:** the built-in server is plain HTTP. For anything beyond a trusted LAN, place it behind HTTPS (reverse proxy / tunnel / VPN) and do not port-forward the raw Flask server.
- **Human approval:** Meta campaign drafts are always created `PAUSED`; pausing or activating an existing campaign requires explicit UI confirmation. Publishing to social networks is intentionally manual.

---

## Known limitations

- YouTube/TikTok/Vimeo/WhatsApp publishing is not built in — download the generated assets and upload manually. Telegram is the supported mobile channel.
- Knowledge-base retrieval in the hub has a 6-second deadline and pauses on failure to keep chat responsive.
- Arabic text rendering inside AI-generated images depends on the image provider; video captions and voiceover support Arabic.
- Paid providers are skipped unless `ALLOW_PAID=true` or explicitly selected.
- Designed to run on modest hardware: heavy generation is delegated to cloud free tiers or rendered on CPU.

---

## Documentation

- [`COMPANY_HUB.md`](COMPANY_HUB.md) — accounts, AI Workspace, Video Studio, Telegram bot, Meta Ads, security and backup guide.

## License

Released under the [MIT License](LICENSE).
