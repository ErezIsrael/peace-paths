<p align="center">
  <img src="./assets/readme/hero.svg" width="100%" alt="Peace Paths — AI-powered tracker of concrete peace initiatives across the Middle East. Monitors 75 RSS feeds, classifies with llama.cpp, displays solution cards with phase progression and momentum in three languages.">
</p>

---

<p align="center">
  <strong>AI-Powered Peace Tracker</strong> · <a href="https://peace-paths.pages.dev">Live Dashboard</a> · <a href="#architecture">Architecture</a> · <a href="#getting-started">Getting Started</a>
</p>

---

Peace Paths monitors **75 RSS feeds** across the Middle East, classifies articles with a self-hosted LLM, and groups them into **solution cards** showing phase progression, momentum, and event counts — in **three languages** (English, Hebrew, Arabic).

Each tracked initiative shows where it stands: from active conflict through ceasefire talks, draft agreements, and signed deals — or whether momentum is stalling.

## Key Features

| Feature | Detail |
|---------|--------|
| **75 RSS feeds** | Regional news, think tanks, UN sources, OSINT |
| **Two-pass AI** | Keyword pre-filter → batch LLM classification (size 10) |
| **Solution cards** | Phase tracking · Momentum scoring · Narrative summaries |
| **Trilingual** | English · עברית · العربية (LLM-translated with domain glossary) |
| **Self-hosted** | llama.cpp on local network · no external API keys for inference |
| **Real-time** | Hourly fast updates · Daily full refresh · Auto-refresh every 15 min |

---

<img src="./assets/readme/section-architecture.svg" width="100%" alt="Architecture section divider">

## Architecture

<img src="./assets/readme/architecture.svg" width="100%" alt="Data flow: 75 RSS feeds → keyword filter → LLM classification (llama.cpp) → solution cards with phase/momentum/narrative → data.json → Cloudflare KV → static frontend on Cloudflare Pages">

```
RSS feeds (list is local config) → Keyword Filter → LLM (any OpenAI-compatible server) → Solution Cards → data.json → Cloudflare KV
                                                                                      ↓
                                                                            Frontend (Pages)
```

| Component | Technology |
|-----------|------------|
| AI inference | any OpenAI-compatible server — llama.cpp, vLLM, Ollama, or a hosted API |
| AI model | `AI_MODEL` env var; if empty the pipeline asks the server what it serves |
| Frontend | Static HTML/JS/CSS (trilingual) |
| Data storage | Cloudflare KV (`peace-data`) |
| Data delivery | Cloudflare Pages Function (`/data.json`) |
| Hosting | Cloudflare Pages (auto-deploy from GitHub) |

---

## Getting Started

### Prerequisites

- Python 3.10+
- Node.js + npm (for Wrangler)
- A llama.cpp server running on your local network

### Setup

```bash
# Clone and enter
git clone https://github.com/ErezIsrael/peace-paths.git
cd peace-paths

# Configure environment
cp .env.example .env
# Edit .env: LLAMA_CPP_URL, AI_MODEL, CLOUDFLARE_API_TOKEN, CLOUDFLARE_ACCOUNT_ID,
#            CLOUDFLARE_KV_NAMESPACE_ID

# Configure what the site tracks. These files are local config and are not in git; the
# repository ships a mock for each one. See CONFIG.md for what each file decides.
cp rss-feeds.example.json rss-feeds.json          # which sources to read
cp categories.example.json categories.json        # which subjects to track
cp prompts.example.json prompts.json             # the editorial policy, in words
cp source-profiles.example.json source-profiles.json   # how each publisher leans
cp stakeholders.example.json stakeholders.json    # who to contact about each subject
cp wrangler.example.toml wrangler.toml            # your KV namespace id
```

### Local Development

```bash
# One local server, on :8766. It serves the real tracked frontend (app/) and reads the real
# app/data.json, so what you see is what deploys.
python test/dev-serve.py
```

The pipeline reads and writes `app/data.json`, so running the pipeline and then this server shows
the current data with the current frontend. `PP_DATA_FILE`, `PP_SERVE_DIR` and `PP_SERVED_FROM=snapshot`
are there to test the stale/snapshot banner against a fixture.

### Running the AI Pipeline

```bash
# Quick update — last 6 hours, merges into existing data (the window overlaps so a skipped run
# cannot lose news; .state/seen.json keeps already-judged articles from being re-classified)
python ai-analyze-prod.py --fast

# Full run — 7-day window, overwrites data
python ai-analyze-prod.py --daily

# Local only — skip KV upload
python ai-analyze-prod.py --fast --skip-upload

# Keyword only — skip LLM inference
python ai-analyze-prod.py --fast --fetch-only
```

### Deploy Data to Cloudflare KV

```bash
# the namespace id is local config: .env → CLOUDFLARE_KV_NAMESPACE_ID (wrangler kv namespace list)
npx wrangler kv key put "data.json" \
  --namespace-id="$(grep CLOUDFLARE_KV_NAMESPACE_ID .env | cut -d= -f2)" \
  --path="app/data.json" --remote
```

---

## Automated Updates

The updates run on the machine that hosts the model, as user-level systemd timers — not on the
laptop a clone runs from:

| Timer | Schedule | Service |
|-------|----------|---------|
| `peace-paths-fast.timer` | every 2 h, 07:00–21:00, plus 01:00 and 05:00, ±10 min jitter | `peace-paths-fast.service` (15 min timeout) |
| `peace-paths-daily.timer` | daily at 02:00 | `peace-paths-daily.service` (4 h timeout) |

```bash
ssh "$PT_AI_SERVER" "systemctl --user list-timers --all | grep peace"      # what is scheduled
ssh "$PT_AI_SERVER" "journalctl --user -u peace-paths-fast.service -n 40"  # what it did
```

`PT_AI_SERVER` is this deployment's `user@host`, set in `.env` (see `CONFIG.md`). The Windows Task
Scheduler scripts that used to live in this tree are gone; the timers above replaced them.

---

## Project Structure

```
peace-paths/
├── ai-analyze-prod.py          # Production AI pipeline (two-pass, trilingual)
├── CONFIG.md                   # the local-only config files and their mocks
├── *.example.json              # mocks: feeds, categories, prompts, source profiles, stakeholders
├── categories.json             # which subjects are tracked — local only (gitignored)
├── rss-feeds.json              # which feeds are read — local only
├── prompts.json                # the editorial policy, in words — local only
├── source-profiles.json        # publisher lean and region — local only
├── test/dev-serve.py           # local server on :8766, serves app/
├── app/                        # Live frontend → GitHub → Cloudflare Pages
│   ├── index.html              # lang="he" dir="rtl"
│   ├── app.js                  # Frontend logic
│   ├── styles.css              # Alternating card colors, narratives
│   ├── translations.json       # Trilingual UI strings
│   ├── robots.txt              # crawler policy + sitemap pointer
│   ├── _routes.json            # which paths Pages Functions handle
│   └── data.json               # generated — local memory, uploaded to KV, never committed
├── functions/
│   ├── data.json.js            # serves data.json from KV, falls back to the last good publish
│   ├── health.json.js          # the pipeline's own report: last run, feeds, AI stage counters
│   ├── events/[id].json.js     # a tracker's full event archive, on demand
│   ├── s/[id].js               # server-rendered history page per tracker
│   └── sitemap.xml.js          # home + every tracker × 3 languages, derived from the payload
├── tools/                      # the runnable checks: test-functions.mjs, check-*.py, eval-*.py
└── admin/                      # Admin panel (local only)
```

---

<p align="center">
  <a href="https://github.com/oil-oil/beautify-github-readme">
    <img src="./assets/readme/made-with-beautify.svg" width="300" alt="README made with beautify-github-readme">
  </a>
</p>

---

[MIT License](LICENSE)
