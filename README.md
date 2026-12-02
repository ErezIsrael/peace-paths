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

## The contract a change is reviewed against

`engine/docs/invariants.md` holds the properties every site this engine runs has to keep — what the
archive is, what attestation means, what config decides, what a check owes you. The measurements and
experiments that led to each rule are in `AUDIT-2026-11.md`; the rules are here because a measurement
goes stale and a rule does not.

## This repository is one deployment; the engine is a separate project

The machinery here (pipeline, `pt`, Pages Functions, checkers) is **papertrail**, generic on
purpose: a site is its config files, not its code. The engine lives in its own public
repository — <https://github.com/ErezIsrael/papertrail>, tagged `v0.1.0` — and reaches a site
as a pinned copy, never fetched at runtime. `tools/papertrail-export.py` builds
that copy and prints what left verbatim, what left transformed (the HTML shell becomes markers a
build fills from `site.json`), and what stayed here with a reason — this site's frontend brand, its
corpus fixtures, its diary, its deployment scripts.

    python tools/papertrail-export.py --dest ../papertrail

The seam is written down in `engine/CONTRACT.md` (config in, payload out, who deploys); the rules the
engine will not trade away, each with the measurement that taught it, are in
`engine/docs/invariants.md`. Nothing about this site's Pages project, URL or KV keys changes.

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

### The front door: `pt`

One engine can hold more than one site. `pt.py` is the door: it resolves which directory is a site
(`sites/<slug>/site.json`, or `site.json` at the repository root for the single-site layout this
deployment still uses), and it owns the questions the pipeline used to answer implicitly.

```bash
python pt.py new quiet-ledger --name "Quiet Ledger" --tagline "what moved" \
       --languages en --base-url https://quiet-ledger.example --feeds candidates.json
python pt.py sites                     # what this checkout holds, and where each site's state is
python pt.py doctor --site peace       # can this machine run it: config, endpoint, locks, state
                                     #   ... including who else in this checkout wants the same AI
                                     #   endpoint, and who is holding it right now
python pt.py check                     # the whole offline battery
python pt.py build  --site peace       # assemble the deploy tree, without deploying anything
python pt.py serve  --site peace       # local preview of the built tree on :8766
python pt.py run    --site peace --fast|--daily|--fetch-only
python pt.py publish --site peace --dry-run    # what a publish would write, key by key
```

Three guarantees this file keeps, each pinned by `tools/check-pt.py`:

- **`build` never deploys and never copies runtime state.** A site's `data.json` is memory that
  lives in KV; a deploy tree that contained one would serve a snapshot of whenever the tree was
  built. The built tree is checked for the files a Pages project needs (`_headers`, `_routes.json`,
  `robots.txt`, `functions/`) and for the absence of state.
- **`publish` does not write to Cloudflare.** The pipeline publishes, because it holds the lock,
  snapshots the previous payload and writes health last. `pt publish` only reports.
- **`doctor` never prints the value of a secret**, only whether it is set; and it reports a site
  with no subject config as a blocking problem rather than a green light.

Building one site does not touch another site's tree, state or lock — measured in
`tools/check-pt.py`, which plants a throwaway second site, builds both, and compares.

A second site in this checkout is scaffolded, run, built and served by the same door; `pt run --site`
points the pipeline at that directory with `PT_SITE_DIR`, and unset it changes nothing:

```bash
python pt.py run   --site quiet-ledger --fast --skip-upload --fetch-only   # no model needed
python pt.py build --site quiet-ledger && python pt.py serve --site quiet-ledger --port 8770
python pt.py sites     # ◆ quiet-ledger (sites/)   ◆ peace (repository root), separate state and locks
```

`tools/check-new-site.py` drives exactly that lifecycle offline against a localhost fixture feed and
asserts the refusals too: no feed answering means no site, and a built page must name *its* site in
its title, social card, structured data and `robots.txt` sitemap line. Publishing a second site is a
different matter — its own repository, Pages project and KV namespace — and has never been done here.

The pipeline reads and writes `app/data.json`, so running the pipeline and then this server shows
the current data with the current frontend. `PP_DATA_FILE`, `PP_SERVE_DIR` and `PP_SERVED_FROM=snapshot`
are there to test the stale/snapshot banner against a fixture.

### Starting a site from a question: `pt wizard`

The wizard is the engine's front door, and it stays local: it writes config, runs, builds and serves,
and never touches Cloudflare.

```bash
python pt.py wizard                       # asked at a keyboard
python pt.py wizard --slug my-site --answers answers.json --yes   # the same path, unattended
```

Six questions — what the site is about, what to call it, which languages, where it reads from, which
AI endpoint, whether to do the first run — and then the part nobody wants to do by hand: it searches for
sources with whatever this machine has (`PT_SEARCH_URL` — a self-hosted metasearch endpoint answering
JSON, which is SearXNG's shape — beats a `websearch` wrapper on PATH, and a machine with neither is told
so out loud), finds the feeds the pages it finds advertise, adds query feeds built from the subject's own
words, fetches every candidate with the pipeline's own fetcher, and proposes trackers from the headlines
those sources actually printed. The search answer is filtered by class, in front of you: measured on one
real metasearch answer for a rail-corridor subject — 17 results, 8 of them WhatsApp, Meta and Wikipedia
links and two PDFs, 6 real trade publishers — so a chat link never eats a discovery slot, and a PDF is
never fetched on the way to finding a feed. Run here against a real subject
(“the Eilat freight railway and the customs terminals serving it”) on the local router:

| what it measured | what it decided |
|---|---|
| 9 candidates, 8 answered, oldest item 2012-06-11 | probed before anything was written |
| 3 Google News query feeds: 47% on-subject, nothing since 2014 | `stale` — not chosen |
| 5 Globes section feeds: fresh, 0% on-subject in English words | `keep: general`, and said so |
| those 5 publish Hebrew, the site publishes English | warned before writing any file |
| 5 trackers proposed from 60 fetched headlines | 1 survived the evidence gate, 4 refused with reason |
| the first run | 35 articles → 4 rows in 24 s, `sites/corridor-monitor/app/data.json` |

What it will not bend, pinned by `tools/check-wizard.py` (63 checks, offline): no scaffold before a
source answers; recency inside the 7-day window a run reads before relevance counts at all; no
tracker whose keywords appear in no fetched headline; the site's languages checked against the script
its sources actually write in; a missing required answer stops the run instead of being guessed; the
configured search endpoint is the one that runs even when a wrapper sits on PATH; one page per site for
discovery but a feed found by search is kept as itself; and no Cloudflare call — publishing needs a KV
namespace, a Pages project and a human.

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

# What the fetch corpus holds, and what each feed last did
python ai-analyze-prod.py --corpus-status
```

Fetches are remembered. `corpus/articles.sqlite` — one file per engine checkout, shared by every site
in it — keeps each item as it arrived plus each feed's `ETag` / `Last-Modified`. A second ask for the
same feed is conditional and usually answered `304 Not Modified`, and a feed that answers with nothing
(an error, an empty document, a `304`) gets back what it gave earlier, within
`corpus_retention_days`. That is what audit 34 cost: RSS returns about a week, so a fetch that failed
and was not kept cannot be re-fetched later. Verdicts are never shared between sites — only the raw
text and the fetch validators are.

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
