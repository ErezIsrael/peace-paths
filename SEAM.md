# The seam — how the engine and a site keep agreeing

Read this **on load**, in either project, before touching anything. A session that starts in the engine and a
session that starts in a site are working on the same mechanism at different distances from a live reader, and
most of the failures recorded in the diaries are not bugs in code: they are one side acting on a picture of the
other side that had already stopped being true.

This file is the engine's, authored at the engine's head, and it **arrives in a site as a pinned copy**. So a
site reads the version of the protocol that its own pin shipped, and a bump is what changes it. Each site keeps
its half in **`SEAM-SITE.md`**, which is the site's own file: a bump never writes it, never overwrites it, and
`tools/check-pin.py` fails a site that does not carry one.

| file | who writes it | what it is for |
|---|---|---|
| `SEAM.md` | the engine, at its head | the protocol, the surfaces a change may not move silently, the per-tag change log, how a request crosses |
| `SEAM-SITE.md` | that site's operator and its agent | what this site relies on, what it has asked the engine for, and the pin it last went over the seam at |
| `ENGINE.lock`, `DEPLOY_REF` | `tools/papertrail-vendor.py` | which engine this site runs, and which ref its update machine stands on |

## On load — a site session

```bash
cd "<site checkout>"
python -X utf8 tools/check-pin.py          # the whole seam in one command: pin vs code vs deploy ref
python -X utf8 ai-analyze-prod.py --status # what ran here last, and whether anything holds the lock
```

Then read `SEAM.md` (the copy your pin shipped) and `SEAM-SITE.md`, and do these five things:

1. **Compare your pin with the change log below.** If your pin is older than a row that says *a site must*…,
   that row is work this site has not done. Bump, or say out loud why not.
2. **Re-read this site's "Relies on" list in `SEAM-SITE.md`** before changing frontend, Functions or payload
   handling. Those are the things this site's readers actually see.
3. **Look at the open asks.** If you are about to build something the engine already has — or something the
   engine has been asked for and refused — you are about to duplicate it.
4. **Never edit an engine file here.** Engine work happens in the engine checkout; a site receives it as a pin
   bump. The file you are editing is either the site's (`app/`, `README.md`, `AGENTS.md`, `.gitignore`,
   `SEAM-SITE.md`, site config) or it belongs to the engine, and one of those is read-only.
5. **Record what you checked.** Add a dated line to `SEAM-SITE.md` — what you read, what you changed, which pin
   you were standing on. `check-pin.py` fails while `Read at:` names a pin other than `ENGINE.lock`, so a stale
   seam note is not something an agent can quietly leave behind.

## On load — an engine session

1. `python -X utf8 tools/run-checks.py` — the battery, offline, on mocks. A fresh clone must pass it too;
   if it does not, that is the first thing to fix, because a clone is what a stranger sees.
2. **Ask which pins the sites stand on.** A site's `SEAM-SITE.md` is in that site's repository, public or on
   this machine, and its "Read at" line answers "is this site keeping up?" without asking the operator:
   ```bash
   curl -s "https://raw.githubusercontent.com/<owner>/<site-repo>/main/SEAM-SITE.md" | head -20
   ```
   The URL is supplied by whoever is working, and the engine never stores it: a generic tool does not know who
   anyone's sites are.
3. **Read the asks** carried over from sites (below, and in each site's file). An engine change that a site
   asked for should name the site and the pin it was raised at, or it will be re-litigated in six weeks.
4. **Before you touch a surface in the list below**, decide which tag it lands in and write the change-log row
   in the same commit — not afterwards. The row is what tells a site whether a bump is a routine update or
   something its frontend or its config has to react to.

## Surfaces that must not move silently

Changing any of these is a change to a protocol, not a refactor. `CONTRACT.md` is the full definition; this is
the trip-wire list, and each entry names the failure it prevents:

| surface | what a change means |
|---|---|
| payload keys — `meta`, `solutions[]`, `eventsFiles`, `recentEventsTotal`, `signalCounts`, `sourceMix`, `sharedWith`, `also_in`, `phases` | a deployed frontend reads these by name; a site's copy is its own file and will not follow you |
| `meta` fields — `slug`, `name`, `baseUrl`, `languages`, `defaultLanguage`, `legacyDataHeader` | the Pages Functions cannot read `site.json`: this is the only way a site's choices reach them |
| response header names — `X-Papertrail-Data` (declared), `X-Peace-Paths-Data` (site switch), `X-Papertrail-Preview` | monitors and frontends read them; they deploy at different moments |
| KV key names — `data.json`, `data.json.prev`, `events/<id>`, `health.json` | the Functions and the pipeline must agree; renaming strands a live site on the old key |
| routes — `/s/<id>`, `/sitemap.xml`, `/_headers`, `_routes.json` | a route a Function owns must be in `_routes.json`, or the static tree answers it |
| `site.json` fields and their kinds | the settings page renders by kind and holds no field list of its own; a new kind with no control writes a value the engine refuses |
| `tuning` knobs, their defaults and ranges | `check-tuning` asserts the documentation, the constants and the example agree |
| CLI flags and their meaning (`pt …`, `--translations`, `--settings`) | panels and checkers call these; a renamed flag is a broken control, not a nicer name |
| what `pt build` puts in a deploy tree | runtime state (`data.json`, `health.json`) must not travel; a static copy is a second, quieter source of truth |

## Change log — what a bump can bring

Newest first. A row saying **a site must** is work for the site, and a bump is what makes it visible.

| tag | what changed | a site must |
|---|---|---|
| **v0.9.49** (2026-12-17) | **a subscription feed, a tier filter, a wizard that stops rejecting what it cannot see, and a paraphrase fold that measures before it wakes up.** W5 (feed): `/feed.xml` is a **new public route** — the site-wide recent feed, and `/feed.xml?tracker=<id>` for one tracker, built from the published payload with the same data-signal headers, last-good fallback and cache posture as `/data.json`. W5 (filter): `/s/<id>?tier=initiative|context` narrows the rows; the count the heading states stays the tracker's total, and the day headers are computed on the visible set so filtering never orphans one. W9: the wizard's source gate no longer rejects a source publishing in a script the subject's words are not in — it keeps it as "unmeasured" and says so out loud. W7: `llm_paraphrase_fold` (new knob, **off by default**) turns on an LLM-confirmed pass that folds the word-divergent retellings the token rule misses (one G20 speech carried as 18 rows); candidate groups are events inside 72 h sharing 2+ rare entities, the model judges each group once, reactions stay put, and it wakes up only after `tools/measure-paraphrase-fold.py` measures the false-merge rate against the live archive. | re-vendor at the tag. `/feed.xml` is a new route a Function owns — register it in the site's own `_routes.json` (app/ is site-owned, so the pin does not edit it for you) or the static tree answers it. `llm_paraphrase_fold` defaults to 0 and needs no action; the tier filter and the wizard change need none either. |
| **v0.9.48** (2026-12-17) | **two engine-tooling commands, and nothing that moves on the wire.** `pt sites` now carries each visible site's `legacy_data_header` state and counts the ones still publishing `X-Peace-Paths-Data` (ask A6 — the engine-side way to ask "is any site still on it?", for the sites a checkout can see; a site in its own repository is not counted here, and the summary says so out loud). `pt calibrate` benchmarks the endpoint in this checkout's `.env` with a fixed fixture battery — the engine's standard asks — and prints seconds, tokens/sec and whether the JSON held (ask A7 / W6 — a fixture benchmark that says the GPU is answering and its grammar holds; whether a threshold is right still wants live traffic). | nothing — no payload key, response header, KV name or frontend surface moved. Re-vendor at the tag for the two commands. |
| **v0.9.47** (2026-12-17) | **a translation decision is validated before it is kept, and the working-language field carries the working language.** W1: the per-line fallback cached every answer without checking it and cache hits were served without re-checking — 80 contaminated entries entered the live cache (audit 56). One carry-over-aware policy now holds the batch answer, the fallback and the cache read: a token the original carries is legitimate in whatever script; a script fused into a word, or a foreign/other-language token the original does not carry, is contamination. A failure is never a decision — it comes back empty, uncached and counted (`health.json → translation.fallbackEmpty/fallbackRejected/cacheRejected`), so the next run asks again. W3: a headline whose script is not English's is normalised in one batched ask before classification (`health.json → headlines`; a kept line is warned about), because event text is built from the raw headline and the template's English script guard performed no check. W2: a `paraphrase_sim` knob (default 0.45, measured in the gap between same-story retellings 0.47–0.64 and unrelated pairs p99 0.29) — clustering folds a retelling of one development the token rule misses; the archive path is queued (PLAN W7), because a paraphrase fold there bypasses the chain guard. W4: `check-tuning`'s drift verdict reads the engine's source constants, not a deployment's tuning block, so a site that legitimately tunes passes its own battery. The example classifier inherited the subject test the live site measured; `check-assets` holds the cache-bust references to one number. | re-vendor at the tag. `paraphrase_sim` defaults to 0.45 and needs no action; `health.json` gains additive keys (`headlines`, the three translation counters) a panel may read; nothing in the payload, the response headers, the KV key names or the routes moved. The engine template's English script guard is a backstop only — a site's own `app/` is its own to port. |
| **v0.9.46** (2026-12-08, commit `7c66833`) | **a `304` is an exchange, not a body: the corpus keeps the two stamps apart and names the feeds whose content went quiet.** Ask **A8**, read from your own measurement — 5 feeds of 72 answering `403/406` while `health.json` says `failing: []`. Reproduced against the mechanism here: the corpus keeps a refused feed's validators across the refusal, so every later conditional GET is answered `304` and the blocked body is never asked for again — a green panel over a body that stopped arriving weeks ago. What landed is the column that says so: `feeds.last_body` (corpus schema 2, added empty to an existing file), `feed_body_stale_days` (default 14, range 1–365), a run line naming each overdue feed with its age, `health.json → corpus.bodyStale`, and `--corpus-status` printing both stamps. Measured by `tools/check-corpus.py`: an answer with a body writes both stamps; a `304` moves the exchange and leaves the body; a body pushed back 26 days is named at 26 days, `from: "body"`, and the knob at 40 stops naming it; a corpus written by the old schema gains the column empty and is measured by the last item that feed stored (`from: "item"`), so a migration cannot call a feed that was healthy all along overdue; a feed with no row in that corpus is `unknown`, never counted fresh. **Ask A4 is answered by that row, and the answer is no** — no per-feed identity: a third element on an `rss-feeds.json` row keys a credential-shaped setting to a URL, the one part of a feed that moves (the same reasoning as A64), and `CONFIG.md` now carries the decision beside the knob. Nothing here changes what is sent on the wire, so those five feeds still refuse; what changed is that the site says which ones, and when it last heard them. **A5 was answered at v0.9.44 and re-measured here with node taken off `PATH`:** the row reads `SKIP test-functions — this machine has no 'node' — the check did not run`, and the summary counts that apart from checks a tree does not ship, so a Functions test that never ran cannot be read as one that passed. **Correction to this row, made the same day:** two sentences accused your file of things it does not contain, and they are struck. Measured against your checkout: no file in it contains `pt run --local` (your `AGENTS.md` documents `ai-analyze-prod.py --fast --skip-upload`, which is right), and there is no `run_mode == "preview"` branch in the pipeline at all — `grep '"preview"' ai-analyze-prod.py` at this tag returns nothing. What survives of those sentences, measured: `pt run` takes `--site --fast --daily --skip-upload --fetch-only --dry-run` and has no `--local`; the local path that publishes nothing is `--skip-upload`; `pt serve` is the local preview of a built tree. The engine wrote those sentences without measuring them — the failure this file exists to make expensive — and the remedy is a follow-up commit, not a rewrite of a branch the update machine fast-forwards from. | read `corpus.bodyStale` on the panel and decide, per feed, to retire it or carry it knowingly: five silent sources out of 72 is a sourcing question for you, not an engine bug — but mark those rows quiet in your own file, so the next reader of that table is not told they are merely slow. Re-vendor at the tag; nothing else in this release touches your payload. |
| `v0.9.45` | no wire change: the seam note's `Read at` pin is parsed out of prose — bold around the label, backticks around the pin, or a table row | nothing, unless your note is written that way and `check-pin` was calling it unanswered |
| `v0.9.44` | no wire change: `read_seam_pin` tolerates markdown around the pin in `SEAM-SITE.md`, so `Read at: **`v0.9.41`**` is read as the pin and not as `**v0.9.41**` | nothing, unless your note was written with emphasis and the pin check was calling it a mismatch |
| `v0.9.43` | no wire change: two offline checks had fixtures pinned to a calendar date the code does not share, so they failed as time passed (`check-archive-dedupe`, `check-wizard`) | nothing; if a check of yours asks *how old*, build its dates from the clock the code reads |
| `v0.9.42` | **this file exists, and a bump cannot be silent any more.** `SEAM.md` ships with the pin; `papertrail-vendor.py` writes `SEAM-SITE.md` for the site and never rewrites it; `check-pin.py` fails while that file's `Read at:` line names anything other than the pinned tag, or while its questions are still unanswered | fill in your own half: the payload keys and surfaces you rely on, your open asks, your bump diary. Then move the `Read at:` line to the new pin — only a reader can do that |
| `v0.9.41` | the pipeline's version string moved to `3.15.1` so a run report says which code ran | nothing; check `/health.json` names the version you expect |
| `v0.9.40` | `X-Peace-Paths-Data` becomes a switch the payload carries (`legacy_data_header`, default off); `pt translations --unlabelled` selects decisions whose rules were never recorded; `pt settings` reports `dataSignal` | read the declared header name in `app/app.js` — `check-pt` now refuses a frontend that reads only the older one. Decide the switch deliberately: a payload predating the tag keeps both names |
| `v0.9.35`–`v0.9.39` | `DEPLOY_REF` + deploy tags; fetch identity built from the site (`fetch_user_agent`); translation cache entries carry the ask that made them | push a `deploy/<engine-tag>` tag with every bump, and make the update machine check out that ref instead of a branch tip |
| `v0.9.30`–`v0.9.32` | `pt new` probe records belong to the site; take-back of engine-only files (by prefix, then by name too) | nothing, but expect engine-only paths (`examples/`, `docs/history/`, `PLAN.md`) to disappear from a site checkout on bump |
| `v0.9.24`–`v0.9.29` | nested sites (`sites/<slug>` inside an engine checkout) resolve their engine by walking up; `check-pin` grew nested-site rows | a site inside the engine tree is still its own repository; the outer one ignores `sites/` |
| `v0.9.17` and earlier | the two-repository split: engine here, deployment there | never hand-edit a pinned engine file; if a site needs a change, file it as an ask |

## How a request crosses, in each direction

**Site → engine.** Write it in this site's `SEAM-SITE.md` under *Asks*: what hurts, what was tried, the command
and its output. Then carry it to the engine session — a paste, or the raw URL of the site's `SEAM-SITE.md`. The
engine answers with a tag number, in the change log, and the site adopts it by bumping.

**Engine → site.** There is no channel: an engine cannot reach into a site. The change log above, in the tag a
site bumps to, *is* the message. Which is why rows saying *a site must* are written at the same commit as the
change, and why `check-pin` refuses a site whose `Read at:` line names a pin other than the one it runs.

**Never carried across the seam, in either direction:** site config (`site.json`, `categories.json`,
`rss-feeds.json`, `prompts.json`, vocabulary), editorial policy, model names, KV namespace ids, tokens, LAN
addresses, a reader's language list, one deployment's schedule. The engine ships mechanism and mocks; a site
holds its own life. The one file that crosses in both directions is this one, and only in the direction the pin
carries it.
