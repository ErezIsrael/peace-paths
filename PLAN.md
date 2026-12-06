# PLAN — the engine's roadmap

> Moved into the engine repository from the Peace Paths deployment repository on 2026-12-06: this is
> the roadmap of `papertrail` as a product, so it lives where the engine is authored. A site
> repository does not carry a roadmap. Milestone numbers below predate the two-repository split; where
> one of them has since been superseded, the audit diary in the deployment repository says so.

# Papertrail — engine + sites: the plan to beta

Locked 2026-12-01. This is the deployment's copy of the plan; the engine repo carries its own
version once the split happens (M1).

## Revised 2026-12-03: two repositories, and the live site does not move

The plan above assumed one repository holding the engine and every site, with one Pages project
re-pointed at a new output directory (M2). That cutover is **cancelled**, because two repositories
make it unnecessary and remove a cap the monorepo would have hit:

- **`ErezIsrael/papertrail`** — the engine. **Published 2026-12-03**: public, `main`, tagged
  `v0.1.0`, and an anonymous clone of it runs the whole offline battery green (10 passed,
  4 skipped) and serves a page from four copied `.example` files. Generic pipeline, `pt`, the Pages Functions, the checkers,
  the `.example` config files, `CONTRACT.md`, `docs/invariants.md`, the README. No corpus, no
  fixtures, no site frontend brand, no deployment of its own.
- **`ErezIsrael/peace-paths`** (this repository, unchanged) — one deployment: its config, its corpus
  fixtures, its frontend, its admin panel, its diary. Its Pages project keeps its production branch
  (`main`), its output directory (`app`) and its URL. Nothing about the live site changes.

Consequences:

- M2's risky half (moving this site to `sites/peace` and re-pointing the Pages project) disappears.
  What remains of M2 is already true: `pt` resolves root and `sites/<slug>` layouts side by side.
- Each site gets its own Pages project and its own quota: a git-connected repository counts toward
  **5 Pages projects**, so one repository for everything would have capped me at five sites;
  one repository per site does not.
- A second site can be created, built and served locally without touching this deployment at all —
  which is what M5 (`pt new`) will automate.
- The engine reaches a site as a **pinned copy**, never fetched at runtime. Tonight the copy is made
  by `tools/papertrail-export.py --dest <dir>`: it lists what leaves verbatim, what leaves
  transformed (the HTML shell becomes markers), and what stays behind *with a reason*. Until that
  repository exists upstream, engine code is edited here and re-exported; afterwards engine edits
  happen there and arrive here as a version bump that must pass `python tools/run-checks.py`.
- M3 (shared corpus) becomes the next real milestone, and it belongs to the **engine**: a shared
  `corpus/articles.sqlite` is the only place a missed fetch can still be recovered, which is the
  lesson of audit 34 (276 rows of history were unrecoverable because RSS returns about a week).

## The five decisions

1. **Name.** Product/engine: `papertrail`. Sites keep their own names everywhere a reader or
   operator looks — Peace Paths stays Peace Paths (title, OG, JSON-LD, Pages project `peace-paths`,
   its KV namespace, `peace-paths-{fast,daily}.service`, `~/peace-paths`).
   Measured availability: GitHub `ErezIsrael/papertrail` free; `papertrail.pages.dev` **taken by a
   third party**, so new sites are `papertrail-<slug>.pages.dev` or a custom domain; GitHub org
   `papertrail` and npm/PyPI `papertrail`, `papertrail-cli`, `pt` are taken by the hosted-syslog
   product; `papertrail-tracker` / `-kit` / `-core` / `-engine` are free on npm and PyPI.
   CLI command: `pt` (free on this machine, shadows nothing).
2. **One public repository, split by directory instead of by visibility** (revised 2026-12-02, when
   the owner chose to keep `ErezIsrael/peace-paths` public). `papertrail` is the name of the engine
   *inside* this repository: `engine/` (the mechanism, its generic tools, its mocks) and
   `sites/<slug>/` (that site's voice, fixtures, docs and — still gitignored — its config). Nothing
   about the live deployment moves: no visibility flip, no `git filter-repo`, no new remote, so the
   Pages connection, the KV namespace, the server clone and the history all stay where they are.
   What the two-repo shape was bought for, and where each part goes:
   - *a stranger clones an engine rather than a conflict corpus* — the checkers already run on a
     clean clone against the shipped mocks (audit 32), which was the part of that milestone worth
     doing. The fixtures and the audit prose stay in the repo. If a genuinely engine-only artifact is
     ever wanted, publish it as a template repository or an npm/PyPI package extracted from `engine/`
     at packaging time (M4) — not by rewriting history;
   - *the deployment's editorial config stays out of git* — unchanged: `site.json`, `categories.json`,
     `prompts.json`, `rss-feeds.json`, `vocabulary.json`, `stakeholders.json`, `taxonomy.json`,
     `source-profiles.json`, `wrangler.toml` and `.env` remain local and gitignored.
   Audited before accepting a public history (238 commits): no `.env` and no credential value in any
   of them. Earlier commits do contain snapshots of the local config above, plus `wrangler.toml` with
   the KV namespace id — an identifier, not a secret — and the dated corpus fixtures, whose articles
   are published on the site anyway. That is now accepted rather than rewritten. Two follow-ups came
   out of the audit: `test/dev-serve.py` had one operator's LAN address and machine name as a tracked
   default (now `PT_AI_SERVER`), and a local `PEACE_PATHS_BUILD_TOKEN` in `.env` that nothing in the
   repo references should be revoked in Cloudflare.
3. **Deploys stay git-integrated.** Consequences accepted: max **5 Pages projects per connected
   repository**, **500 builds/month** free, and *a git-integrated project can never become a
   Direct Upload project later* (docs). Mitigation to enforce at M2 with the Pages API, per project:
   `path_includes` limited to the deployable paths, and preview deployments off — today the live
   project has `path_includes: ["*"]` and `preview_deployment_setting: "all"`, so **every push to
   every branch builds**.
4. **Peace Paths moves to `sites/peace` at M2**, in one deliberate commit, after the engine stops
   assuming a subject and a language set (M0). The Pages project is not touched at M1.
5. **Engine updates on the server are pinned tags + `pt update`**, replacing
   `ExecStartPre=… git pull --ff-only`. A bad engine version must not take the live site down by
   itself. `pt update` = fetch, check out a tag, run the checkers against the site's own fixtures,
   print what changed, then atomically move the checkout. The previous tag stays one command away.

## The topology this implies

```
one public repo                              sites/peace/  <- this site owns:
  engine/ai-analyze-prod.py                        site.json, categories.json, vocabulary.json,
  engine/functions/                                rss-feeds.json, prompts.json, voice,
  engine/templates/site/                           fixtures/ (the corpus snapshots), docs
  tools/            generic checkers               Pages project `peace-paths` connects HERE,
  tests/mocks/      synthetic corpora only           output dir sites/peace/public
  docs/             product docs + engine invariants
  LICENSE

  the `deploy` branch, written by `pt publish`, holds the assembled tree per site:
  sites/peace/public/{app/, functions/, _headers, _routes.json, robots.txt}
```

One copy of the frontend and the Functions: they live in the engine, and `pt publish` assembles them
per site into that site's deployable tree — `app/` plus the site's own voice, plus `functions/`,
`_headers`, `_routes.json` and `robots.txt`, because Pages reads Functions from inside the output
directory. Config-only pushes must not build — that is what the watch-path fix is for. Expected build
load at 5 sites: a handful of generated pushes each per month, well under the 500 free builds.

Server layout from M2:

```
~/papertrail/            one clone of the one repo, detached at a tag, moved only by `pt update`
  engine/                the pipeline, the Functions, the tools
  sites/peace/           this site's config, voice, fixtures, docs  <- systemd units run here
  sites/ai/              site #2, same shape, same engine, same AI endpoint
```

## Milestones

| # | Milestone | Exit criterion (measurable) |
|---|---|---|
| **M0** | Engine stops assuming subject or languages. **0-2c done** — translation rules and system prompt moved into `prompts.json`, gated on the measured A/B recorded in audit 27. **0-3 done** — `site.json` → payload `meta` (slug, name, tagline, baseUrl, languages, defaultLanguage); brand strings and the hardcoded address deleted from `functions/s/[id].js`, `functions/sitemap.xml.js` and the browser's language list; the owner of each reader-facing sentence chosen (the measured sentence is the pipeline's, the voice line is `translations.json`'s `missionText`), recorded in audit 28.**0-4 done** — `site.json → languages` now drives the payload's text fields, the translator's ask, answer shape and term lists, the built-in narrative prompt's shift shape, and which scripts count as contamination; the engine writes in one `WORK_LANG` and names languages only in four exempt tables. **0-5 done** — `frame: process\|facet` in `categories.json` (absent = process), `also_in` on events and `sharedWith` on trackers; a facet publishes no ladder, is never asked what stage it reached and cannot report a stage change; the narrative ask carries one `{STAGE_LINE}`; cross-listing is decided by the keyword prior at measured thresholds and changes no published count. Recorded in audit 30. **M0 is closed** | the vocabulary checker's exemption count is **0** (met: it prints "exempt from nothing"); identity comes from `meta` — 43 function checks pin the page title, `og:site_name`, canonical, `hreflang`, JSON-LD and every sitemap `<loc>` to the payload (met); a site with `languages: ["en"]` publishes with **0** translation batches and no foreign-language fields in the payload (met: `tools/check-languages.py`, which also proves **0** LLM calls in the translation stages); no language-code literal in the engine outside four named tables (met: ratchet in `tools/check-vocabulary.py`, 16 literals left and all four tables named); a tracker can be a facet with no ladder, and one development can be read from two facets without any count double-counting (met: `tools/check-frames.py`, 62 checks; live `health.json → frames {"process":7,"facet":0,"crossListedEvents":38,"crossListing":42}` — 38 of 344 archive rows cross-listed, rendered as a chip in the archive and on `/s/<id>` in he and ar) |
| **M1** | **Revised 2026-12-02: no repo split.** The milestone was always "the engine must run without this deployment", so that is what it now is: the checkers read the deployment's config when it is there and the shipped `.example` mocks when it is not, and say which (`tools/ptconfig.py`); the mocks were repaired until they actually satisfy the contracts they demonstrate; the dead Windows scheduling scripts and two finished plan docs left the tree. What is left of M1: the *invariants* (`events[]` is archive, attestation is per publisher, context is never major, health is written last, config owns identity and thresholds, and what a check owes you) now live in `engine/docs/invariants.md`, with the measurements left in the audit log — **met 2026-12-02** | a clone of this repository runs the whole offline battery green against mocks alone (met 2026-12-02: `config: example mocks only — this checkout has no local config at all`, 9 passed / 0 failed); the deployment's own run stays green (met: 9/9 on the laptop, 8/9 on the server, which has no `node`, and the missing tool is reported as a skip rather than a pass); the real-corpus counts (82 hints / 20 pre-filtered, the milestone 28 %-turning-point baseline) still run here and are labelled deployment-only |
| **M2** | **Groundwork landed early (2026-12-02), ahead of the cutover:** `pt.py` is the front door (`sites`, `doctor`, `check`, `build`, `serve`, `run`, `publish --dry-run`); it resolves `sites/<slug>/site.json` and the legacy root layout side by side, and `tools/check-pt.py` plants a throwaway second site, builds both and asserts that one build never touches the other's tree, state or lock, that a deploy tree excludes runtime state, and that `doctor` reports an incomplete site as a problem without printing a secret. What is left is the cutover itself. `sites/<slug>` layout + `pt` entrypoint. Per site: `site.json` (the identity file the engine already reads — no second identity format), `categories.json`, `.state/<slug>/`, `.locks/<slug>.lock`, `data.json`; `pt sites list / build / serve / publish`; `pt publish` assembles each site's tree at `sites/<slug>/public` on the generated `deploy` branch; Pages per project: production branch `deploy`, empty build command, output dir `sites/<slug>/public`, `path_includes` = that site's deployable paths only, previews off; systemd units become `<slug>-{fast,daily}` and lose the `git pull` ExecStartPre | Peace Paths runs green from `sites/peace` on the laptop (`:8766`) **and** on the server; two sites with different configs build without touching each other's state, locks or deploy trees (**met early**: `tools/check-pt.py`, offline, runs on a clone too); the live site survives the cutover unchanged (same URL, same KV keys, same `X-Papertrail-Data` / `X-Peace-Paths-Data` behaviour) |
| **M3** | Shared corpus. **Done 2026-12-02, pipeline 3.11.0.** `corpus/articles.sqlite` — one file per engine checkout, shared by every site in it: the item as it arrived (`articles`) and each feed's validators (`feeds`: ETag, Last-Modified, last status, when we last asked, failures in a row). Asks are conditional; a `304` is not a feed failure and does not grow the corpus; a feed that answers with nothing is refilled from within `corpus_retention_days`; an unusable corpus is reported and survived, and says so in `health.json → warnings`. **Not done:** the translation cache is still keyed `(lang, text)`, not `(lang, text, glossary_hash)` — so when a site edits its own glossary or translation rules mid-life, the strings it already bought stay cached forever, except where `vocabulary.json → calque_repairs` names a replacement term and evicts them. (The cache is per site — it lives in that site's own `.state/` — so this is not a cross-site leak; it is a site talking to its own past through rules it has since changed.) | one fetch cycle serves 2+ sites (**met**: `tools/check-corpus.py` — two sites wanting one wire store its item **once**, 3 rows and not 6, while publishing separate payloads; the second ask is answered `304` and touches no table); a failed fetch is recovered on the next run (**met**: the page keeps the day a feed can no longer serve, 4 live items become 3 recovered ones, and the run prints where they came from); each site's payload shows its own verdicts from the shared fetch (**met**: no verdict column exists in the corpus, and the site's `.state/` holds its own seen-store and cache) |
| **M4** | Shared AI, no collisions. **Done 2026-12-02, pipeline 3.12.0.** A second lock, keyed by the endpoint host and kept in the engine checkout, is taken before the first model call and released after the last one; the per-site lock still stops a site racing itself. A site waits up to `endpoint_wait_minutes` (default 8) and then stops without publishing, writing `stopped`, `published: false`, `stillPublishedAt` and `endpoint` into health. A holder quiet for 15 min is taken over and named. Fetch and `--fetch-only` are outside the queue. `PT_ENDPOINT_LOCK=off` disables it and health warns about that. **Not done:** a scheduler that *spreads* sites across the day (the queue prevents collisions, it does not balance load), and a queue shared between two separate checkouts on one machine | two site runs never overlap on the AI endpoint (**met**: `tools/check-endpoint-lock.py` runs two real processes against one endpoint URL and shows the second waiting, then handing over; it also reads `main()`'s call order, and was proved to fail when the fetch-only guard, the release, or the waiting message is removed); `pt doctor` prints the endpoint, which sites in the checkout want it, and who holds it now (**met**, asserted in the same checker); the watchdog still recovers a failed run (unchanged — a stopped run exits non-zero, which is what the units already watch) |
| **M5** | `pt new` — the interview. Asks AI endpoint + subject, benchmarks the presets it can reach and prints the numbers, scaffolds `sites/<slug>/` from `engine/templates/site/`, then helps find sources: proposes candidate feeds, probes them, reports hits/hour and failures, writes `rss-feeds.json` only from the feeds that pass | a cold directory becomes a published page with no hand-written config; no feed enters the config without a measurement |
| **M6** | Admin generalized. Site switcher (one site per process in beta), subject/prompt/facet editing, sources panel with feed health, run/cancel, local preview. **Done early:** the engine's thresholds are already configuration — `site.json → tuning`, 23 knobs, `site.example.json` at defaults, behaviour-proving checker `tools/check-tuning.py` (audit 31) | editing one site's keywords and re-running changes only that site; the checkers run from inside the admin |
| **M7** | Site #2 (AI subject) as proof. 5 facets, 3 tracks, its own `change_types` and lean labels, `languages: ["en"]`, own KV namespace, own `sites/ai` directory in this repo, git-integrated Pages project `papertrail-ai` pointing at `sites/ai/public` | a live public URL with 20+ events, working `/s/<id>` pages and green `health.json`, running side by side with Peace Paths on one AI endpoint and one corpus |
| **M8** | Stranger-proofing. Error paths in `pt` and admin for every missing config, no personal defaults anywhere, `.env` written by `pt new`, README quickstart, repo hygiene in both repos | a clean machine with no memories gets a site up from the README alone in under 20 minutes |

Critical path: **M0 → M1 → M2 → M3 → M5 → M7**; M4 and M6 interleave; M8 last.

### Status after the engine went public (2026-12-03, engine tag `v0.2.0`)

The table above was written before the two-repository decision, so three rows need a line drawn
through them:

- **M2 is cancelled as a cutover and mostly done as a capability.** Peace Paths does not move to
  `sites/peace`: its Pages project keeps `main` → `app/`. What the row was actually for — one engine
  running more than one site, each with its own config, state, lock and payload — **is met**: a second
  site in `sites/<slug>/` was scaffolded, run (`--fetch-only`, a localhost fixture feed), built and
  served on this machine and in the engine clone, and `python pt.py sites` lists both with separate
  state and locks. `PT_SITE_DIR` is how the pipeline is pointed at a site; unset, nothing changes.
- **M5 is met except for the endpoint benchmark.** `pt wizard` is the interview the row asked for:
  subject, name, languages, endpoint; then source discovery (`--find-feeds` over the pages you name,
  aggregator query feeds built from the subject's words, optional `websearch` if the machine has it);
  then a probe of every candidate with the pipeline's own fetcher; then a `categories.json` whose
  trackers are proposed from the headlines those sources printed. A feed enters the config only if it
  answered, offered an item inside the 7-day window a run reads, and carried the subject in ≥15% of its
  sampled headlines — the row's "no measurement, no feed" criterion, and it earned its keep on the
  first real run: the three query feeds were 47% on-subject and empty inside the window, so they were
  refused. Not built: benchmarking AI endpoint presets and printing the numbers (`pt calibrate`, still
  deliberately deferred), and anything that publishes.
- **M4 is closed, one notch short of what the row first asked for.** The collision was precisely "two
  sites sharing one `LLAMA_CPP_URL` with overlapping timers", and the queue now makes them take turns
  at the model while their fetches still run in parallel. What the row asked for that is *not* built:
  a scheduler. The queue turns a collision into a wait, and a wait that runs out into a stopped run;
  it does not decide when sites should have run in the first place, so timers still need staggering.
  Measured cost of the choice: a second site in a checkout can now be scheduled at any hour without
  risking the first site's model pass, and the price is that one of them publishes nothing if they
  overlap by more than `endpoint_wait_minutes` — said out loud, in health, rather than silently.
- **M7 is unblocked but not attempted.** A second site can be created and run locally; publishing one
  needs its own repository, Pages project and KV namespace, and that has never been done. `pt new`
  prints the publish steps and the two rules they rest on (one namespace per site; a git-integrated
  project can never become Direct Upload).
- **M3 is now the most valuable remaining milestone**, for the reason audit 34 measured: RSS returns
  about a week, so every missed fetch is permanent for one site and recoverable for a shared corpus.
- **Two of the wizard's measures are word overlap, and both went blind in testing.** Subject
  relevance and the evidence gate on a proposed tracker cannot see a source that publishes in a
  language the subject was not typed in: on the real run a Hebrew publisher scored 0% relevance, and 1
  of 5 proposed trackers survived because the other four had English keywords and the fetched
  headlines were Hebrew. The engine translates *out of* the work language into the published
  languages, never from a source's language into it, so an English-only site reading Hebrew feeds
  publishes Hebrew headlines under English chrome. Both facts are now said out loud before a single
  file is written (`tools/check-wizard.py`, the `/stale/rss` and `/hebrew/rss` fixtures); making the
  measures themselves language-aware is open work, not a fixed bug.

### Status after the endpoint queue (2026-12-02, pipeline `3.12.0`)

M4's mechanism is in, and it changed one thing about M7 (site #2) that matters more than the
milestone order suggests: a second site can now be pointed at the same AI server as the first without
the two of them degrading each other's model pass, and the failure mode when they do overlap is a
run that stops and says so, not a run that limps and publishes half a day of verdicts. Offline
evidence: `tools/check-endpoint-lock.py` (new, 22 checks), which drives two real OS processes, reads
`main()`'s call order, proves the wait budget is configuration by moving it, and fails when the
guard, the release or the waiting message is taken back out.

What remains of M4 is only the part the row asked for that no lock can supply: *deciding when* sites
should run. That is a scheduler, and it is still worth doing before a third site, because two queues
of eight minutes are a way to publish nothing twice.

### Status after the fetch corpus (2026-12-02, pipeline `3.11.0`)

M3 is closed, and it closed the half of audit 34's lesson that history preservation could not:
a fetch that fails is now worth something the next day. Measured on `127.0.0.1` fixtures by
`tools/check-corpus.py` (new, 26 checks):

- conditional GET is the default, and a `304` costs 86 bytes and one table read;
- a feed that dies mid-week still feeds the page: 4 items live, then 0 live and **3 recovered**,
  with the item that fell outside the age window correctly refused;
- two sites in one checkout store one copy of one wire, and publish two payloads;
- `PT_CORPUS=off` disables it and a broken path disables it *loudly* — `health.json` warns.

That leaves the ordering of the remaining work changed in one place and unchanged everywhere else:

- **M4 is now the next real milestone.** The corpus removed the byte cost of several sites reading
  one publisher; it removed nothing of the **model** cost. Every site in a checkout still classifies
  through one `LLAMA_CPP_URL` with no queue between them, and the lock is per site.
- **M7 (site #2) gets cheaper in exactly one way:** a second site built in an existing checkout can
  be seeded from feeds that checkout already reads, so it does not start with an empty archive on
  day one. It cannot start with a history older than the oldest item any feed ever gave.
- **M5's probing is now corpus-free on purpose** (`--probe-feeds` never touches the corpus): a probe
  that answered from stored items would tell an operator a feed works when it stopped working last
  week.

## Renames that are protocol, not prose (~20 lines, change in lockstep)

| Thing | Today | Rule |
|---|---|---|
| response header | `X-Peace-Paths-Data: kv \| snapshot \| none` (4 emits in `functions/`, read at `app/app.js:45,1438`) | becomes `X-Papertrail-Data`; emit **both** names and read both for one release, then drop the old |
| env overrides | `PP_SERVE_DIR`, `PP_DATA_FILE`, `PP_SERVED_FROM`, `PP_URL` | `PT_*` accepted first, `PP_*` kept as a deprecated alias for one release |
| payload provenance | `source: "ai-analyzer-prod"` | `source: "papertrail"` plus `engineVersion`; the frontend must not depend on it |
| storage key | `localStorage "peace-paths-lang"` | `"<slug>-lang"`, which is what per-site config implies anyway |
| CSS block | `peace-path__*` (8 classes, 20 rules, 10 JS writes) | rename for what it is — a phase rail — in one commit, no protocol involved |

## Explicit non-goals for beta

`pt calibrate`; non-RSS sources (the Article record stays frozen so adapters remain cheap); languages
beyond a site's own list; theme/branding kits; per-tracker OG images; Search Console; hosts other
than local and Cloudflare; more than 5 sites.

## Known risks, stated plainly

- **The archive stores who *reported* an event, never who *did* it.** Measured on the published
  archive (audit 33): a lower folding tier recovers 31 of 427 rows, and about a third of what it
  recovers is wrong — a statement about an event folded into the event, one state's condemnation
  folded into another's. No word-based rule can separate those, because both rows name the same
  objects. The gate that would is an actor gate, and it has nothing to read: a published row carries
  `source`, not a subject. So the tier ships off, and if a site wants it the prerequisite is
  upstream — the classifier emits actors, `events/<id>.json` stores them, and only then does folding
  get smarter. Any milestone that touches resolution inherits this.
- **M1 no longer carries live-site risk.** With no visibility flip and no re-imported history, the
  risk moved whole into M2: the cutover to `sites/<slug>`, a generated `deploy` branch and per-project
  `path_includes` on a Pages project that is serving readers while it changes.
- **One repository means the Pages cap binds across all sites**: **5 Pages projects per connected
  repository** is now 5 sites, not 5 sites per site-repo. Within the under-5 design target that is
  fine; site 6 needs a second repository or a second remote, and decision 3 still says the answer is
  never a conversion to Direct Upload.
- **Decision 3 is permanent**: a git-integrated Pages project cannot later become Direct Upload. If
  the 5-projects-per-repo cap or the build budget ever binds, the way out is a new project, not a
  conversion.
- **M0's 0-2c changed reader-visible Hebrew and Arabic, and was measured before it shipped**
  (`tools/ab-translate.py`, 25 published lines, a byte-identical control variant). The gate decided
  what to keep: the configured ask returned 0 forbidden calques, the engine fallback returned 4, and
  the position of the ban list inside the prompt made no difference — so the site keeps its bans,
  and `prompts.example.json` says a placeholder list is not enough. Audit 27 has the table.
- **M0's 0-3 moved the reader's banner sentence between layers**, which is the kind of change that
  passes every checker while silently changing what a person reads. It was measured on the live site
  first (the payload's sentence and the browser's recount side by side), and verified on the live site
  after: the sentence, the wordmark, the tagline and the language buttons now come from `meta` in both
  Hebrew and Arabic, and the mobile layout is unchanged. Audit 28 has both the before/after strings and
  the verification run that was testing a stale server instead of the new code — a warning for every
  later milestone that does the same kind of move.

## Measurements that changed the plan

Not intentions — numbers that made a planned item wrong, recorded so nobody redoes it.

- **A scope gate that needs no extra AI call cannot be built** (2026-12-02, audit 33). Three rules
  tried on the live 460-row archive: 227 of 400 published rows contain no word from their own
  tracker's keyword list; a 14-word-overlap rule moves 218 of them, and spot-reading the moves shows
  most are legitimate sub-topics ("church burnings" under *annexation*, "Hezbollah rearmament" under
  *Lebanon*). The rows that really are drift — one-day-old border skirmishes — carry the tracker's own
  words and pass every rule. "Does this advance the process" is an LLM question with recency context,
  so scope stays in the classifier and stays **measured** (`tools/eval-content.py`), not gated after
  the fact. The evaluator itself had to be fixed first: it was scoring ~15% higher than a second pass
  agreed with, because unanswered rows counted as on-topic.
- **An archive cannot be rebuilt, so history preservation is a property, not an optimisation**
  (2026-12-02, audit 34). Watching the daily timer for A4 found `health.counts.events` go 441 → 151
  overnight: `--daily` published exactly what its 7-day fetch window found, so the window *was* the
  archive and every night deleted everything older — since September, invisibly, because fast runs
  accumulate a few hundred rows back by noon. 276 rows of one site's history are gone permanently:
  RSS returns about a week. Fixed in 3.8.0 (merge the window into the published archive, resolve it,
  expire at `archive_retention_days`), proven on production 151 → 184 with `carried 151, expired 0`.
  For the product that means two sentences an operator must be told: **your history starts the day
  you run this** (`pt new`, M5), and a shared corpus (M3) is where a missed fetch can still be
  recovered, because another site's poll of the same feed keeps the article.
- **Asking the model twice does not make a tier label publishable** (2026-12-02, `tools/tier-reask.py`).
  22 anchors, three framings: the site's batch ask, the same ask with the batch order reversed, and a
  one-row confirm ask quoting the same definition. Self-consistency: 20 of 22 (so batch-order
  instability is real but accounts for ~3 rows). Agreement with the operator's intended tier: first
  ask **12**, second ask **11**, confirm ask **14**, consensus-with-context-on-disagreement **11**.
  Cost measured too: the confirm ask moves **28%** of published `initiative` rows to `context`.
  Rejected: an agreement gate buys ~0 accuracy (the ±2 spread is inside the control's own run-to-run
  spread, audit 31) while silently moving a quarter of the initiative rows — the one thing the
  initiativeCount constraint forbids gaming.
  What the failure looks like is the useful part: the four anchors every framing reads as `context`
  (the Yellow Line barrier, PA-funded control of a junction, blocking aid) are *facts on the ground
  that change the process's terms*. Two independent wordings now fail to move those same rows — audit
  31's variant B and this confirm ask — so the wording lever is exhausted. The remaining candidates
  are not wording: the classifier sees a 300-character snippet, and a per-tracker statement of what
  counts as a step in that tracker (which is what `taxonomy.json` already models) is config, not prose.
- **The archive flood was a labelling gap, not a resolution gap** (2026-12-02, audit 33). 42 of 77
  annexation rows about one story are forty-one outlets' *reactions*. Text similarity cannot separate
  report from reaction — "churches set on fire" vs "bishop condemns the arson" score 0.62, while the
  pair that must stay distinct scores 0.42. An actor gate was built, measured and shipped **off by
  default** (three tunables), because the archive stores who *reported*, not who *acted*, and folding a
  statement about an event into the event is the defect the milestone rule already refuses ("in a
  region of flux" / "the region remains in a state of flux"). What shipped instead is labelling:
  a no-steps sentence, day headers that count a crowd, and a span line (v0.9.2–v0.9.4).
- **Milestone depth is shallower than it looks.** The report list is the pipeline's window (8 days),
  the milestone timeline a few weeks, the weekly review eleven — and nothing on the page said so.
  Depth is now stated where the reader meets it, and `eventsFiles`/`recentEventsTotal` carry the rest.
- **A settings page holds no rules of its own** (M6's first face: the admin General tab, engine 3.14.3).
  Fields come from the engine's `SITE_FIELDS`, knobs/ranges/defaults/effective values from its
  `TUNABLES`, rejections in the engine's own sentence. The `Auto-Update` tab it replaced was a picture of
  a scheduler: its interval boxes were read by nothing, and "Deploy live" stopped meaning anything when
  updates moved to the update server. A panel in a distributed system says which machine each fact belongs
  to — this machine, the update server, what readers get.
- **A schedule change is surgical or it is not allowed.** Only the five `[Timer]` keys the panel owns may
  be edited; expressions are validated with `systemd-analyze calendar` on the server, the unit is backed
  up, written, restarted, verified by next-elapse, and restored if the timer comes back dead. Read-only
  dry runs are the default path; nothing is sent unless the diff is understood.
- **Reading a site's settings must leave the site alone** — `--settings` and `--status` were creating
  `staging/`, `.locks/` and `.state/`. A question is not a run.
- **`schema_version` is a promise between a tool and a version.** `pt new` writes it, so the engine must
  read it: a pinned copy that is older than the file can say the file may carry keys it cannot see. A
  version is a fact to read, not a number to edit down.
- **Busy is a claim about a process, and that applies to every lock** (engine 3.14.5). The endpoint queue
  learned it in 3.14.2; the site's own lock had never been asked, and reported a dead pid as an active run
  for ten minutes on the update server. `--status` now answers gone / stale-but-alive / active / cannot
  tell, and a fast run takes a dead holder's lock at once. Operationally: `restart` on a `Type=oneshot`
  update unit interrupts the run and leaves exactly that behind — read `--status`, then `start`.
