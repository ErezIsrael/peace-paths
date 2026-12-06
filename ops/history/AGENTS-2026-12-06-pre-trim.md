# ☮️ Peace Paths

AI-powered tracker of concrete peace initiatives across the Middle East.

[Live](https://peace-paths.pages.dev) · [Source](https://github.com/ErezIsrael/peace-paths)

---

## Architecture

```
RSS feeds (72 here; the list is local config) → ai-analyze-prod.py (two-pass: keyword + batch LLM) → app/data.json → Cloudflare KV
                                                        ↓
                                              Pages Function → /data.json
                                                        ↓
                                              Frontend (GitHub → Pages)
```

- **AI Pipeline** (`ai-analyze-prod.py`): Fetches the configured RSS feeds → keyword prior + batch LLM classifies articles → groups by solution → generates narratives, phases, momentum → writes `app/data.json` → uploads to Cloudflare KV. All text is trilingual (`{en, he, ar}`).
- **Pages Function** (`functions/data.json.js`): Serves `data.json` from KV at `/data.json`, falling back to the `data.json.prev` snapshot. `functions/health.json.js` serves the pipeline run report at `/health.json`; `functions/events/[id].json.js` serves per-solution archives.
- **Frontend** (`app/`): Static HTML/JS/CSS. The language a first-time reader gets, the languages
  offered, the site's name and its address all come from the payload's `meta` (built from
  `site.json`), not from the code. Default language for this deployment is Hebrew (RTL).
  Deployed via GitHub → Cloudflare Pages auto-deploy.
- **Admin Panel** (`admin/`): Local-only UI, never deployed. Its **General** tab is the site's own
  settings and timings: who the site is (`site.json`), every engine knob in force with the engine's own
  range, when the updates run, and what the last run did — split by machine, because those three live
  in three places. It holds no field list or range of its own: it renders the engine's `--settings`
  report and reads/writes the systemd timer units on the update server. Other tabs: categories,
  prompts, narratives, verify, the update server.

---

## What this repository is, and what it is not

This is the **Peace Paths site**: its subject, its sources, its wording, its frontend, its memory — and a
**pinned copy** of the `papertrail` engine that turns that into a page.

| | where it lives | who edits it |
|---|---|---|
| the engine (pipeline, `pt.py`, Functions, template frontend, engine checks) | authored in `projects/papertrail`; here as a copy pinned at a tag in `ENGINE.lock` | only there. Never here |
| the site (subject, feeds, categories, prompts, vocabulary, `site.json`, `app/`, `admin/`, `tools/check-admin.py`, this file) | here | here |
| runtime state (`app/data.json`, `app/health.json`, `.state/`, `.locks/`, `corpus/`, `staging/`, `build/`, `public/`) | here, gitignored | nothing — the pipeline writes it |

Rules that follow from that:

- **This checkout holds no engine source of its own.** `ai-analyze-prod.py`, `pt.py`, `functions/` and the
  engine's `tools/check-*.py` you see here are the pinned copy named by `ENGINE.lock`. (`app/` is the
  exception and it is *not* a copy to obey: it is this site's finished frontend, and the vendoring tool
  treats it, `README.md`, `.gitignore` and this file as the site's own and never overwrites them.) A fix
  made to an engine file here is invisible to the engine and is overwritten by the next bump.
- **Engine work happens in another pi project.** Open the session in
  `C:/Users/Erez/.pi/agent/projects/papertrail`, which has its own `AGENTS.md` describing that tree. A
  session opened *here* treats those files as read-only and answers engine questions by reading the
  pinned copy, which is the version this site actually runs.
- **Do not edit engine files in this checkout.** A site receives the engine by bumping its pin:
  ```bash
  python -X utf8 tools/papertrail-vendor.py --dest . --revendor --tag vX.Y.Z
  python -X utf8 tools/run-checks.py        # then commit ENGINE.lock as the record
  ```
  The engine is found by walking up from this directory to `../papertrail`; `--engine` is only needed if
  the engine checkout is somewhere else. `--revendor` leaves files this site changed alone; `.gitignore`
  and `AGENTS.md` are this site's and are never replaced.
- **`python -X utf8 tools/check-pin.py` proves the pin.** It compares every file the pinned commit ships
  against what is on disk, and it also refuses a site that still holds something a newer engine keeps for
  itself (`examples/…`, which pins up to v0.9.30 copied in). If an outage ever forces a hand-fix to an
  engine file here, that fix must go upstream and the pin moved forward, or this check stays red — a pin
  that misdescribes the code beside it poisons every later decision about whose change a file is.
- **Frontend changes are site work** and still follow the version-bump + push + live-verify pipeline
  below. Engine behaviour changes reach this site only through a pin bump.

---

## Environments

| Environment | Port | Data Source | Purpose |
|-------------|------|-------------|---------|
| **local** | 8766 | `app/data.json` (AI output), serving `app/` directly | Verify rendering before committing. |

**Data flow:** AI writes `app/data.json` → local server reads it → verified → commit `app/` to Git → push → Cloudflare auto-deploy. Data uploaded to KV separately.

**One frontend, one truth.** The local server serves the tracked `app/` directory — there is no
private copy of the frontend anywhere in the tree. A copied mirror existed until 2026-11-30 and had
silently drifted in all four core files (`app.js`, `index.html`, `styles.css`, `translations.json`),
which made every verification run against it meaningless. Point it elsewhere with `PP_SERVE_DIR` /
`PP_DATA_FILE` when you need fixtures.

---

## Development Workflow

**Every change follows this mandatory pipeline — no exceptions:**

1. **Implement the fix/feature** — Edit the relevant files in `app/`.
2. **Bump version** — Increment the version string in `app/app.js` (e.g. `v0.5.0` → `v0.5.1`). Patch for bugfixes, minor for features.
3. **Commit & push to Git** — `git add`, `git commit` (descriptive message), `git push`. Cloudflare Pages auto-deploys in ~2 sec.
4. **Verify on live site** — Open `https://peace-paths.pages.dev/` in the browser (use mobile viewport for responsive issues). Confirm the change is visible and correct.
5. **Only mark the task as DONE after step 4 passes.**

**If verification fails:** Fix the issue, bump version again, commit, push, and re-verify. Do not declare the task complete.

**Before pushing any pipeline change, run the whole battery:** `python tools/run-checks.py` (add
`--live` for the checks that call the model or the published site). It runs every checker in this
repo — twelve offline today, and a fresh clone of this repository must run all twelve against the shipped
`.example` mocks — prints the verdict of each, and exits with the number of failures, so "all green"
is one command and one number rather than ten commands and a memory of which ones read real config,
which read example config, and which read a fixture.

**Rules:**
- **NEVER commit `app/data.json`** to Git — served from KV.
- **NEVER deploy frontend via `npx wrangler pages deploy`** — use GitHub push only.
- `npx wrangler` is for **KV data and Workers only** — never for frontend deployment.

---

## ⚠️ Deployment Rules

| Component | Deployment |
|-----------|------------|
| Frontend (`app/`) | **Commit to Git → push to GitHub → Cloudflare auto-deploy** (~2 sec) |
| Data (`app/data.json`) | Upload to KV via `wrangler kv key put` |

- **NEVER commit `app/data.json`** to Git — served from KV.
- **NEVER deploy frontend via `npx wrangler pages deploy`** — use GitHub push only. This is MANDATORY.
- `npx wrangler` is for **KV data and Workers only** — never for frontend deployment.

---

## ⚠️ Two repositories, one seam (decided 2026-12-03)

- **`ErezIsrael/papertrail`** = the generic engine: pipeline, `pt`, Pages Functions, checkers,
  `.example` configs, `CONTRACT.md`, `docs/invariants.md`, one default template. No corpus, no site
  brand, no deployment of its own.
- **This repository** = one live deployment: its Pages project (`main` → output dir `app` →
  `peace-paths.pages.dev`), its local config, its corpus fixtures, its frontend, its admin panel,
  its diary.
- **The live site does not move.** Do not re-point this Pages project, change its output directory,
  rename its KV keys, or make a real second site here. New sites get their own repositories and
  their own
  Pages projects — one git connection counts toward **5 Pages projects**, which is why the engine is
  not a monorepo.
- **`sites/<slug>/` in this checkout is for *running* a site locally, never for publishing one.** `pt new`
  and `pt wizard` scaffold there; `pt run --site <slug>` points the pipeline at that directory through
  `PT_SITE_DIR`; the checkers plant throwaway sites under `sites/` and remove them. A site's config under
  `sites/` is source, while its `public/` deploy tree, `.state`, `.locks`, `staging/`, `.env` and
  `app/data.json` are runtime and ignored. The worked example of a real second site is **not** here: it is
  `projects/papertrail/sites/inspection-watch`, its own git repository carrying its own pinned copy, with
  the editorial files that made it copied into `projects/papertrail/examples/inspection-watch/`.
- The engine reaches a site as a **pinned copy**, never fetched at runtime, and the pin is a claim about
  bytes that gets checked:
  ```bash
  python -X utf8 tools/check-pin.py      # every file the pinned commit ships, against what is on disk
  ```
  `tools/papertrail-export.py` is the other direction and is a deployment tool of mine, not the site's
  update path: it pushed mechanism out of this checkout into the engine repository while that was the only
  way to author engine code. Engine code is authored in the engine repository now, so a site only ever
  *receives* — with `--revendor`.
- Engine code must not name this deployment: no `peace-paths.pages.dev`, no Pages project name, no
  KV namespace id, no tracker ids. Tools read `base_url` from `site.json` and trackers from
  `categories.json`.
- A check with no fixture data **skips loudly** and says what to bring; it never crashes and never
  passes an unmeasured rule.
- **The fetch corpus is shared, verdicts are not.** `corpus/articles.sqlite` belongs to the engine
  checkout, so every site in it reads and writes one file: conditional GET, and a feed that answers
  with nothing is refilled from within `corpus_retention_days`. What the second site inherits is the
  text and the fetch validators — never a category, a tier, a vocabulary or a translation.

## Project Structure

```
peace-paths/
├── ai-analyze-prod.py      # Production pipeline (two-pass, trilingual, narratives)
├── CONFIG.md               # What the local-only config files are for, and their examples
├── *.example.json          # Mocks: categories, vocabulary, taxonomy, stakeholders, source profiles, feeds, prompts
├── categories.json         # which subjects this site tracks — LOCAL ONLY (gitignored)
├── vocabulary.json         # word lists + the reader-facing sentence templates — LOCAL ONLY
├── rss-feeds.json          # which feeds are read — LOCAL ONLY (gitignored)
├── rss-feeds.retired.json  # feeds removed for silence/errors — LOCAL ONLY
├── prompts.json            # the editorial policy in words — LOCAL ONLY (gitignored)
├── source-profiles.json    # publisher lean/region — LOCAL ONLY (gitignored)
├── stakeholders.json       # per-subject contacts — LOCAL ONLY (gitignored)
├── taxonomy.json           # --review-taxonomy output — LOCAL ONLY (gitignored)
├── wrangler.toml           # KV namespace id for local wrangler use — LOCAL ONLY
├── sync-local-config.sh    # pushes the local config to the update server (git does not carry it)
├── .env                    # URLs, ids, tokens (gitignored)
├── local-config/           # the operator's working copies of the above (gitignored)
├── app/                    # LIVE frontend (committed → GitHub → Pages)
│   ├── index.html          # lang="he" dir="rtl"
│   ├── app.js              # Frontend logic (default: Hebrew)
│   ├── styles.css          # Alternating card colors, narrative layout
│   ├── translations.json   # Trilingual UI strings
│   ├── fonts/              # Subset WOFF2 built by tools/build-fonts.py (committed)
│   ├── og.png              # Social preview card (tools/build-og.py)
│   ├── 404.html            # Real 404 (Pages SPA fallback otherwise serves index.html)
│   ├── _headers            # Asset caching rules
│   └── data.json           # Generated (gitignored, uploaded to KV)
├── test/
│   └── dev-serve.py        # Local server on :8766 — serves app/, proxies /data.json
├── functions/
│   ├── data.json.js        # Pages Function — data.json from KV, snapshot fallback
│   ├── health.json.js      # Pages Function — pipeline run report
│   └── events/
│       └── [id].json.js    # Pages Function — events/<id>.json archive
├── admin/                  # Admin panel (local only, committed) — General settings/timings first tab
└── staging/                # Intermediate pipeline outputs
```

---

## Key Details

| Item | Value |
|------|-------|
| RSS feeds | 72 active in `rss-feeds.json` (local only); 17 retired in `rss-feeds.retired.json` |
| Classification | Two-pass hybrid: keyword filter + batch LLM (size 25) |
| LLM | any OpenAI-compatible server — `LLAMA_CPP_URL` env var, server root, no address in git |
| AI model | `AI_MODEL` env var; if empty, `_resolve_model()` asks the server (`/v1/models`) and prints its choice. No model name is baked into the code |
| Translation | LLM-based; the whole ask is local config — `prompts.json → translation.system` / `.rules` / `.he_glossary` / `.ar_glossary`, optional `.user`; terms the site also repairs live in `vocabulary.json → calque_repairs` |
| Categories | `categories.json` (local only) — see `categories.example.json` |
| Endpoint queue | The model is one resource, so the stages that ask it take a second lock keyed by the endpoint **host**, kept in the checkout's `.locks/ai-endpoint-<host hash>.lock` — not in the site directory. A site waits up to `endpoint_wait_minutes` (default 8), then **stops without publishing** and says so in `health.json` (`stopped`, `published: false`, `stillPublishedAt`, `endpoint`). Fetches and `--fetch-only` runs are outside the queue. `pt doctor` and `--status` print who holds it. `PT_ENDPOINT_LOCK=off` turns it off (health then warns). Pinned by `python tools/check-endpoint-lock.py` |
| Fetch corpus | `corpus/articles.sqlite`, **one per engine checkout, shared by every site in it**: every fetched item as it arrived, plus each feed's `ETag` / `Last-Modified` / last status / failure streak. Asks are conditional (`304` is not a feed failure), and a feed that answers with nothing — error, empty, `304` — is refilled from it within `corpus_retention_days`. Verdicts are never shared: category, tier, vocabulary and translation stay per site. `python ai-analyze-prod.py --corpus-status`, `PT_CORPUS=off` to disable, pinned by `python tools/check-corpus.py`. "Fetch corpus" means this file; the saved payload/article files under `tests/fixtures/` are **fixture data**, which is what a checker means when it says it has none |
| KV namespace | `peace-data`; the id is local config — `CLOUDFLARE_KV_NAMESPACE_ID` in `.env`, and `wrangler.toml` (gitignored) |
| Default language | `he` (RTL) — set in `site.json`, published as `meta.defaultLanguage` |
| Site identity | `site.json` (gitignored, example `site.example.json`): `slug`, `name`, `tagline`, `base_url`, `languages`, `default_language`, optional `language_names` — published as `data.json → meta` and read by `app/app.js`, `functions/s/[id].js` and `functions/sitemap.xml.js`. **No name, address or language list is hardcoded in the engine or the functions** |
| Tracker frame | A `categories.json` row may carry `"frame": "facet"` — a slice of the subject with no stage ladder. Absent means `process`. A facet publishes `phases: []` / `phaseIndex: null`, is never asked what stage it reached, and cannot report a stage change. The narrative ask gets one sentence, `{STAGE_LINE}`, that states either the rung or that there is none. `python tools/check-frames.py` pins it |
| Tuning | `site.json → tuning` sets the 23 numbers that decide what a reader sees (run windows, the archive/milestone merge cuts, cross-listing thresholds, inline row counts, translation cache size, `staleAfterHours`). Absent means the default; `site.example.json` lists every one at its default. `python tools/check-tuning.py` proves the knobs are wired and that a bad value is reported and ignored |
| Cross-listing | An event may carry `also_in` — up to two other published subjects it is **read** from — and a solution carries `sharedWith`. Membership stays single: the row belongs to one tracker, so `keyMetric`/`initiativeCount`/`signalCounts`/`sourceMix` count rows once. Decided by the keyword prior at measured thresholds, recomputed over the whole archive at the publish boundary, rendered as a chip in the archive and on `/s/<id>` |
| Languages | `site.json → languages` drives everything language-shaped: the fields a text carries, the translator's ask and answer shape, the term lists it reads (`prompts.json → translation.<lang>_glossary`), and which scripts count as contamination. The engine writes in English (`WORK_LANG`) and keeps that field internally, even on a site that publishes no English. `python tools/check-languages.py` pins it; `tools/check-vocabulary.py` fails on a language-code literal anywhere in the engine except four named tables |
| Env vars | `LLAMA_CPP_URL`, `AI_MODEL`, `LLAMA_API_KEY`, `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_KV_NAMESPACE_ID` |
| Published payload | KV holds the **publish view** of `app/data.json` (AI 2.2.0 `_publish_view()`): compact JSON, fields the UI never reads dropped, `recentEvents` (40 newest, tagged with `solutionId`) for the activity feed, and only 2 recent events per solution inline. ~115 KB raw / ~36 KB brotli. The local file stays the long-term memory (~450 KB) and is deliberately larger. |
| Event archives | Each solution's full event history is a separate KV key `events/<id>.json`, fetched on demand by the card's "📂 כל האירועים (N)" layer and served by `functions/events/[id].json.js` (id validated against `^[a-z0-9][a-z0-9-]{0,79}$`). The frontend only asks when `data.eventsFiles` is true, which the pipeline sets only after every file uploaded. |
| `/data.json` caching | Served by `functions/data.json.js` with KV `cacheTtl: 60` + cacheable response headers. `no-store` there would mean an origin KV read per view. (The CDN itself does not cache Pages Function responses on this plan.) |
| Fonts | `tools/build-fonts.py` subsets Heebo (HE/LT) and Noto Naskh Arabic into `app/fonts/*.woff2`; `styles.css` selects them by `unicode-range` so Arabic glyph data is only fetched in Arabic mode. The old `inter-variable.ttf` had **no Hebrew or Arabic glyphs** — Hebrew was falling back to a system font. Regenerate after changing the site's text; `--dry-run` prints codepoint coverage. |

---

## Local Development

```bash
# Local verification — serves the tracked app/ against the pipeline's data.json (port 8766)
cd test && python dev-serve.py

# Fixtures instead of live output:
PP_SERVE_DIR=../app PP_DATA_FILE=./fixtures/tiny.json python dev-serve.py
# Force the frontend's "last good publish" banner:
PP_SERVED_FROM=snapshot python dev-serve.py
```

---

## Running the AI Pipeline

```bash
# Daily — full 7-day window, overwrite data.json, upload to KV
python ai-analyze-prod.py --daily

# Fast — last 2h, merge into existing data, upload to KV
python ai-analyze-prod.py --fast

# Skip KV upload (write local file only)
python ai-analyze-prod.py --fast --skip-upload

# Keyword fallback (skip AI inference)
python ai-analyze-prod.py --fast --fetch-only
```

Deploy data to KV:
```bash
# the namespace id is local config: .env → CLOUDFLARE_KV_NAMESPACE_ID
npx wrangler kv key put "data.json" --namespace-id="$(grep CLOUDFLARE_KV_NAMESPACE_ID .env | cut -d= -f2)" --path="app/data.json" --remote
```

---

## Automated Updates — ⚠️ RUNS ON AI SERVER, NOT THIS LAPTOP

**The update services run on the AI server, NOT on this laptop.**
This laptop is off most of the time — the site updates regardless.

### Where the updates run

| Machine | Role | SSH |
|---------|------|-----|
| **AI Server** (`<AI_SERVER_IP>`) | Runs llama.cpp + Peace Paths update timers | `ssh erez@<AI_SERVER_IP>` |
| This laptop | Development only — do NOT run updates here | N/A |

> **Do not hardcode the AI server's LAN IP in this repo** — find it in the server's `.env` (`LLAMA_CPP_URL`).

> **Do not hardcode the AI server LAN IP in this repo.** Find it in the server's  (see ).

### Server-side update services (user-level systemd timers)

The updates run as **user-level systemd timers** on the AI server (`erez@<AI_SERVER_IP>`):

| Timer | Schedule | Service | Timeout |
|-------|----------|---------|--------|
| `peace-paths-fast.timer` | Every 2h 07:00–21:00 + 01:00/05:00 at night (10/day, ±10min jitter) | `peace-paths-fast.service` | 15 min |
| `peace-paths-daily.timer` | Daily at 2 AM | `peace-paths-daily.service` | 4 hours |

**Unit files on server:** `/home/erez/.config/systemd/user/peace-paths-{fast,daily}.{timer,service}`
**Project on server:** `/home/erez/peace-paths/` (same codebase, synced via `scp`)

### Managing the services

Two rules learned the hard way (audit 48):

- **`restart` on a `peace-paths-*.service` interrupts the update in flight.** These units are
  `Type=oneshot`: restarting one kills the run and leaves a site lock whose pid has already exited.
  Restarting the **timers** is safe. To run an update now, read `--status` then use `start`.
- **A remote `pgrep -f 'ai-analyze-prod.py --fast'` matches its own SSH command line**, so a poll loop
  built on it reports "still running" forever. Ask for the lock (`--status`), the unit state
  (`systemctl --user is-active`), or the run report timestamp instead.

```bash
# Check timer status
ssh erez@<AI_SERVER_IP> "systemctl --user list-timers --all | grep peace"

# Check service logs
ssh erez@<AI_SERVER_IP> "journalctl --user -u peace-paths-fast.service --since '1 day ago' --no-pager | tail -30"
ssh erez@<AI_SERVER_IP> "journalctl --user -u peace-paths-daily.service --since '1 day ago' --no-pager | tail -30"

# Check lock/status
ssh erez@<AI_SERVER_IP> "python3 ~/peace-paths/ai-analyze-prod.py --status"

# Trigger one update now (read --status first; --status creates nothing)
ssh erez@<AI_SERVER_IP> "cd ~/peace-paths && timeout 30 systemctl --user start --no-block peace-paths-fast.service"

# Restart timers after editing unit files
ssh erez@<AI_SERVER_IP> "systemctl --user daemon-reload && systemctl --user restart peace-paths-fast.timer peace-paths-daily.timer"

# Stop / Start updates
ssh erez@<AI_SERVER_IP> "~/peace-paths/stop-updates.sh"
ssh erez@<AI_SERVER_IP> "~/peace-paths/start-updates.sh"
```

### Deploying pipeline changes to the server — git, not scp

Both update services run `git pull --ff-only origin main` as `ExecStartPre` before the
pipeline starts, so **committing and pushing deploys the code**: `ai-analyze-prod.py`, `app/`,
`functions/`, `tools/`.

The **local config does not travel through git** (see `CONFIG.md`): `prompts.json`,
`categories.json`, `rss-feeds.json`, `source-profiles.json`, `stakeholders.json`, `taxonomy.json`.
Push them with `sync-local-config.sh` after editing them:

```bash
PP_SERVER=erez@<AI_SERVER_IP> ./sync-local-config.sh      # the address is not kept in git
git add -A && git commit -m "..." && git push origin main      # live on next run
ssh erez@<AI_SERVER_IP> "cd ~/peace-paths && git pull --ff-only origin main"   # or take effect now
```

Rules that keep this working:
- **Never edit files on the server by hand** — the pull is `--ff-only` and a local edit will
  block it. The last known-good copy of the runtime state is in `~/peace-paths-presync/`;
  the operator's copy of the local config is in `~/peace-paths-local/` on the server and
  `local-config/` on the laptop.
- **A `git pull` deletes files that git stopped tracking.** If a config file has just been
  untracked, restore it on the server from `~/peace-paths-local/` immediately after the pull.
- `app/data.json` on the server is the pipeline's **long-term memory** (milestones, weekly
  history, narratives). It is gitignored and must never be deleted or overwritten by a sync.
- To change the schedule/units: edit `~/.config/systemd/user/peace-paths-{fast,daily}.{service,timer}`
  then `systemctl --user daemon-reload`. Back up the unit first; they are not in git.

### Site invariants (measured, do not regress silently)

- **Payload:** the pipeline logs `publishing N KB + M/N event files (K KB) (local data.json is M KB)`. KV holds the
  slim publish view (~115 KB raw / ~36 KB brotli); the on-disk file stays the full memory.
  If you add a field to the publish view, the frontend must actually read it — otherwise
  drop it in `_slim_for_publish()`.
- **Event archives:** `events/<id>.json` in KV, written *before* `data.json` so the
  `eventsFiles` flag can be trusted. If you change the event shape, change both the archive
  files and the inline `recentEvents`/2-per-solution floor in the same commit — the frontend
  renders all three with the same row markup.
- **Caching:** `functions/data.json.js` reads KV with `cacheTtl: 60` (edge-cached value, so a
  page view is not an origin KV read) and must never return `no-store`. Measured caveat: the
  CDN does **not** cache Pages Function responses on this plan (probe-verified — the Function
  runs per request), so there is still 1 Function invocation per page view (free tier 100k/day).
- **Quiet tracks:** the grid renders `data.activeSolutions`; every solution in `data.solutions`
  with zero events and a narrative archive renders in the "quiet tracks" section (`renderQuietTracks`
  in `app/app.js`) as a collapsed disclosure whose panel reuses `buildLayeredCard`. So dormant
  entries in the publish view **are** read by the UI now — do not drop them from `_publish_view()`,
  and do not hide them from the UI again. `t('quietTracks')` / `noNewDevelopments` / `lastActivity`
  carry the labels in all three languages.
- **Fonts:** Hebrew/Arabic text requires `app/fonts/heebo-hebrew.woff2` (+ Arabic subset).
  Regenerate with `python tools/build-fonts.py`; check `--dry-run` coverage before changing
  the typeface. Never hand-add a TTF: an uncovered script silently falls back to system fonts.
- **Contrast & keyboard:** the dark and light themes measure 0 WCAG AA failures, and every
  collapsible is a real `<button aria-expanded aria-controls>`. Keep the contrast floor
  `--text-dim ≥ 5.9:1` on `--card` and don't reintroduce `href="#"` action links or
  `div onclick` toggles.
- **Fast-run cost:** a steady-state fast run is ~10 s, not ~130 s. It stays that way only if
  `.state/seen.json` and `.state/translation-cache.json` survive (see below). If the journal
  starts showing whole-window re-classification, those stores are gone or the keys changed.
- **Batch classification:** `_batch_classify()` appends its own output contract to the classifier
  system prompt (one `{"results": […]}` array, one object per article, same order). The shared
  single-article prompt plus `response_format: json_object` makes the model answer for the first
  article only, and the whole batch is then redone one call per article. Check the journal for
  `⚠ Batch JSON parse failed` after any prompt change.
- **Event resolution:** similarity is IDF-weighted over title+snippet inside a solution bucket,
  threshold 0.52, entity-gated, with a headline-subset rule. Judge any change with
  `python tools/check-clustering.py --fixture tests/fixtures/articles-2026-11-27.json` — it prints
  the old rule's merge groups next to the new rule's. 0.45 already merges different events that
  merely share a topic.
- **Keyword pass is advisory only:** a keyword match may attach a `<hint-category>` to an article,
  it may not assign sentiment/type/signal or skip the LLM. Every published judgement carries
  `classified_by` (`llm` | `keyword`) and `aiHealth.classifiedBy` shows the split — keep it honest.
- **The engine owns no words about this subject.** Category keywords come only from
  `categories.json`; the pre-filter's `exclude_terms`, the rescuing `subject_terms` and the headline
  `outlet_names` come only from `vocabulary.json` (missing file → the run continues with no
  exclusion policy and prints that it does). They used to be hard-coded (`_EXPANDED_KEYWORDS`,
  `EXCLUDE_KW`, `ME_OVERRIDE`, `_EXTRA_OUTLETS`), which meant a second subject inherited them.
  A keyword **tie** is now settled by the order categories appear in `categories.json`, never by
  dictionary order — measured: moving the lists changed 0 of 348 decisions that reach the LLM
  (113 hints and 14 pre-filters identical), and the 21 that changed were discarded conf-1 guesses.
  `python tools/check-vocabulary.py` pins the list shape, pins pass-1 counts over the 266-article
  fixture (82 hints / 20 pre-filtered), fails if a term list of three or more config words appears
  inside the pipeline, and asserts the tie-break.
- **The engine owns no sentence a reader reads.** The phase ladder, the direction words
  (advancing/stable/stalling), the phase-change and direction-change sentences, the momentum summary
  and the `developments` metric label all come from the `ui` block of `vocabulary.json`; a loanword
  the model writes instead of the site's term is repaired by `calque_repairs`. They used to be
  literals inside `detect_shifts` and the publish path — in English, Hebrew and Arabic — which meant
  a second subject inherited this site's phrasing, and the two momentum summaries had drifted apart
  (one counted active trackers, the other did not). Both now go through one `_momentum()` helper and
  `_connect()`; `tools/check-vocabulary.py` pins the exact wording a reader gets and fails if a
  Hebrew or Arabic word reappears in the code outside two named exemptions (the multilingual month
  table, and the translation rules still sitting in the batch translator's prompt).
- **`events[]` is the archive; `summary` is derived.** Never pop the newest event out of
  `events[]` to build `summary` — the frontend does not render `solution.summary`, and doing that
  deleted one event per solution per run (see AUDIT §12.1). Compare per-solution `eventCount`
  between two consecutive runs: only genuine new events may move.
- **A quiet window is not an AI failure.** The keyword fallback in `main()` requires
  `not classified_pairs and llm_answered == 0`. Triggering it on "nothing was relevant" re-inserts
  keyword verdicts and publishes `classificationMethod: "keyword-fallback"`, which turns on the
  warning banner in the live UI.
- **Publish order is snapshot → archives → `data.json` → `health.json`.** `upload_to_cloudflare(data,
  health=…)` copies the value currently in KV to `data.json.prev` *before* replacing `data.json`, and
  writes the health report *last* — if a run dies before publishing, the previous report stays in KV
  and its age is what makes the banner fire. Never publish without snapshotting, and never move the
  health write earlier. Snapshot is one generation deep; `events/<id>.json` has no snapshot.
- **`functions/data.json.js` owns the fallback chain and the `X-Peace-Paths-Data: kv | snapshot |
  none` header — `app.js` reads that header for the rescue banner.** Unusable means: <1000 bytes, no
  leading `{`, no trailing `}`, no `"solutions"`, `"solutions":[]`, or it does not parse (the shape
  check is trusted only if the value also parses). Snapshot responses keep a 15 s cache, not 120 s.
  Both unusable → 503 + `no-store`. Do not make the checks cheaper to "save CPU".
- **`/health.json` is the only evidence the site has about the pipeline.** `functions/health.json.js`
  answers 404 when there is no report — that is *unknown*, not healthy. `renderFreshness()` compares
  `data.lastUpdated` (falling back to `health.generatedAt`) against `health.staleAfterHours`, default
  **26 h** (a daily runs every 24 h; a skipped fast run is normal, a missed daily is the fault). Keep
  the banner re-evaluated on the 15-min refresh even when `lastUpdated` is unchanged — that is when it
  becomes true. Labels: `staleData`/`staleDataDesc`/`snapshotTitle`/`snapshotDesc`, all three languages.
- **`node tools/test-functions.mjs` is the repo's only runnable test — run it after touching anything
  in `functions/`.** It drives the real function code against a stubbed KV and stubbed `ASSETS`
  (27 cases: truncated, missing, not-JSON, `"solutions":[]`, too short, nothing in KV, both broken,
  corrupt-middle pass-through, health 404/200, events id guard, and 15 cases for `/s/<id>` +
  `/sitemap.xml` + the translation key sets). Its one deliberate assertion is the pass-through
  limit: corruption with a valid head *and* tail is served as-is.
- **`/s/<id>` is a published route with a status contract** (`functions/s/[id].js`): 200 for a
  tracker that exists in the payload, 404 with the site's own 404 document (`robots: noindex`) for
  an unknown **or malformed** id — a malformed id must never reach KV, or the route becomes a key
  prober — and 503 with `X-Peace-Paths-Data: none` when nothing is published. `_routes.json` must
  keep `/s/*` and `/sitemap.xml` in `include`.
- **A Function response does not inherit `app/_headers`.** `/s/<id>` sets its own CSP, `nosniff`,
  `X-Frame-Options` and `Referrer-Policy`. If a new function serves HTML, copy those headers.
- **Every published string reaching that page is escaped, and its UI words come from
  `app/translations.json`** (read through `ASSETS.fetch`, with a small built-in fallback). The test
  asserts all three language blocks carry identical key sets (124 × 3), so a key added for English
  cannot ship untranslated. Do not add page-specific strings to the function.
- **Structured data is only allowed to promise what the same render emits.** JSON-LD `item`/`url`
  must be absolute, and any `#anchor` in it must be an id produced by `milestoneId()` in the same
  response (dates repeat, so it suffixes). Three real defects — root-relative URLs, anchors that
  existed nowhere, duplicate element ids — were found only by asserting the page's own bytes.
- **`/sitemap.xml` is derived, never hand-written** (`functions/sitemap.xml.js` reads the payload:
  home + every tracker × 3 languages, with `lastmod` and `hreflang`). It answers 503 rather than
  publish a plausible sitemap of pages that would 404. Same rule for the card links: every tracker
  card name links to `/s/<id>` — a route with no inbound link is not indexable.
- **`app/robots.txt` is the live robots.txt** (measured 2026-11-30: the repo file is served and the
  Cloudflare dashboard's generated robots did *not* override it). Re-check with
  `curl -s https://peace-paths.pages.dev/robots.txt` if the dashboard's Robots setting is touched.
- **Cache-busting:** `app/index.html` must load `app.js?v=X` and `styles.css?v=X` at the current
  `APP_VERSION`. They drifted to `?v=0.7.3` while the app was `v0.8.1`, so returning visitors kept
  old JS/CSS.
- **Server deploys:** a file that exists *untracked* on the server and becomes tracked in the repo
  makes `git pull --ff-only` print `Aborting` and leave the tree behind (seen with
  a documentation file since removed from the tree, whose bytes matched the committed copy). When a deploy appears to no-op, check
  `git status` and `git rev-parse --short HEAD` on the server.

### Content invariants (measured with `tools/eval-content.py`, do not regress silently)

Baseline fixture: `tests/fixtures/published-events-2026-11-28.json` (199 events). Re-measure with
`python tools/eval-content.py` (live) or `--fixture <file>` after any prompt, model or taxonomy
change. Scope judging moves ±2 points between runs at temperature 0.

- **Tier, not just topic.** Every event carries `tier: "initiative" | "context"` — the initiative
  itself, or the war/politics around it. The user's product decision: *war escalation is content for
  a peace tracker, but it must be labelled context and must never count as initiative progress.*
  Keyword verdicts, `_fallback_classify` and `--fetch-only` output are always `context`. Do not let
  anything default to `initiative`.
- **The classifier must not see a tracker's own recent headlines.** `_make_classifier_prompt(cat_map)`
  is called without `solution_contexts` in `main()`. Injecting them made a mislabelled bucket recruit
  more of the same (measured: the Costa Rica/Albanese saga reproduced 8/8). Phase and narrative
  prompts may still use context.
- **The editorial policy is in `prompts.json`, which is local config; the mechanism is in
  `_DEFAULT_PROMPTS`, which is in git.** The built-in prompts state the output contract, the tier
  definition and the signal rubric, and no opinion about which news matters — a machine without
  `prompts.json` runs, but classifies by the contract alone, and `load_prompts()` prints that fact
  instead of staying quiet. Keep the shared invariants (the rubric wording, the tier/level
  independence sentence) identical in both copies; `tools/check-signal-levels.py` and
  `tools/check-narrative-contract.py` check the local file, the example and the built-in defaults.
- **Archive resolution:** `_dedupe_events` (threshold 0.55, 8-day window, entity gate) runs on **every**
  mode right after clustering *and* when fast runs merge into memory — it used to run only on the merge
  path, so the daily re-introduced duplicates on every overwrite. Three properties the measurement
  forced: similarity takes the better of two token measures (headline alone vs headline+blurb — a
  re-phrased match scored 0.58 on headlines and 0.40 with the blurbs in); merges work on **groups**, so
  a survivor carries the tokens of everything it absorbed and a chain of phrasings folds into one row;
  and it **iterates to a fixed point** (measured pass sequence 3 then 0), because IDF weights are
  computed over the rows in front of them. Judge any change with `python tools/check-archive-dedupe.py`
  — it fails when a known pair stops behaving. Sweep measured on the fixture: 0.65 leaves duplicates
  (3 checks fail), 0.50 folds one extra correct pair but the fixture is only 81 rows and a false merge
  silently deletes an event (at 0.45 it merged two distinct two-state diplomacy items), so 0.55 stays.
- **Snippets are prose, never markup.** `_extract_text` unescapes (twice — some feeds double-escape),
  strips tags and drops URL debris. Google News escapes its anchor markup inside CDATA and BeautifulSoup
  unescapes it, so `get_text()` handed back a `<a href="https://news.google.com/rss/articles/CBMi…">`
  blob: 34 of 130 archived rows had that as their snippet, it was the classifier's `[SNIPPET]` for all
  eight Google News feeds, and it invented fake entities for the resolution entity gate. New rows are
  clean at ingest; `_fix_event_snippet` repairs memory rows at publish. Do not let a snippet field
  contain tags or links — the link lives in `link`.
- **Title hygiene is applied at ingest** (`_clean_title`) — before dedup, classification and
  clustering. Outlet suffixes are only stripped when the tail is a publisher we know
  (`source-profiles.json` + `rss-feeds.json` + `_EXTRA_OUTLETS`). Never strip a trailing fragment you
  cannot name; it may be part of the headline.
- **Metrics must mean what they look like they mean.** `confidence` is `_evidence_confidence()`
  (volume + outlet diversity + attestation share + initiative share), not an event-count test —
  `len(events) > 5` returned "high" for all seven trackers. `compute_direction()` reads
  initiative-tier events when there are ≥3, with a wider dead zone when it must use context.
  `keyMetric` is developments; `initiativeCount`/`contextCount` are written into `app/data.json` and
  the publish view, and the card header uses them (a bare row count read as progress was the bug).
- **`article["source"]` names the publisher, never the aggregator.** Google News items carry
  `<source url=…>Name</source>`; `fetch_rss` must take the publisher from the item and keep the feed
  name in `article["feed"]`. Filing those items under the feed name destroyed cross-source
  attestation, mislabelled bias for the classifier, and made the site report 4 "publishers" where
  there were 48.
- **A feed's name is not its publisher either.** 23 of the 72 feeds are a section or topic of one
  outlet ("Haaretz - Domestic", "BBC - Yemen", "Washington Times - Iran"); those rows carry a 4th
  element naming the publisher. Iterate feeds through `_feed_entry()`, never
  `for name, url, tag in feeds`. `_publisher_label` / `_fix_event_publishers` repair rows written
  before that, at publish time — no migration, no hand-editing of state. A second label for the same
  publisher becomes a `reprint`, never an attestation: measured live, "Haaretz - Domestic" had been
  counted as a second source for "Haaretz".
- **Feed fetch failures must be recorded before returning.** `fetch_rss` used to
  `print(…); return []` and only then append to `_FEED_ERRORS` — unreachable, so `health.json`'s
  `feeds.failing` could only ever be `[]`. Any new early return there must record first.
- **`sourceMix` is a published contract, not a debug field.** Computed per solution from the **full
  archive after `_fix_event_publishers`** (`publishers`, `reported`, `attested`, `topShare`,
  `top[5]`, `leans[6]`); `buildSourceMix` in `app.js` renders it under the card header. Lean labels
  live in `app/translations.json → leanLabels` (en/he/ar) — a new `lean` value in
  `source-profiles.json` needs a label there or the UI shows the raw slug; publishers with no profile
  show `unclassified` rather than disappearing. Show the attestation number **even when it is zero**
  (hiding zeros turns evidence into decoration), keep numbers in `<bdi>` for RTL, and never invent a
  row for a payload that has no `sourceMix`.
- **Attestation is one entry per publisher**, compared with `_norm_name`. Same-publisher duplicates
  go to `event["reprints"]` — never counted as confirmation, never dropped. Profile lookups go
  through `_profile_for()` (normalised), not `source in source_profiles`.
- **The seen store is written by daily *and* fast**, never by `--fetch-only` (keyword verdicts stay
  retryable). A fast run skipping an article the daily already judged is correct: the daily already
  clustered it into the archive.
- **Long-term memory (`narrative.milestones`, `narrative.weeklyHistory`) is deduped, trilingual
  and published — in the archive file, not in `data.json`.** `_dedupe_milestones` runs on update
  *and* at publish (40% of the live timeline slots were verbatim repeats). `_localize_memory`
  adds `he`/`ar` under a time budget (900 s daily / 240 s fast) so a fast run cannot exceed its
  15-min systemd timeout. Do not hand-edit memory on the server and do not add these fields back
  to `_DROP_NARRATIVE`/`data.json`: `_publish_view` ships them inside `events/<id>.json`, and
  `app.js` accepts both the object and the older bare-array form.
- **A milestone must reference an eligible event.** `milestoneUpdates` items carry
  `"index"`, the 1-based number in `EVENTS_TEXT`; `_add_milestones` discards anything whose
  index is missing/zero/negative/non-numeric/out-of-range or points at a `[context]` event.
  Deduping the timeline needs the same two gates as archive resolution: a title rule for verbatim
  repeats, plus the paraphrase rule **with an entity gate and a 36 h window** — without entities,
  "Israel and Kazakhstan signed a double taxation agreement" and "Saudi Arabia and Syria signed a
  defense cooperation agreement" score 0.63 on words alone; without the window, two separate
  escalations four days apart merge.
  Wording-only rules were measured to fail (2.7.1: 0 milestones proposed, 54 legacy day
  reports untouched). Keep the prompt structure line in `prompts.json` and `_DEFAULT_PROMPTS`
  in step with the gate, and never index `featured[...]` with a raw user-supplied integer —
  `featured[-1]` is a silent false accept.
- **Milestone quality is measured**, not assumed: `python tools/eval-memory.py`
  (baseline: 28% turning points / 70% day reports, fixture
  `tests/fixtures/memory-2026-11-29.json`; use `--only-new <fixture>` to judge only the
  additions from a given run).
- **Translation chunks are bounded by characters (≤10 lines / ≤3000 chars), not just count.**
  Long text in big batches makes the model drop entries and takes minutes.
- **Phase transitions are structured** (`shifts[].type == "phase"` with `from`/`to`/indices). Never
  put a pipeline log sentence into narrative text: it gets machine-translated into the Hebrew/Arabic
  editorial content and can contradict the direction chip.
- **Importance is three levels — `major | notable | minor` — never a 1-10 grade.** The grade was
  measured as mush (25% of 158 published events sat exactly on the default 5, 9 and 10 were never
  used, and the one consumer that looked for "something big", `signal_score >= 9`, had never fired
  once in any run). `event.signal_level` is the published contract; `signal_score` survives only as
  a derived ranking weight from `SIGNAL_VALUE` (`_signal_of` writes the level first and the number
  second — never the other way round) and is dropped from attestation entries by
  `_DROP_ATTESTATION`. Do not reintroduce a numeric grade in a prompt or in the UI.
- **The rubric lives in two places and must say the same thing in both** (local `prompts.json`
  `classifier.system` + `batch_user.user`, and `_DEFAULT_PROMPTS` in `ai-analyze-prod.py`). The
  servers read their local `prompts.json`; a machine without one reads the built-in defaults —
  drift means the two classify different news. `python tools/check-signal-levels.py` asserts the
  helpers, the rubric marker and the shared tie-breaker sentences in all three prompt copies, and
  that `signal_level` is neither dropped from published rows nor carried on attestations.
  `--live` sends the anchor headlines through the router.
- **A `[context]` verdict can never be `major`.** The prompt says it and `_signal_of` enforces it,
  because prompts.json is editable by anyone and the reader's card is not. Measured while writing
  the tie-breaker sentence: the model alone promoted "Two Italians killed in Iranian drone attack
  on Kuwait" to major; with the authority-bounded wording plus the code cap it comes back minor.
- **Rows written before the levels existed are repaired at publish**, in `_publish_view`'s repair
  loop (`_signal_of(ev, ev.get("tier"))`, next to `_fix_event_publishers`/`_fix_event_snippet`).
  `_level_from_score` folds an old grade (≥8 initiative → major, ≥5 → notable, else minor) and
  refuses major for context rows. No migration, no hand-editing of `app/data.json`.
- **The frontend shows no chip rather than inventing a grade** (`signalChip` returns `''` when
  `signal_level` is absent), labels come from `translations.json → signalLevels` and follow the
  reader's language, and the rubric sentence is the chip's `title`. The activity feed marks
  **only `major` rows** — 40 rows carrying three chips each is a table, not a news list — while the
  card and the archive show all three, where rows are compared against one another. Card order reads
  `signalCounts` (major×1000 + notable×100 + minor×10 + initiativeCount) — the old sum of
  `keyEvents` scores rewarded volume and is kept only as the fallback for a cached payload.
- **Any state-coloured sentence at 15px or more uses the `--*-text` variables, not the chip fills.**
  The chip fills are only legible inside their own tint; the summary sentence measured 4.39:1
  (light, advancing) and 4.29:1 (dark, reversing). The `-text` pair is the AA-tuned one.

### LLM call contracts (measured with `tools/check-narrative-contract.py`, 34 checks)

- **One call, one kind of question.** Asked to write 400 words of prose AND pick key events AND
  propose milestones in one answer, the model obeyed the requested shape **0 times in 21 attempts**
  (as shipped, with an explicit output contract, and with `response_format: json_object`): every
  answer copied whole event objects back, so `keyEventIndices`/`milestoneUpdates` were absent and
  the pipeline silently used its own defaults while the milestone timeline stopped growing. The
  narrative is therefore **two calls** — `narrative_select` (json_mode, ~900 tokens) and
  `narrative_prose`. After the split: 7/7 obeyed first time, and the pair is faster (9.3 s vs 17 s).
- **JSON grammar buys syntax, not structure.** It fixed nothing in the combined call, and it is
  deliberately **not** used for translation: measured equal completeness and time, but the model
  wrote Hebrew abbreviations with `"` (ארצ"הב, כטב"ם) instead of the geresh the prompt requires.
  Choose per stage on measured output quality, not for consistency.
- **Validate, repair once with the exact complaints, then degrade loudly.** `_validate_select`
  rejects non-numeric/out-of-range indices and milestones on a `[context]` event; `_validate_prose`
  requires length, at least one `YYYY-MM-DD` date, complete trilingual shift descs, and strips
  `[initiative]`/`[context]`/`signal=N` markers copied from the prompt; `_validate_phases` keeps only
  numbers naming a real tracker and a stage that tracker has. Never let a bad answer pass silently.
- **Publish what each stage managed** — `aiHealth.narratives`, `aiHealth.phases`,
  `aiHealth.translation` land in `health.json` with warnings. A degraded narrative is otherwise
  invisible: the page still shows a paragraph, it is just the wrong one.
- **`narrative.longTerm` and `narrative.weeklyHighlight` are `{en,he,ar}` maps, never bare strings.**
  The prose call answers in English because the site translates it; shipping the raw string made the
  Hebrew page render English prose for all seven trackers (measured: 0 Hebrew narrative fields in
  that publish, 79-152 Hebrew/Arabic words per tracker after the fix). `_narrative_pair` builds the
  container, the translation stage normalises a string, `_validate_and_fix_data` repairs a
  carried-over one.
- **Milestone dedupe gates on the number of shared actors.** `MILESTONE_SHARED_ENTITIES = 3` with
  `MILESTONE_SIM_THRESHOLD = 0.20` and the 36 h window: it folds two proposals of the Gaza
  stabilisation-force decision (0.269, 4 shared actors) and keeps "Saudi Arabia and Syria signed a
  defense cooperation agreement" apart from "The Turkish Parliament approved the joint defense pact
  with Saudi Arabia and Pakistan" (0.204, only saudi/arabia shared). Entities normalise the
  possessive, or "Israel's" and "Israel" share nothing. Cases live in
  `tools/check-archive-dedupe.py` → *milestone memory pairs*. Changing either number means running
  that section.
- **One development, one pick.** `_distinct_key_events` plus the selection prompt's rule that
  several rows may be the same decision phrased by different outlets: the Gaza tracker's five picks
  were five outlets' versions of one cabinet decision; the card now shows two, plus two developments
  it had not shown. `keyEventDupes` counts the folds. Lexical similarity alone cannot do this — the
  six live phrasings score 0.22-0.51 against each other.
- **Prompt placeholders are asserted, not assumed.** Four of the previous built-in prompts
  (`article_user`, `taxonomy`, `research`, `generate_category`) carried single braces inside a
  `.format()` string and would have raised `KeyError` had `prompts.json` ever been missing — the
  one literal that was known-bad (`phases`) was only the visible one. Any new prompt literal that
  is `.format()`ed must double its braces, and `tools/check-narrative-contract.py` now *renders*
  every prompt with the placeholders its call site passes, for the built-in defaults, the local
  `prompts.json` and `prompts.example.json`.
- **Keep `prompts.json`, `prompts.example.json` and `_DEFAULT_PROMPTS` aligned on contract** (same
  rule as the classifier): the narrative split lives in all three, and none of them carries a
  `narrative` key — a stale entry there would look like a live prompt that the code ignores.

### Pipeline runtime state (`.state/`, gitignored, server-owned)

Never hand-edit or commit these; they are the pipeline's memory between runs, and the server's
 copies are the live ones.

| File | What it is | If it is lost |
|---|---|---|
| `.state/translation-cache.json` | hashed `(lang, text)` → translation, 8 000-entry cap | every event title gets re-translated; translation was ~80% of a fast run's wall clock |
| `.state/seen.json` | articles with a definitive outcome in the last 30 days (link minus tracking params + title + source) | the whole 6 h window is re-classified — slower, and LLM verdicts can flip between runs |

Articles whose classification was an AI refusal or a keyword fallback are deliberately **not**
marked seen, so they get retried next run. `FAST_AGE_HOURS = 6` overlaps consecutive fast runs
so a delayed or skipped run cannot lose news; do not shrink it back to 2 h now that the seen
store makes the overlap free.

### Lock mechanism

The pipeline uses a lock file (`.locks/ai-update.lock`) to prevent concurrent runs:
- **Fast waits for daily** — if daily is running, fast skips this run (waits up to 4 hours)
- **Daily always takes priority** — overwrites any existing lock
- **Stale lock detection** — if no heartbeat for 5 min, lock is considered stale and taken over
- **Heartbeat logging** — lock file is updated at each pipeline stage (fetching, classifying, clustering, narratives, translating, uploading)
- **Check status:** `python3 ai-analyze-prod.py --status`

### Old Windows tasks (DECOMMISSIONED)

The old Windows Task Scheduler tasks (`PeacePaths-FastUpdate`, `PeacePaths-DailyUpdate`) on this laptop are **no longer used**.
They were disabled because this laptop is off most of the time.
`auto-fast-update.bat`, `auto-daily-update.bat` and `setup-tasks.ps1` were removed from the tree on 2026-12-02 — a clone should not open with scripts that schedule work on a machine that no longer runs it. `git log --diff-filter=D --name-only` finds their bytes.

---

## Env Setup

Copy `.env.example` → `.env` and fill in (nothing personal or machine-specific is in git):

| Variable | Description |
|----------|-------------|
| `LLAMA_CPP_URL` | any OpenAI-compatible server root, e.g. `http://your-host:8080` — the code appends `/v1/chat/completions` and `/v1/models` |
| `LLAMA_API_KEY` | optional bearer token |
| `AI_MODEL` | model to ask for; empty means ask the server what it serves |
| `CLOUDFLARE_API_TOKEN` | Token with KV + Pages permissions |
| `CLOUDFLARE_ACCOUNT_ID` | Numeric account ID |
| `CLOUDFLARE_KV_NAMESPACE_ID` | the KV namespace this deployment writes (`wrangler kv namespace list`) |

Then copy each `*.example.*` file to its real name (`prompts.example.json` → `prompts.json`,
`categories.example.json` → `categories.json`, …) and edit it. `CONFIG.md` lists what each one
decides.

---

## Debug Checklist

0b. **A run stopped with "the AI endpoint stayed busy"?** That is the queue refusing to let two sites ask one model at once. Read `health.json → endpoint` (who held it, at which stage, how long this run waited), stagger the timers, or raise `endpoint_wait_minutes` — but keep it under the service unit's timeout, or the wait is replaced by a kill. Nothing was lost: the items are in the corpus and unjudged, so the next run asks again.
1. **No data on page?** Check `https://peace-paths.pages.dev/health.json` (last run, duration, feed
   errors) and the `X-Peace-Paths-Data` header on `/data.json` (`kv` | `snapshot` | `none`). Upload
   `data.json` to KV if the payload itself is missing — the pipeline snapshots the old one automatically.
2. **AI failing?** Verify `LLAMA_CPP_URL` in `.env` → reachable llama.cpp server.
3. **Wrong translations?** The translation ask is local config: `prompts.json → translation.system`,
   `.rules` (how a sentence must read, including the calques this site forbids), `.he_glossary`,
   `.ar_glossary`; an optional `.user` replaces the whole ask. The engine's fallback keeps generic
   style rules and **no** term list — measured over 25 published lines, the fallback returned 4
   forbidden calques where the configured ask returned 0, so a site that cares about wording must
   say so. Cache: `.state/translation-cache.json` is a decision log, and entries carrying a term in
   `vocabulary.json calque_repairs` are dropped at load and retranslated (prose-only style bans in
   `.rules` do not evict, on purpose — a ban with no better word would churn forever). The health
   report's `translation` object (top level — the report is flat, not nested under `aiHealth`) says
   how many batches fell back to one-line translation. `python tools/ab-translate.py` A/Bs any
   reassembly of this prompt against real published text before it ships.
5. **Wrong name, address or language buttons?** The site's identity is `site.json` (gitignored; copy
   `site.example.json`). It reaches the pages only through the published payload: after editing it,
   the next pipeline run republishes `data.json → meta`, and only then do `/s/<id>`, `/sitemap.xml` and
   the browser wordmark change. A `base_url` that is not absolute, a `slug` that is not lowercase
   `[a-z0-9-]`, and a `default_language` outside `languages` are reported and ignored rather than
   published wrong. The reader's chosen language is stored under `<slug>-lang` (the old
   `peace-paths-lang` key is still read once).
6. **Translations missing, or happening when they should not?** Both are driven by `site.json → languages`.
   A language the site lists has a field in every reader-facing text and a `translation.<lang>_glossary`
   term list; a site listing one language runs no translation stage at all (the health report's
   `translation.batches` stays 0, and that is correct). The run prints what it decided:
   `🏷 Site: <slug> · languages he, en, ar · translates into he, ar`, or `one language, nothing to
   translate`. A published language with no term list is reported by name.
7. **Wrong categories?** Edit `categories.json` directly or use `/admin/`.
8. **Missing feeds?** Copy `rss-feeds.example.json` → `rss-feeds.json`.
9. **Frontend broken?** Commit + push to GitHub → auto-deploys.
10. **`/s/<tracker>` 404s?** That id must exist in the published payload (`/data.json` →
   `solutions[].id`). Check `/data.json` is served (`X-Peace-Paths-Data: kv`), that `_routes.json`
   still includes `/s/*`, then run `node tools/test-functions.mjs` and
   `node tools/render-pages.mjs` to see the page locally.
11. **A tracker showing a stage it does not have, or a row appearing under two trackers?**
    `health.json → frames` says how the site is cut (`{"process": n, "facet": m,
    "crossListedEvents": k, "crossListing": p}`). A facet must publish `phases: []` and
    `phaseIndex: null`; if it shows a ladder, its `frame` is not being restated from
    `categories.json` — both carry-over paths (`_merge_with_existing`, `_carry_quiet_solutions`)
    call `_apply_frame` for exactly this reason. A row listed under two trackers would be a
    membership bug, not a display one: `also_in` names other facets and never moves the row.
    `python tools/check-frames.py` covers both.
12. **A knob that seems ignored, or settings that differ between machines?** Ask the engine:
    `pt settings --site <slug>` (or `python ai-analyze-prod.py --settings`, or the `/admin/` General
    tab, which renders that same report). It prints every knob with its default, its accepted range and the value in force, a `⚙`
    line for each one `site.json → tuning` moved, and a `⚠` line for every value it refused to use.
    If the report is right but a **run** disagrees, the two copies of `site.json` disagree: the laptop's
    and the update server's, which git will not reconcile because a deployment gitignores its own
    identity. The General tab shows both shas and sends the file. `python tools/check-admin.py` covers
    the panel, the write path and the unit-file surgery.

---

## Productization — the plan, and where it actually stands

- **`PLAN.md`** is the roadmap to a beta of the generalized product: one engine (`papertrail`, public)
  serving several sites, each in its own repository, one shared AI endpoint, one shared fetch corpus.
- Five decisions were locked on 2026-12-01 and are **not to be re-litigated in passing**: the product
  name; public engine repo + separate site repos; deploys stay git-integrated; each site stays in its own
  repository (the earlier "Peace Paths moves to `sites/peace`" idea is dead — one git connection counts
  toward **5 Pages projects**, so the engine cannot be a monorepo of deployments); engine updates on the
  server eventually become pinned tags applied by `pt update`.
- **What is true today.** `ErezIsrael/papertrail` exists, is public and has its own history back to the
  first export; this repository is a *site* whose engine is a copy pinned at a tag, with `check-pin.py`
  proving it. M1 (split) is done, and so is the part of it that moved fixtures and the diary here.
- **What is still open, and is the operator's call:** moving the update server off
  `ExecStartPre=git pull --ff-only` onto a pinned `pt update`; whether `pt update` should be a command at
  all, given `papertrail-vendor.py --revendor` already does the work; and when this site stops sending the
  legacy `X-Peace-Paths-Data` header beside `X-Papertrail-Data`.
- **`AUDIT-2026-11.md`** is the log, not the plan: it records what was measured, what broke, and why a
  rule exists. It belongs to this deployment. The engine's equivalent is `docs/invariants.md` in the engine
  repository — that file is authored there and arrives here as pinned prose, which is why the export tool
  refuses to copy it *out* of a pinned site.
