# BliphuB Company Hub

An internal, company-only workspace that lives inside the existing BliphuB app.
The client portal (`/`) and Team Console (`/admin`) keep working exactly as before.

| URL | What it is | Who can open it |
| --- | --- | --- |
| `/hub` | Dashboard: tasks, unread, announcements, health | Signed-in team |
| `/workspace` | AI Workspace: answers, designs, promo videos, AI council | Signed-in team (private per person) |
| `/team` | Team chat (channels + DMs), tasks, people, invites | Signed-in team |
| `/ads` | Meta Ads dashboard, AI strategist, paused draft campaigns | Owners & managers |
| `/connections` | Profile, password, AI keys, Telegram, Meta, team accounts | Team (keys/accounts: managers) |
| `/setup` | First-run owner creation | Only when no accounts exist |
| `/join/<code>` | Accept an invite | Anyone with a valid invite link |

**Design goals:** free first, weak-hardware friendly (4 GB VRAM / 32 GB RAM is plenty),
safe by default (nothing is ever published to Meta automatically), and private
(AI chats and generated files are visible only to the person who created them).

---

## 1. Quick start (5 minutes)

1. Start the app as usual: double-click **`run_windows.bat`** (or `python app.py`).
2. Open **http://127.0.0.1:5000/hub**. On a fresh install you are redirected to `/setup`.
3. Enter the **setup code**: your `ADMIN_PASSWORD` from `.env` (or `TEAM_SETUP_CODE` if you set one).
   Create the **owner** account (name, username, password ≥ 8 characters).
4. You land on the dashboard. Open **Connections**:
   - **AI models & integrations** → add at least one free AI key (Gemini, Groq, OpenRouter, …).
     Cloudflare and Pollinations usually work already if your `.env` has them.
   - Click **Test AI** to confirm.
5. Invite colleagues: **Connections → Team accounts → Create account**, or **Team → People →
   Invite a colleague** and send the `/join/<code>` link.

Alone on your PC, `http://127.0.0.1:5000` is enough. For phones/office laptops, set
`HOST=0.0.0.0` in `.env` and `APP_URL=http://<your-pc-ip>:5000` in Connections, then share
`http://<your-pc-ip>:5000/hub`. (See [Security](#8-security-notes) before exposing it to the internet.)

---

## 2. Accounts & roles

- **Owner** – first account. Can do everything, including creating managers and changing roles.
- **Manager** – can post in the *Company announcements* channel, create channels, assign tasks,
  use `/ads` and Meta Ads, edit API keys and create accounts/invites.
- **Employee** – can chat in *General* and DMs, message any colleague, update their own tasks,
  and use the full AI Workspace with the company's connected models.

Passwords are hashed with PBKDF2-SHA256 (260k rounds). Sessions are signed, HttpOnly cookies.
Every state-changing hub API call requires the `X-CSRF` header (handled automatically by the UI).
Invites are single-use and expire; codes can be revoked in **Team → People**.

---

## 3. AI Workspace (`/workspace`)

One composer for everything. **Auto** mode detects what you are asking for:

| Mode | Trigger examples | What happens |
| --- | --- | --- |
| **Answer** | normal questions, strategy, copy, analysis | Routes to the best available text model. Company knowledge base is consulted when available (with a 6 s deadline so a slow embedder never freezes chat). |
| **Design** | `/design`, `/image`, or "create a poster…" | Generates 1–3 images (aspect 1:1, 9:16 or 16:9). Attach reference images to edit/restyle them. |
| **Video** | `/video`, `/reel`, or "make a promo video…" | Writes a 3-scene script, generates scene images, adds captions, creates a free AI voiceover (edge-tts) and renders an H.264/AAC MP4 on the CPU. |
| **Council** | `/best`, `/council` | Asks up to `AI_COUNCIL_MAX` (default 3) different text models and merges their answers into one. |
| **Ads** | `/ads` (managers) | Sends live Meta Ads numbers to the best model for concrete advice. Falls back to best-practice advice if Meta isn't connected. |

**Commands:** `/design`, `/video`, `/best`, `/ads`, `/help`, `/text`. The mode buttons in the
composer do the same thing without typing commands.

**Files:** attach images/videos with ＋ (or paste into the chat). Generated files appear in the
answer with previews; they are stored in `data/ai_files/` and served only to their owner.

### How the router chooses (`providers.py`)

- **Free first.** Paid providers (OpenAI, Anthropic) are skipped unless `ALLOW_PAID=true`
  or you explicitly pick one in the model dropdown.
- **Task-aware ranking.** Each provider has scores for strategy, analysis, creative, code,
  design briefs, vision and images, so e.g. Gemini is preferred for image reading and design
  briefs, Groq for speed, Claude for long-form strategy (when paid is allowed).
- **Automatic fallback.** If a provider errors, is rate-limited or has no quota, the next
  candidate is tried. Every failure is shown in the message metadata (`attempts`).
- **Free text providers:** Google Gemini, Groq, OpenRouter (`:free` models), Mistral,
  Cerebras, GitHub Models, Cloudflare Workers AI, local Ollama.
- **Free image providers:** Gemini image, Cloudflare FLUX.2 (already connected), Hugging Face,
  Pollinations (no key), and OpenAI when paid is allowed/explicit.
- **Video:** BliphuB Video Studio (local CPU renderer) always available.

### Honest limits

No app can literally call "every model on the market": each provider needs its own account/key,
and free tiers have quotas. The hub uses **every provider you connect** and falls back safely.
Without any key or local Ollama model, the workspace replies with a clear message telling you
to add one in Connections.

### Getting free keys (all optional, mix and match)

| Provider | Where | Notes |
| --- | --- | --- |
| Google Gemini | https://aistudio.google.com/apikey | Free daily quota; text, vision, image generation |
| Groq | https://console.groq.com/keys | Fast Llama models, free within rate limits |
| OpenRouter | https://openrouter.ai/keys | Pick a model id ending in `:free` |
| Mistral | https://console.mistral.ai/api-keys | Free experiment tier |
| Cerebras | https://cloud.cerebras.ai/ | Free developer tier |
| GitHub Models | https://github.com/settings/tokens | Fine-grained token with `models: read` |
| Hugging Face | https://huggingface.co/settings/tokens | Free monthly inference credits |
| Cloudflare Workers AI | https://dash.cloudflare.com/profile/api-tokens | Workers AI permission; usually already configured in `.env` |
| Ollama | local | `ollama pull llama3.2` (already installed on this PC) |

---

## 4. BliphuB Video Studio (`video_maker.py`)

- **Input:** 1–6 images (AI-generated scenes or your uploads), captions per scene, an optional CTA.
- **Motion:** slow Ken-Burns zoom + drift rendered frame by frame with Pillow, fades between scenes.
- **Captions & CTA:** drawn on every frame; brand pill top-left, slide counter top-right.
- **Voiceover:** free Microsoft Edge voices through `edge-tts` (no key). Voice is auto-picked
  by language (Arabic/English) or fixed with `TTS_VOICE`.
- **Encoding:** `ffmpeg` (libx264 + AAC) to a real MP4; 9:16 → 1080×1920, 1:1 → 1080×1080,
  16:9 → 1920×1080. If no ffmpeg is found, it falls back to an animated WebP and says so.
- **ffmpeg lookup order:** `FFMPEG_PATH` env → `ffmpeg` on PATH → common install folders →
  the Wondershare UniConverter binary found on this PC → `imageio-ffmpeg` if installed.
- **Performance:** CPU only. A 3-scene 9:16 video takes roughly 20–40 s including image
  generation and voiceover on a typical office PC.

---

## 5. Telegram bot (`telegram_bot.py`)

Telegram is the free mobile channel (Bot API, long polling — no public URL, no paid service).

1. Open [@BotFather](https://t.me/BotFather) in Telegram → `/newbot` → copy the token.
2. In **Connections**, paste it into **Telegram bot token** and Save. The bot reconnects
   immediately (status dot turns on; "Test Telegram" verifies it).
3. Each employee opens **Connections → Telegram → Get Telegram link code**, then sends the bot
   `/link <code>` (valid 20 minutes, single use).
4. Chat with the bot like the web workspace:

| Command | Action |
| --- | --- |
| any text | Best model answers (marks "Thinking…") |
| `/design <text>` (+ photo) | Generates a design and sends the image |
| `/video <text>` | Vertical promo video with voiceover; sent as a video |
| `/best <question>` | AI council |
| `/ads <question>` | Meta Ads advice (only works if the account is a manager) |
| `/tasks`, `/done <id>` | List open tasks / mark one done |
| `/new`, `/unlink`, `/whoami`, `/help` | Conversation & account controls |

Linked employees also receive Telegram notifications for DMs, announcements and new tasks.
Bot replies are rate-limited (12 messages/minute per chat).
The bot token change is applied without an app restart; `TELEGRAM_BOT_AUTOSTART=false` disables it.

---

## 6. Meta Ads (`meta_ads.py`, `/ads`)

Managers only. Uses the official Meta Marketing API (Graph `v23.0`, configurable).

### One-time setup

1. Go to https://developers.facebook.com/tools/explorer/ (or create a Meta app).
2. Generate a token with permissions: `ads_read`, `ads_management`, and for creatives
   `pages_show_list`, `pages_manage_ads`. For long-term use create a **System User token**
   in Meta Business Settings.
3. In **Connections → Meta Ads** add:
   - `META_ACCESS_TOKEN` – the token
   - `META_AD_ACCOUNT_ID` – e.g. `act_1234567890` (the `act_` prefix is optional)
   - `META_PAGE_ID` – optional; lets the hub build the ad creative and paused ad too
4. Save, then press **Test Meta**.

### What `/ads` shows and does

- **Overview metrics** for the chosen range: spend, results (purchases / leads / messages /
  link clicks), CTR, CPC, CPM, ROAS, impressions and reach.
- **Campaign table** with live insights per campaign and **Pause / Activate** buttons (you are
  asked to confirm; changes apply to your real account).
- **AI strategist** — asks the best connected model to diagnose performance using the real
  numbers (it is instructed never to invent figures).
- **New campaign draft** — creates a **PAUSED** campaign, ad set (country, age range, budget,
  optimizations), and when `META_PAGE_ID` + an image are supplied also an ad creative and a
  **PAUSED** ad. Nothing is ever published automatically: review and publish in Meta Ads Manager.
  The write call is `POST /api/ads/draft` (multipart form).

If the token is missing or lacks a permission, the hub shows the Meta error with a hint
(expired token, missing permission, rate limit, development-mode app, etc.).

---

## 7. Team collaboration

- **Channels:** `Company announcements` (managers post, everyone reads) and `General`
  (everyone posts). Managers can create more channels (optionally read-only for employees).
- **Direct messages:** manager ↔ employee or employee ↔ employee. Anyone can message any
  active colleague from **Team → People**.
- **Attachments:** images, videos, PDF, Word, Excel, text/CSV, zip, design files (up to
  `TEAM_UPLOAD_MB`, default 25 MB each, 5 per message).
- **Tasks:** managers assign title, details, priority, due date; employees change status
  (To do / In progress / Blocked / Done). Employees only see and update their own tasks.
  `/tasks` and `/done <id>` work from Telegram too.
- **Notifications:** in-app unread counters + Telegram push when linked.

---

## 8. Security notes

- **Company-only:** there is no public sign-up. The first account needs the setup code
  (`ADMIN_PASSWORD`/`TEAM_SETUP_CODE`), later accounts need a single-use invite or a manager.
- **Secrets:** API keys are stored in `.env` on this PC and only shown masked to managers.
  They are never sent to the browser in clear text.
- **Private AI chats:** each employee's chats and generated files are isolated (`/api/ai/*`
  checks ownership). Team sharing happens through Team Chat.
- **CSRF:** all hub write endpoints require `X-CSRF`; cookies are `SameSite=Lax`, `HttpOnly`.
- **HTTPS:** the built-in server is plain HTTP. For access outside your trusted LAN, put it
  behind HTTPS (reverse proxy / tunnel / VPN) and set `FORCE_HTTPS=true` so session cookies are
  marked `Secure`. Do not port-forward the raw Flask server to the internet.
- **Meta safety:** campaign drafts are always created `PAUSED`; pausing/activating an existing
  campaign requires an explicit confirmation in the UI.
- **Login rate limit:** 8 failed attempts per IP+login in 10 minutes are blocked temporarily.

---

## 9. Data, backup & testing

- `data/company.db` (SQLite, WAL): users, invites, chats, tasks, AI chats, file index, notifications.
- `data/team_files/`: team chat uploads. `data/ai_files/`: AI-generated designs/videos (private).
- `data/tmp/`: temporary render files (safe to delete when the app is stopped).
- `data/.session_secret`: auto-generated session signing key (keep it; deleting it logs everyone out).
- **Backup:** copy the `data/` folder (and `.env` if you want to keep keys).
- **Smoke test:** `venv\Scripts\python.exe test_hub_smoke.py` — creates a temporary database,
  checks portal/console compatibility, setup/login, roles, CSRF, team chat, tasks, invites,
  settings visibility and the AI help route. It never touches your real database or `.env`.

### Files added / changed

```
auth.py          passwords, sessions, CSRF, setup/invite helpers, decorators
company.py       SQLite store: users, threads, messages, files, tasks, AI, notifications
providers.py     multi-provider router (text/image/video, council, classifier, env editor)
meta_ads.py      Meta Marketing API client + AI strategist
video_maker.py   local CPU video studio (Pillow + ffmpeg + edge-tts)
ai_workspace.py  mode detection and handlers for chat/design/video/council/ads
telegram_bot.py  free Telegram long-polling bot + notifications
hub.py           hub pages + team/task/settings/account APIs
ai_routes.py     AI workspace APIs and private file serving
ads_routes.py    Meta Ads APIs (managers only)
templates/       hub_base, login, join, dashboard, workspace, team, ads, connections
static/          hub.css, hub.js, dashboard.js, workspace.js, team.js, ads.js, connections.js
app.py           registers blueprints, auth, CSRF guard, starts Telegram bot
.env.example     all hub settings (free AI keys, Meta, Telegram, video)
test_hub_smoke.py  automated smoke test (temporary database)
```

### Known limits

- **Weak-PC friendly:** everything heavy runs in the cloud (free tiers) or on CPU; no GPU is
  required. Local Ollama is a fallback and may be slow on 4 GB VRAM — prefer free cloud models.
- **Knowledge base in the hub:** retrieval has a 6-second deadline and pauses for
  `HUB_KB_RETRY` seconds (default 600) if it fails or returns nothing, so chat stays responsive.
- **YouTube/TikTok/Vimeo publishing and WhatsApp** are not built in; download the MP4/design
  and upload manually where needed. Telegram is the supported mobile channel.
- **Arabic text in generated images:** image models vary in rendering Arabic typography;
  captions/voiceover in the video studio handle Arabic well.
- **Disk space:** the promo renderer writes temporary JPEG frames; a few hundred MB free is
  recommended for longer videos.
