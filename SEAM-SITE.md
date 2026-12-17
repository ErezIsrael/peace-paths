# SEAM-SITE.md — this site's half of the seam

**Read at:** `v0.9.49`
**Deploy ref:** `deploy/v0.9.49` (`DEPLOY_REF`; the update machine checks out the newest `deploy/*` tag)
**Engine:** `projects/papertrail`, `ENGINE.lock` → `v0.9.49`

`SEAM.md` (the engine's protocol, arriving with the pin) and this file are read together, on load, in this
project. `check-pin.py` fails while **Read at** names a pin other than `ENGINE.lock`, so this line is not
decoration: bump the pin, go over the change log, then move this line.

Nothing here travels to the engine. A site's config, sources, language list, model names, KV ids, addresses and
editorial policy stay in this repository (or in the gitignored local config it reads) — see the last section of
`SEAM.md`.

## What this site relies on from the engine

Measured against the live deployment, 2026-12-06, not assumed from reading the code.

| surface | what this site actually uses |
|---|---|
| payload keys | `meta` (`slug`, `name`, `tagline`, `baseUrl`, `languages`, `defaultLanguage`, `legacyDataHeader`), `solutions[]` with `counts` / `signalCounts` / `sourceMix` / `sharedWith` / `phases` / `eventsFiles`, `recentEventsTotal`, `lastUpdated` |
| response headers | `app/app.js` reads `X-Papertrail-Data` first and `X-Peace-Paths-Data` as fallback (`servedFromHeader`). `legacy_data_header` is **off** here: readers get the declared name only |
| KV keys | `data.json`, `data.json.prev`, `events/<id>.json`, `health.json` — one namespace per site, `peace_data` binding on the Pages project |
| routes | `/`, `/data.json`, `/health.json`, `/events/<id>.json`, `/s/<id>` (+ `?lang=`), `/sitemap.xml`, `/robots.txt`, `/404.html` — all five Functions are deployed by this repository's `functions/` |
| CLI the panel and the diary use | `pt settings --json`, `pt translations [--term|--stale-config|--unlabelled]`, `pt doctor`, `pt build`, `pt serve`, `ai-analyze-prod.py --status / --fast / --daily / --corpus-status` |
| update machine | systemd `ExecStartPre` = fetch, newest `deploy/*` tag, `git checkout`, `tools/check-pin.py`; no leading `-`, so a failed sync stops the run |
| checks that are this site's own | `tools/check-admin.py`, `tools/check-export.py` — the engine battery lists them as absent rather than pretending to run them |

**Site-owned files** (a bump leaves them alone; do not edit engine files here): `app/`, `README.md`,
`AGENTS.md`, `.gitignore`, `SEAM-SITE.md`, `admin/`, `test/`, `ops/`, `AUDIT-2026-11.md`, and the gitignored
local config (`site.json`, `categories.json`, `rss-feeds.json`, `prompts.json`, `vocabulary.json`,
`source-profiles.json`, `stakeholders.json`, `taxonomy.json`, `.env`, `.state/`, `app/data.json`).

## How to read the published payload without misreading it

Measured live on 2026-12-08, written down because an agent that does not know this reads a healthy site as a broken one:

- `solutions[].events` holds **2 rows per tracker** (`EVENTS_INLINE_PER_SOLUTION = 2`, a compat floor for a cached
  old `app.js`). Seven trackers ⇒ 14 inline rows. That is not lost data.
- the history a reader sees lives in `events/<id>.json`: today 461 / 297 / 186 / 176 / 109 / 67 / 10 rows,
  **1306 rows total**, each file declaring `total` and `shown` (shown capped at 200) and carrying `milestones`.
- `recentEvents` carries 40 of those 1306 (`RECENT_EVENTS_INLINE`), and `recentEventsTotal` says 1306.
- `health.json` counts the archive, not the inline rows: `counts.events = 1306`. Its duration key is
  `durationSec`, and there is no top-level `events`/`duration` — probing those reads `None` and suggests a failure
  that never happened. A probe of the payload for `counts` also reads `None`: counts live in health, not the payload.
- `curl` on `/events/<id>.json` with no user-agent gets **403 from Cloudflare bot mitigation** while `/data.json`
  answers 200. Live checks of the archive routes must send a browser UA (`check-pt` does), or they measure the
  mitigation and not the site.

## Facts the engine should not have to guess about this site

Kept here because an engine session asking "what does a site look like?" benefits from one real answer, and
because these numbers changed decisions in the engine:

- **72 feeds.** Five refuse this machine under every user-agent tried — Guardian, Amnesty, Euronews-ME, Iran
  International, Center for Human Rights (Iran) — with 403/406, including a desktop browser string. A bare
  `Mozilla/5.0` is worse (one more refusal). Those five read as healthy in `/health.json` because the fetch
  corpus holds their validators and conditional GET answers `304`. Since engine `v0.9.46` the exchange stamp and
  the body stamp are kept apart (`feeds.last_body`), so `health.json → corpus.bodyStale` and the run line name
  each of the five with the age of its last body; the retire-or-carry decision per feed is made here, with that
  number in hand (ask A4 came back **no** — no per-feed identity; the decision is recorded in the engine's
  `CONFIG.md`).
- **Three published languages**: `he` (default, RTL), `en`, `ar`. Translation is where the model time goes.
- **Translation cache on the update machine:** ~4530 decisions, **4448 written before entries carried the ask
  that produced them** (`cacheUnlabelled`). They are served and counted, not silently trusted.
- **Cadence**: fast every 2 h between 07:00 and 21:00 plus 01:00 and 05:00, daily at 02:00. `fast_window_hours`
  (6) has to stay comfortably above the 4 h largest gap, and `endpoint_wait_minutes` below the unit timeout.
- **A second machine exists.** This laptop is off most of the time; runs happen on the update server. A check
  that measures "this checkout" without saying which machine means nothing here.

## Handover note for an engine session (short: what changed here, and whether it matters to you)

Written 2026-12-08 by the `peace-paths` project. If you are building or maintaining the engine — or another site
with similar pages — this is the whole list of what moved from this side, and whether you need to care.

| engine tag | what moved | relevant to another site building similar pages? |
|---|---|---|
| `v0.9.42` | `SEAM.md` starts shipping **inside the pin**; `papertrail-vendor.py` writes a starter `SEAM-SITE.md` and never rewrites one; `check-pin` fails on a missing, stale (`Read at:` ≠ `ENGINE.lock`) or unanswered seam note, or one disagreeing with `DEPLOY_REF`; the engine fails a release with no change-log row | **yes** — any site pinned at ≥ this tag gets those checks. A site that never fills its half in will fail its own pin check. The engine must never answer that file for a site |
| `v0.9.43` | offline checks only: `check-archive-dedupe` and `check-wizard` had fixtures pinned to a calendar date the pipeline does not share, and failed as time passed | **only if you wrote a check that asks *how old*** — a fixture must take its dates from the clock the code reads. No wire, no payload, no frontend effect |
| `v0.9.44`–`v0.9.45` | `read_seam_pin` reads the `Read at:` pin out of prose (bold around the label, backticks around the pin, a markdown table row) instead of one typographic shape | **yes, cosmetically** — a hand-edited seam note in any shape now parses. No wire |
| `v0.9.46` (asks **A8** and **A4**) | five feeds here return 403/404 for every fetch identity measured, while the shared fetch corpus answers with `304`, so `health.json` said `failing: []` about a body last read weeks ago | **answered** — A8: the corpus keeps the exchange stamp and the body stamp apart; `corpus.bodyStale` and a run line name each feed whose body went quiet and how old it is. A4: **no** per-feed identity — a credential-shaped setting keyed to a URL is the one part of a feed that moves; the decision is recorded in the engine's `CONFIG.md`. The retire-or-carry call per quiet feed stays this site's, made with the new age numbers |

Nothing here changed across `v0.9.42`–`v0.9.46`: payload keys, published response headers (`legacy_data_header`
stays off for this site), KV key names, routes, the frontend contract. `v0.9.46` moved the corpus schema (an
internal file, `last_body` added empty to an existing one) and the pipeline version string (`3.15.2`); neither
is on the wire. A site that does not bump is unaffected.

Scope note, so the next session does not repeat this one's mistake: the `peace-paths` project authored the seam
*content* and reported the bugs; it should **not** have cut engine tags or re-pinned another site. Engine releases
and other sites belong to the `papertrail` project.

## Asks — site → engine

Written when something hurts, with the command and its output. Answered asks keep their tag.

| # | state | the ask | where it stands |
|---|---|---|---|
| A1 | **answered, `v0.9.40`** | 4448 translation decisions had no recorded rules and no door: `--stale-config` cannot name a decision that has no rules. | `pt translations --unlabelled` selects them; `--drop` still has to be said. Nothing was dropped here yet — that stays an operator decision |
| A2 | **answered, `v0.9.35`** | a feed answered as `PeaceMeter/1.0`, a name from a predecessor project, printed by every deployment. | fetch identity built from `site.json` slug + engine version + `base_url`; `pt settings` prints the string that goes out |
| A3 | **answered, `v0.9.35`–`36`** | the update machine followed `main`, so a bump committed and never pushed simply never arrived — and both machines' batteries stayed green. | `DEPLOY_REF` + `deploy/*` tags + `check-pin` rows + the unit checks out the tag |
| A4 | **answered, `v0.9.46` — the engine said no** | five feeds refuse this machine for every identity. Should the engine support a **per-feed** identity (`rss-feeds.json` entry-level `user_agent`/headers), or should a site be told to retire them and keep one global identity? A site cannot answer this alone: it is a mechanism question, not a config value. | no per-feed identity: a third element on an `rss-feeds.json` row keys a credential-shaped setting to a URL, the one part of a feed that moves; the decision is recorded in the engine's `CONFIG.md` beside the knob. What changed is visibility (A8): the retire-or-carry call is now made per feed, with the age of its last body in hand |
| A5 | **answered, `v0.9.44`** | `test-functions` hard-skips on the update server (no `node`). Either the engine offers a way to exercise the Functions without a Node runtime, or the battery should say louder that a site running updates cannot test its own edge code. | the skip names the binary and the summary counts it apart from a pass (`SKIP test-functions — this machine has no 'node' — the check did not run`); re-measured at v0.9.46 with node off `PATH`, so a Functions test that never ran cannot be read as one that passed |
| A6 | **open** | the legacy header name. It is off for this site; `X-Peace-Paths-Data` still exists as a switch and in the frontend fallback. When **every** site an operator runs is off, the engine should be able to drop the fallback and the switch in one move. | needs an engine-side way to ask "is any site still on it?" — the answer lives in each site's `SEAM-SITE.md`, which the engine cannot enumerate |
| A7 | **open** | thresholds are still chosen from one deployment's measurements (`pt calibrate` is deferred). Recorded here so a future reader of this diary does not mistake today's tuning for tuning that was measured across sites. | tracked in the engine's `PLAN.md`, not in this repository |
| A8 | **answered, `v0.9.46`** | a **blocked** feed is invisible. Measured from the update server on 2026-12-07 against all 72 configured feeds: five (The Guardian, Amnesty, Euronews Middle East, Iran International, Center for Human Rights/Iran) fail for every identity — the old `PeaceMeter` UA, the engine's site-derived UA, a browser UA; plain `Mozilla/5.0` loses one more. The shared fetch corpus then answers each of those with `304 Not Modified`, so `health.json` prints `failing: []` while the body behind the row was last read weeks ago. Ask: a corpus row should carry **the age of its last body**, and health should name a feed whose body has not been re-read in N days. | `feeds.last_body` (corpus schema 2, added empty to an existing file), `health.json → corpus.bodyStale`, a run line naming each overdue feed with its age, and `--corpus-status` printing both stamps; `feed_body_stale_days` (default 14, range 1–365) is the knob. `last_fetch` still moves on a 304, because that is what a 304 is |
| A9 | **answered — engine's call, 2026-12-17: the fix must clear both bars** | W7's fold knob, measured on the live archive as the handoff asked (2026-12-17): `tools/measure-paraphrase-fold.py` over a full-archive export (2,408 rows, 7 trackers). 16 candidate groups: 8 reaction groups held by the guard (incl. the 451- and 230-row floods), 4 kept by the model (all correct on reading), **4 proposed folds — 2 of them false merges**: two actors' statements on one occasion folded (UN reaffirmation vs. PA expectations), and two demolition incidents on different days folded (Arutz Sheva items 438783 vs 438538, checked against the export). And the cases that motivated W7 — a G20 speech carried as 18 rows, one Bessent statement carried by 7 outlets — **were not candidates at all**: the two-shared-rare-entities rule with the >25% bucket-common exclusion leaves them one shared rare entity, because in a tracker about Iran the ubiquitous actor (Trump, Bessent, Iran) is exactly what the cutoff removes. The knob stays at 0. Ask: an event-anchored candidate signal (a discrete-event marker shared by a tight group) rather than a flat bucket-common cutoff — measured against the archive before any bar moves, the way the knob itself is gated. Full reading and method: this site's diary, audit 58. | **Answered, engine's call rendered 2026-12-17**, verified against the pinned code (v0.9.49), not from memory: the measurement and the diagnosis are confirmed — `_event_entities` is a single-token extractor, so "West Bank" splits into west+bank and "US Treasury Secretary" fragments; the ≥2-rare-token rule against the >25% bucket-common cutoff leaves genuine retellings one incidental token. **The correction the site accepts:** the knob was off on *precision*, not recall — at 2-of-4 fold precision, wider candidates with the same fold logic mean *more* false merges, and the gate would fail harder; a false merge hides a row from the timeline, so that is a worse outcome than the status quo. Any reshape is two-sided and both halves carry a bar: **candidate** (recall) — multi-word named entities kept intact, an event-anchored marker inside a tight window, not a flat token count; **fold** (precision) — a date-proximity guard (rejects the Dec-13-vs-Dec-16 demolitions) plus a different-primary-actors check or second confirmation for the same-occasion Geneva case. Protocol when the measurement harness runs (since built — engine main `05a7abe`, **not released**, so not in this site's pin; `tools/measure-candidate-signal.py` + offline `tools/check-candidate-signal.py`, green in context, fixture-verified end-to-end; release and a run against the real archive are the owner's calls; until a re-vendor it runs from the engine checkout): **two numbers per run** — recall (are the G20/Bessent clusters candidates now?) and false-merge rate (did precision hold or worsen?) — and a human reads every proposed fold before any bar moves. `llm_paraphrase_fold` stays at 0; no re-vendor, no action on this site, no bar moves. Audit 58 remains the evidence; the export stays reproducible from the update server. **The iteration that followed closed the same day**: harness v2 (engine `ded6dc3` — star grouping around rare anchors, two-sided guard) re-measured over the same export: chaining fixed (largest Iran group 775 → 10 rows), but the named targets landed 0 of 3 (G20's single-token marker never extracts; the rarest-first home rule dissolves the Bessent star into df-1 junk anchors and splits Steinmeier 2-of-3), the guard rejected 0 of 494 (consistency is tautological on a star), and the false-merge rate did not hold (114 proposed folds; the >24h subset dominated by different-events pairs). The engine owned mechanisms 1–3 as candidate-side bugs — fixable if the signal is ever rebuilt — and declared mechanism 4 a precision wall the entity-overlap approach cannot clear: no entity signal separates "one development reported over two days" from "the same topic on two days" (Steinmeier 34h and the 14.7-day topic pair are the same shape to any overlap measure). Direction closed as exhausted from both sides; audit 61 carries the full record, the engine's reply, and the IMEC relative-bar note |

## Engine questions answered — the W5/W7/W9 handoff (2026-12-17)

The engine session's handoff asked this site three questions before building W5, W7 (paraphrase dedup — the item
this site queued in the engine's `PLAN.md` as W2) and W9 (the wizard's cross-language relevance gate, new).
Measured against the live archive (2,396 rows, 22 days) and the shared fetch corpus (11,808 articles, 30 days),
using the pinned engine's own functions; the full method and numbers are in this site's diary, audit 57. Short
answers:

- **W7 — reprint or angle? Both, and the mix is the finding.** The foldable core is same-angle multi-outlet
  coverage of one discrete event: the G20 speech family is 18 rows over 3 days, and one Bessent statement on
  Dec 8 was carried by 7 outlets in different wording (some naming him "Bessent", some "US Treasury Secretary"
  — entity overlap alone cannot even resolve the actor). But the candidate signal that finds them — a shared
  rare entity within 72h — is dominated by *topic* links, not event links: of 19,201 unique word-divergent
  candidate pairs over 21 days, the story groups that survive a 2+ rare-entity filter are still mostly topics
  ("West Bank" — which the entity extractor splits into `west` + `bank` — chains 15 unrelated rows; "Saudi
  Arabia", "Islamic Republic", "CENTCOM" do the same). Pair-level auto-fold, or pair-level model confirmation
  over that pool, spends most calls rejecting topic links. The right unit is the **entity-scoped group**
  (~36/day, ~9/day after the 2+ entity filter), judged once, chain guard arbitrating. And same-venue is not
  automatically same-event: an Indonesian president's G20 remarks are a different story from the US President's.
- **W7 — volume.** Candidate pairs/day: median ~760, max ~2,700 (all trackers); word-divergent ~758/day.
  Per-pair model calls at that rate are mostly waste (precision above). Group-level calls at ~36/day — or ~9/day
  on the strong subset — are affordable. The tightest pair-level subset (same day + 2+ shared rare entities) is
  719 pairs over 21 days and is still topic-contaminated. True same-event clusters run a few per week here,
  spiking on summit/statement days.
- **W9 — how often does the gate bite?** Here it is structural, not rare: 6 of 76 feeds (7.9%) publish in
  non-Latin scripts but carry 10.3% of articles — Maariv alone runs 865/30d, Walla 269, and the four
  Arabic/Persian feeds added 2026-12-17 contributed 79 stored articles in their first day(s), so the share is
  rising. On a regional, multilingual subject the word-overlap gate rejects ~10% of the evidence base at
  scaffolding time and keeps rejecting non-English tracker proposals as the site grows. The lightweight fix
  (translate the sample headlines before scoring, or report "unmeasured" on script mismatch instead of 0%) is
  the right fit, and this engine already carries both halves of it.
- **W5 — is a feed wanted?** Not for this side's monitoring: `health.json`, `--status`, the corpus stamps and
  the run report already cover operations. For readers: demand is unmeasured, but the site's posture is a
  citable public record (its `robots.txt` says so) and the per-tracker archives already exist machine-readable;
  the recommendation is to build the route with the new-surface care (seam change-log row, `_routes.json`,
  Functions tests, cache posture matching `/data.json`), with the owner making the final subscriber call.
  Homepage search is site-side (`app/`) and uncontroversial; the per-tracker filter and the feed route are
  engine-side.

## Bump diary — newest first, with what was actually re-checked

- **`v0.9.49`** — engine copy bumped `v0.9.48 → v0.9.49`: a subscription feed, a tier filter, a
  wizard that stops rejecting what it cannot see, and a paraphrase fold that measures before it wakes
  up. Re-checked here: `ENGINE.lock` pins v0.9.49; `/feed.xml` is registered in this site's own
  `_routes.json` (the Function ships with the pin; the route registration is site-owned, so the pin
  does not edit it for you); the tier filter on `/s/<id>` keeps the heading's count; `llm_paraphrase_fold`
  is placed in the admin page's decide group and stays off (0) — it wakes up only after
  `tools/measure-paraphrase-fold.py` measures the false-merge rate against this site's live archive.
  The battery is green with them.
- **`v0.9.48`** — engine copy bumped `v0.9.47 → v0.9.48`: two engine-tooling commands, and nothing
  that moves on the wire. `pt sites` now reports each visible site's legacy-header state and counts the
  ones still publishing `X-Peace-Paths-Data` (ask A6); `pt calibrate` benchmarks the endpoint in this
  checkout's `.env` with a fixed fixture battery (ask A7 / W6). **Asked of this site: nothing** — no
  payload key, route, KV name or frontend surface moved; the pipeline's behaviour is unchanged (only its
  version string, `3.16.1`). Re-vendored for the two commands; the battery is green with them.
- **`v0.9.47`** — validated translation decisions, and a measured paraphrase bar. Re-checked here: `ENGINE.lock`
  pins v0.9.47 (`4ddd199`); the W1 carry-over-aware policy validates every translation decision before it is kept
  or served (`check-translation-cache` row 7 green); the W3 headline normalisation asks the model once for a
  foreign-script title and counts what it keeps (`check-languages` green); `paraphrase_sim` (0.45, measured in the
  gap between same-story retellings 0.47–0.64 and unrelated pairs p99 0.29) is placed in the admin page's decide
  group, and the battery is green with the new `check-assets` check. The `health.json` keys this release adds
  (`headlines`, `translation.fallbackEmpty/fallbackRejected/cacheRejected`) are additive; the panel may read them.
  Nothing in the payload, the headers, the KV keys or the routes moved. The engine template's English script guard
  is a backstop only — this site's own `app/` is its own to port.
- **`v0.9.46`** — a `304` is an exchange, not a body. Re-checked here: `ENGINE.lock` pins v0.9.46 (`8466ff9`);
  the corpus schema gained `last_body` empty without losing a row; `health.json → corpus.bodyStale` and the run
  line name the overdue feeds with their ages; `--corpus-status` prints both stamps; the battery is green with
  the new `check-corpus` rows. Asks A4/A5/A8 recorded answered above; A6/A7 stay open. Nothing in this release
  moved the payload, the headers, the KV keys or the frontend. The retire-or-carry decision for the five quiet
  feeds stays this site's sourcing call, made with the new age numbers.
- **`v0.9.45`** — engine copy bumped **`v0.9.41` → `v0.9.45`** in one bump, so this line covers four releases.
  - `v0.9.42` — **this seam exists**: `SEAM.md` ships with the pin, `SEAM-SITE.md` is site-owned and survives a
    bump, and `check-pin.py` fails while `Read at:` disagrees with `ENGINE.lock` or the questions above are
    unanswered. Re-checked against this file: payload keys, the header fallback, the KV key names, the
    `/s/<id>` + sitemap routes — all still match what `app/app.js` and `functions/` do.
  - `v0.9.43` — offline checks only: two fixtures pinned a calendar date the code does not share and failed as the
    week moved (`check-archive-dedupe`, `check-wizard`). Neither touched the wire; both pass here.
  - `v0.9.44`/`v0.9.45` — the `Read at:` line is read out of prose instead of one typographic shape. Measured
    against this file's own `**Read at:**` form, which the earlier parser returned as empty — the release that
    introduced the rule would have called this answered note unanswered.
  - Nothing in those four releases moved the payload, the headers this site publishes, the KV key names or the
    frontend contract, so the live check for the bump is the ordinary one: `/health.json` names the new engine
    string, `/data.json` answers under one header name, and the batteries below.
- **`v0.9.40`** — the header switch, and the door for unlabelled decisions. Re-checked live: `/data.json` answers
  under `X-Papertrail-Data` alone, the page still renders with no page errors, `meta.legacyDataHeader` false.
  This site's `app/app.js` was already reading the declared name, so the switch went off with no frontend change.
- **`v0.9.39`** — docs (`docs/invariants.md`) about what an update machine checks out. Re-checked: the unit's
  `ExecStartPre` and the invariant agree.
- **`v0.9.37`–`38`** — `DEPLOY_REF`, take-back of engine-only files by name. This site's `PLAN.md` (the engine's
  roadmap, copied in by an unaware tool and committed by an `add -A`) left this repository at that bump.
- **`v0.9.34`–`36`** — fetch identity, translation decision labels, deploy ref. Re-checked: identity in
  `pt settings`, counters in `/health.json`, tag pushed, update machine moved.

## What to do when the engine moves

```bash
cd "<this checkout>"
python -X utf8 tools/papertrail-vendor.py --dest . --revendor --tag v<new>   # previous pin runs the tool
python -X utf8 tools/papertrail-vendor.py --dest . --revendor --tag v<new>   # again: the new copy may record
                                                                            # something the old one could not
python -X utf8 tools/run-checks.py
# go over SEAM.md's change log rows newer than your old pin; anything saying "a site must" is work here
# edit this file: Read at: <new pin>, and a line in the bump diary
git add -A && git commit && git tag deploy/v<new> && git push origin main deploy/v<new>
```

A second `--revendor` at the same tag is not a mistake: a bump is performed by the copy of the tool that was
pinned **before** the bump, so anything the new copy records is missing from the bump that installs it.
