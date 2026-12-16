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

## The engine, and what is not this project's business

This site runs a **pinned copy** of the `papertrail` engine. Everything about the engine as a thing of its
own — its code, its roadmap, its other sites, its worked example site, its release tags, the decisions about
what the engine should become — lives in `C:/Users/Erez/.pi/agent/projects/papertrail`, which is a separate
pi project with its own `AGENTS.md`. **A session opened here changes this site's page and this site's data
pipeline, and nothing else.** The only legitimate way for engine behaviour to reach this site is a pin bump.

Read the seam before anything else in a session here: **`SEAM-SITE.md`** is this site's half — the payload keys,
headers, routes and KV names it depends on, what it has asked the engine for, and the bump diary — and
**`SEAM.md`** is the engine's protocol, which arrives with the pin, so what you read is the version this site's
code was built against. A bump moves that protocol underneath the site; `tools/check-pin.py` fails while
`SEAM-SITE.md`'s `Read at:` line names anything other than `ENGINE.lock`, and refuses one whose questions were
never answered.

The rules below bind *here* even though the engine is somewhere else:

| rule | why it is still this repository's business |
|---|---|
| The engine arrives as a pinned copy, never fetched: `python -X utf8 tools/papertrail-vendor.py --dest . --revendor --tag vX.Y.Z`, then `python -X utf8 tools/check-pin.py`, then commit `ENGINE.lock`. The engine is found by walking up to `../papertrail`. | it is how this site's pipeline version changes, and `check-pin.py` is the proof |
| Never edit an engine file here (`ai-analyze-prod.py`, `pt.py`, `functions/`, engine `tools/check-*.py`). `app/`, `README.md`, `.gitignore`, `AGENTS.md` and `admin/` are this site's own and the vendoring tool protects them. | a fix made here is invisible to the engine and is overwritten by the next bump |
| **The live site does not move.** Do not re-point the Pages project, change its output directory (`app`), rename its KV keys, or stand up a second site in this repository. | readers, bookmarks and the sitemap all hang off `peace-paths.pages.dev` |
| One git connection counts toward **5 Pages projects**, so new sites are separate repositories. | explains why this repository is one site and never a collection of them |
| `sites/<slug>/` in this checkout is for *running* a site locally, never for publishing one (`pt new`, `pt run --site`, and the checkers' throwaway sites). Its `public/`, `.state`, `.locks`, `staging/`, `.env`, `app/data.json` are runtime and ignored. | it is where this site's own checks plant fixtures; publishing a site is not this repository's job |
| Engine code must not name this deployment: no `peace-paths.pages.dev`, no Pages project name, no KV namespace id, no tracker ids. | it is how a pin bump can be reviewed at all: if the engine hard-codes a site, every other site inherits it |
| A check with no fixture data **skips loudly** and says what to bring; it never crashes and never passes an unmeasured rule. | this site's fixtures are real reporting (4679-line diary aside them) and a green row that measured nothing is worse than a skip |
| **The fetch corpus is shared, verdicts are not.** `corpus/articles.sqlite` belongs to the engine checkout: conditional GET, and a feed that answered with nothing is refilled from within `corpus_retention_days`. | it decides what a run can recover, and what it must re-judge |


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
**Project on server:** `/home/erez/peace-paths/` — the same repository, standing on a deployment tag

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

### Deploying pipeline changes to the server — a tag, not a branch

Both update services fetch and check out the **newest `deploy/*` tag** by version order, then run
`tools/check-pin.py` in the same `ExecStartPre` step. If the tree, the pin and the tag disagree, the service
fails before the pipeline starts. There is deliberately no leading `-` on that step: a failed sync stops the
run rather than updating on code nobody can name.

So a bump reaches production only when **both** are pushed:

```bash
git push origin main && git tag deploy/v0.9.39 && git push origin deploy/v0.9.39
```

`DEPLOY_REF` — a pinned engine file written by `tools/papertrail-vendor.py` — names the ref, and `check-pin`
fails on any machine where it names a tag that is missing, unpushed, or carries a different pin. Measured
before this was the rule: the unit ran `ExecStartPre=-git pull --ff-only origin main`, so a bump committed on a
laptop and never pushed simply never arrived — the server stayed a day behind while both machines' batteries
read green, because each machine was reading its own tree. The previous units are on the server as
`peace-paths-{fast,daily}.service.bak-20261206`.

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

### What this site's own files must keep

The pipeline's behaviour rules are **not written in this file any more**. They live in
`docs/invariants.md` — engine prose that arrives with the pin, byte-identical to the copy in the engine
repository — and they are enforced by the battery:

```bash
python -X utf8 tools/run-checks.py     # this site's own battery; the engine's rules fail here if they regress
```

A pin bump is allowed to change those rules; this repository does not argue with them locally. What *is*
this repository's, and is therefore written here, is the surface this site owns — `app/` and its assets,
`admin/`, the local config, and this deployment's diary:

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

- **Cache-busting:** `app/index.html` must load `app.js?v=X` and `styles.css?v=X` at the current
  `APP_VERSION`. They drifted to `?v=0.7.3` while the app was `v0.8.1`, so returning visitors kept
  old JS/CSS.

- **Any state-coloured sentence at 15px or more uses the `--*-text` variables, not the chip fills.**
  The chip fills are only legible inside their own tint; the summary sentence measured 4.39:1
  (light, advancing) and 4.29:1 (dark, reversing). The `-text` pair is the AA-tuned one.

If one of the rules above needs to change, change it here. If a rule in `docs/invariants.md` needs to
change, it is changed in the engine and arrives at the next bump — see "The engine, and what is not this
project's business".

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

Nothing schedules updates on this laptop. The Windows Task Scheduler tasks that used to
(`PeacePaths-FastUpdate`, `PeacePaths-DailyUpdate`) are gone, and so are `auto-fast-update.bat`,
`auto-daily-update.bat` and `setup-tasks.ps1` — a clone should not open with scripts that schedule work on a
machine that no longer runs it. `git log --diff-filter=D --name-only` finds their bytes.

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
3. **Wrong word in a published sentence?** The word may be right and the *memory* of it wrong:
   `.state/translation-cache.json` keeps every past rendering, and each entry now says which translation ask
   produced it. Ask before changing anything: `pt translations` (counts), `pt translations --term <word>`
   (what would change — ask in the language the reader saw the word in), `--drop` to forget exactly those,
   `--stale-config` for decisions made under an ask this site no longer has. `health.json → translation`
   publishes `cacheStaleConfig` / `cacheUnlabelled`. Nothing is evicted by itself: a reworded prompt must not
   silently re-word the site. The one eviction that does exist is the cap — `translation_cache_max`
   (default 8000) keeps the most recently inserted decisions and drops the oldest once it is exceeded.
   Make room by dropping decisions whose provenance is known (`--stale-config`, `--unlabelled`), not by
   raising the cap: this deployment deliberately sets no tuning block, and a tuning block trips
   `check-tuning`'s default-drift assertion (audit 56).
4. **Wrong translations?** The translation ask is local config: `prompts.json → translation.system`,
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

## The diary, and where plans live

- **`AUDIT-2026-11.md`** is this site's log: what was measured, what broke, and why a rule exists. It is a
  diary, not a plan, and it stays here. The engine's equivalent, `docs/invariants.md`, is authored in the
  engine repository and arrives here as pinned prose.
- **There is no roadmap in this repository.** The plan for the engine as a product (`PLAN.md`) lives in the
  engine project, along with the decisions about other sites, publishing them, and the engine's own release
  tags. If a change here seems to need a roadmap decision, that is a sign it belongs in the other project.
- Older history that no longer describes anything running (the M2 cutover runbook, superseded migration
  plans) has been moved to the engine repository's `docs/history/` so it stays findable without pretending
  to be current. `AGENTS.md` itself was trimmed on 2026-12-06; the file as it read before that is kept at
  `ops/history/AGENTS-2026-12-06-pre-trim.md`, and every earlier state is in `git log --follow AGENTS.md`.
