# Invariants

Properties that hold for **every** site this engine runs, regardless of subject, language or
thresholds. They are the contract a reviewer checks a change against; the numbers, experiments and
before/after tables that *led* to them live in `AUDIT-2026-11.md`, and they are deliberately not
duplicated here — a measurement goes stale, a rule does not.

Each rule names what enforces it. If a rule has no enforcement, that is written down rather than
implied.

## Data

- **`events[]` in the payload is the archive. `summary`, `keyEvents` and `weeklyHighlight` are
  derived from it.** Nothing may remove rows from `events[]` to produce a shorter derived view: a
  field that is computed by deleting memory is a data-loss bug. *(Review rule — no checker.)*
- **One development lives in exactly one tracker's `events`.** `also_in` on a row is a pointer that
  another facet can read it through; it is not a second membership. Therefore `keyMetric`,
  `initiativeCount`, `contextCount`, `signalCounts` and `sourceMix` all count one set of rows once.
  Enforced: `tools/check-frames.py`.
- **A tracker declares whether it has a stage ladder.** `frame: process` (the default) has phases and
  a current rung; `frame: facet` publishes `phases: []`, `phaseIndex: null`, is never asked what stage
  it reached, and cannot report a stage change. A facet that declares phases is warned that they are
  ignored. Enforced: `tools/check-frames.py`.
- **Frame, ladder and rung are restated from config on every path that carries a tracker forward**
  (fast merge, daily quiet carry-over), never inherited from the previous payload. Enforced:
  `tools/check-frames.py`.
- **A stage is what the ladder prints.** A rung in `categories.json` is a string or an object over the
  site's **own** language codes; an object of any other shape — a model answering a stage as
  `{name, description}` — is reduced to its label at the one door every path reads a tracker through,
  and said to be doing so rather than repaired in silence. A stage carrying the site's languages is
  never flattened: that would delete a translation. The `str()` of a stage object that an older pin
  left in a real file is parsed as the literal it is, so those sites render too. Measured 2026-12-04
  on a wizard-made page: the ladder read `1. {'name': 'Issue Publicatio…` and the per-tracker page
  printed the whole repr as the current stage. Enforced: `tools/check-ai-transport.py`, section F.

## Judgement

- **A fetch window is a fetch, not a memory.** `--daily` classifies `daily_window_days` of news and
  used to publish exactly what that window found, so every night the archive lost everything older
  than it: measured on 2026-12-02, 427 published rows became 151, and a tracker's history went from
  eight days of dates to six. The window's rows are now merged into what is published, resolved by
  the same rule, and expire only at `archive_retention_days`. Enforced:
  `tools/check-archive-dedupe.py` (`check_daily_memory`).
- **A published cap announces itself.** `archive_publish_rows` bounds the file a reader downloads and
  the HTML a crawler is served; the file carries `total` beside `shown`, health counts the trackers it
  trimmed, and the page says so. Never a silent truncation.
- **The lower archive folding tier never crosses a verdict.** Raising `archive_gate_sim` / `archive_gate_words` makes the archive fold paraphrases the plain rule misses; it is turned up at the site's own risk, but not past this: a `process` step and its `context` stay two rows. Measured two rows at a time in `tools/check-archive-dedupe.py` — the cross-verdict pair is 2 rows with the guard and 1 without, same-verdict pairs fold either way.
- **A `context` verdict can never be `major`.** Importance is three levels — `major`, `notable`,
  `minor` — never a 1–10 grade, in the prompt or in the UI. `signal_score` survives only as a derived
  internal ranking weight. Enforced: `tools/check-signal-levels.py`.
- **`initiative` means the initiative itself moved; `context` means the world around it moved.** War
  escalation is content, and it is labelled. Enforced by the classifier contract in `prompts.*.json`;
  measured, not enforced, by `tools/eval-content.py`.
- **The source of a judgement is visible.** A row records whether a model or the keyword prior decided
  it, and health reports the counts. A keyword-only classification is always `context`.
- **One LLM call answers one kind of question.** Selection and prose are separate asks; phases are a
  third; translation is a fourth. `json_mode` is chosen per stage on measured output quality, not for
  consistency.
- **Validate, repair once with the exact complaints, then degrade loudly.** A rejected answer either
  comes back corrected or shows up as a counter in `health.json` — never silently substituted.

## Attestation

- **Attestation is one entry per publisher.** The same publisher reporting twice is a `reprint`, not
  confirmation. The publisher is the outlet that wrote the article, never the aggregator that
  delivered the feed. Enforced: `tools/check-archive-dedupe.py`, `tools/eval-content.py` (reporting).
- **Folding a repeat must not throw coverage away**: the surviving row keeps the attested publishers
  and the reprints. Enforced: `tools/check-archive-dedupe.py`.

## Publishing

- **Publish order is snapshot → archives → `data.json` → `health.json`, and health is written last.**
  Health describes what is live, so writing it first makes it a prediction.
- **A page must admit when it is stale.** The function serves the last good publish when the current
  one is malformed, marks it in a header, and the frontend says so. Missing `/health.json` is unknown,
  not healthy. Enforced: `tools/test-functions.mjs`.
- **Runtime state is never source.** `app/data.json`, `.state/seen.json`,
  `.state/translation-cache.json`, `.locks/` and KV are not committed, and a deploy tree must not
  contain them. Enforced: `tools/check-pt.py` (build refuses a tree containing `data.json`).
- **A Pages Function sets its own headers.** `app/_headers` does not apply to a Function response, so
  every HTML-returning function writes its own CSP and security headers. Enforced:
  `tools/test-functions.mjs`.
- **Structured data may only promise anchors the same render emits**, and `item`/`url` values are
  absolute. Enforced: `tools/test-functions.mjs`.

## Configuration

- **Identity and languages are config, and they travel with the payload.** `site.json` decides who the
  site is (`meta` in the payload: slug, name, tagline, baseUrl, languages, defaultLanguage); nothing
  in `functions/`, `app/` or the sitemap hardcodes them. Enforced: `tools/test-functions.mjs`,
  `tools/check-languages.py`.
- **The language list is authoritative for what the pipeline produces**: which text fields exist,
  which languages are translated into, the translator's answer shape, the term lists, which scripts
  count as contamination, and whether the translation stage runs at all. A one-language site makes
  zero translation calls. Enforced: `tools/check-languages.py`.
- **The engine writes internally in one working language** (`WORK_LANG`, English today) even for a
  site that publishes none; readers are offered only declared languages.
- **Language-code literals exist in four named tables and nowhere else** (`WORK_LANG`, `_LANG_NAMES`,
  `_SCRIPT_RANGES`, `_UI_FALLBACK`). Enforced: the ratchet in `tools/check-vocabulary.py`.
- **A number a reader can observe is configuration, not a constant in code.** The knobs in
  `site.json → tuning` are validated, reported when wrong, and left at their default. Enforced:
  `tools/check-tuning.py`.
- **No tunable may be captured as a function default argument**, which freezes at import. Enforced by
  name in `tools/check-tuning.py`.
- **A mechanism may not invent editorial policy.** Generic prompts state the output contract; the
  subject, the sources, the vocabulary bans and the thresholds are the site's. Enforced by review,
  measured by `tools/check-vocabulary.py` (deployment-only parts skip on a clone).

## A fetch is worth keeping, and a shared fetch is worth keeping once
- **The corpus stores raw items and never a judgement.** Verdicts (category, relevance, tier, signal, translation) are per site and live in that site's own state. Enforced by review and visible in the schema: the corpus has no category column. `tools/check-corpus.py` proves two sites reading one wire store it **once** while publishing separate payloads.
- **A `304 Not Modified` is not a feed failure** — and it is not a feed *speaking* either. It does not enter
  `feeds.failing`, does not raise a warning, and does not grow the corpus. What carries the other half of the
  fact is `feeds.last_body`, the last answer that arrived with a body: `feed_body_stale_days` (default 14)
  decides when the age of a body is named — in the run, in `health.json → corpus.bodyStale`, and in
  `--corpus-status` — with the age and with where the date came from. Measured by the operator of a live site
  (`SEAM-SITE.md` ask A8): 5 of its 72 feeds answer `403/406` to every identity the pipeline can send, the
  corpus keeps their validators, so every later conditional GET is answered `304`, and the panel read
  `failing: []` over bodies weeks old. The engine did not add a per-feed identity (ask A4, and the same
  argument as A64); it added the column that says when a source has to be retired or carried knowingly.
  Enforced: `tools/check-corpus.py` — an answer with a body stamps both columns, a `304` moves one and leaves
  the other; a body pushed back 26 days is named at 26 days `from: "body"` and the knob at 40 stops naming it;
  a corpus on the old schema gains the column empty and is measured by the last item it stored, `from: "item"`,
  so a migration cannot call a healthy feed overdue; a feed with no row there is `unknown`, never fresh.
- **A feed that gave nothing gets back what it gave before** (within `corpus_retention_days`), through the same age, title-hygiene and dedupe filters as a live fetch, never twice in one run, and the run prints where the items came from. Enforced: `tools/check-corpus.py`, including the case that matters: the page still carries the day a feed can no longer serve.
- **A corpus that cannot be opened is reported and survived**, never fatal, and it appears in `health.json → warnings` so a missing safety net cannot be mistaken for health.
- **One connection, used by one thread at a time.** The fetch pool is twelve threads wide and the corpus is one sqlite3 file, so the connection is never handed out raw: it goes through a wrapper that holds a lock, and reads return materialised rows. `check_same_thread=False` removes sqlite3's objection to the thread; it does not make concurrent use safe. Measured on the first deployment run: 501 store calls, 433 rows in the table, and "bad parameter or other API misuse" in `health.json`, with the engine's own counters claiming more rows than the file held. Enforced: `tools/check-corpus.py` section E, which fails eight ways when the lock is taken back out.

## One model, one queue, and a run that cannot get it stops
- **The model is a single resource, so asking it is guarded.** A site joins a queue keyed by the
  endpoint's host before the first model call and leaves it after the last one; fetching is not
  inside the queue. Enforced by `tools/check-endpoint-lock.py`, which drives two real processes and
  reads `main()`'s call order, and which fails when the fetch-only guard or the release is removed.
- **Waiting has a budget, and running out stops the run rather than crowding in.** A stopped run
  publishes nothing, leaves the previous payload serving, and says so in `health.json` with
  `published: false`, `stopped` and `stillPublishedAt`. Nothing is lost: the fetched items are in the
  corpus and unmarked in the seen store, so the next run retries them. Enforced: `check-endpoint-lock`,
  section G, which asserts the local payload is not touched.
- **An endpoint that is not llama.cpp is answered, not waited on.** `chat_template_kwargs` (a llama.cpp
  and vLLM extension, not part of the OpenAI schema) is sent until an endpoint refuses a request *while
  naming that key*, and is not offered again for the rest of the run. Any other 4xx — wrong key, a
  model this endpoint does not serve, a body it will not take — is reported once with the endpoint's
  own sentence and never retried, because waiting cannot change a decision about the request; 429, 503
  and refused connections are still retried with backoff, which is what the backoff exists for.
  Measured 2026-12-04, trying a hosted endpoint: the strict 400 cost 30 s + 60 s per ask, some 25
  minutes of a daily run, and the run then published a payload with no prose. Enforced:
  `tools/check-ai-transport.py`, sections A–E, against fixtures that answer 400/401/429/503.
- **A holder that has gone quiet is dead, not busy**, and the takeover names it. Enforced:
  `check-endpoint-lock`, section C.
- **Every lock asks whether that process is running, not whether the file is fresh.** A heartbeat stops
  when a process dies, so an old heartbeat cannot distinguish a slow run from a dead one, and a fresh
  heartbeat cannot distinguish a live run from a run interrupted minutes earlier. The endpoint queue
  measures silence; liveness is answered with the pid. A site's own update lock does the same: a fast run
  takes a lock whose holder has exited immediately, naming the pid, the stage it never came back from and
  the heartbeat age, with the stale window kept as the fallback for a lock with no pid to ask. `--status`
  answers about the process — gone, stale-but-alive, active, or "liveness could not be checked" — and a
  lock holding no pid says so instead of guessing. Measured on the update server: a `Type=oneshot` update
  unit restarted mid-run left a lock pointing at an exited pid, the next run printed "Another fast update
  running (pid …) — waiting" for the full ten-minute window, and `--status` called that lock "active". A
  service restart on an update unit is therefore not how you trigger an update. Enforced:
  `check-endpoint-lock` sections J and K (dead holder taken over and named, live holder waited for and
  reported active, pid-less lock cannot claim liveness).
- **health.json describes the last run, not the last publish.** That sentence is only safe because
  `published` and `stillPublishedAt` make the difference readable.

## A site is a directory, and its memory is its own
- **A run pointed at a site may not read or write another site's files.** Config, `.env`, `.state/`,
  `.locks/`, `staging/` and `app/data.json` all live in the site's directory (`PT_SITE_DIR`); unset,
  that directory is where the pipeline script sits, which changes nothing for an existing deployment.
  Enforced: `tools/check-new-site.py` compares the checkout's own cache files (mtime and size) before
  and after driving a second site end to end.
- **KV keys are not namespaced by site**, so a namespace is per-site and is named in that site's
  `.env`. Nothing in the engine can catch two sites writing one namespace; the front door says so in
  the `.env` it writes.
- **A built page says who the site is, whether or not its template has markers.** A marker-free shell
  is another site's finished page: the build rewrites the fields that carry identity — title, social
  card, description, canonical, structured data, the robots `Sitemap:` line — and the command that
  copied such a template states what the build cannot fix. Enforced:
  `tools/check-new-site.py` (title, `og:site_name`, JSON-LD, sitemap line).
- **A site's `.env` outranks the checkout's, and `.env` is read whether or not `python-dotenv` is
  installed.** The KV namespace and the Pages project are per-site while the AI endpoint is shared, so
  the site's file is read last. On a machine without the library the engine parses the file itself and
  prints how many values it took — silently falling back to built-in defaults while a real `.env` sits
  next to the script is the bug this closes.
- **Evidence before scaffolding.** A new site's feeds are probed with the pipeline's own fetcher
  before a single file is written; a feed set that returns nothing is refused, not scaffolded. Enforced
  by the same check.

## Building a new site, from a question

- **A recommended source must be able to feed the next run.** Answering is not enough: a source
  reaches `rss-feeds.json` only if it answered, offered an item inside the window a run reads (7
  days), and carried the subject in at least 15% of its sampled headlines — or its own name/URL is
  built from the subject's words, which is what a query feed looks like. The measured trap: Google
  News query feeds scored 47% on-subject with nothing newer than 2014 inside the window, and a site
  built on them fetched 36 headlines on its second run and published none of them. Enforced:
  `tools/check-wizard.py` (`/stale/rss`).
- **Relevance is per headline and is word overlap, and the wizard says when that is blind rather than
  judging.** If no source carried a single word of the subject, in the language it was typed in, the
  wizard calls its own measure blind and keeps the fresh general sources under `keep: general`, naming
  the fallback and the file the operator can still fix. A general paper is a legitimate fallback for a
  narrow subject: the model judges every row's scope, in any language the site publishes.
- **A site is not built on headlines it cannot show its readers.** If a kept source's sampled
  headlines are in a script none of the site's languages covers, the wizard states both consequences
  before writing any file: the subject measure and a tracker's keywords cannot see them, and the
  engine translates out of the work language into the published languages, never from a source's own
  language into it. Enforced: the same check (`/hebrew/rss`).
- **A proposed tracker is refused unless a keyword of it appears in a fetched headline** — exact
  phrase, then stems of words of five letters or more, then every word of a shorter phrase. The
  headlines are the only evidence a brand-new site has about its own subject; a tracker from the
  model's general knowledge is a tracker that will not match what these sources print.
- **What a new site is told about itself is what it actually got.** Trackers proposed from fetched
  headlines are named as evidence to narrow, not as a placeholder; a placeholder that was written is
  named a placeholder. A site scaffolded inside the engine checkout is told it is **not a repository**
  — this repository ignores `sites/`, so none of its files are versioned — with the exact vendoring
  command that makes it a site carrying a pinned engine copy. Measured 2026-12-04: the wizard wrote 4
  proposed trackers and then announced categories.json was a placeholder, and nothing said the new
  directory held no git history.
- **The wizard publishes nothing.** It writes config, runs, builds and serves locally. A KV namespace,
  a Pages project and a git push stay human.
- **A required answer missing from an unattended run stops the run.** The engine does not invent a
  subject, a name, trackers, keywords or exclusions; the error names the answer key that would supply
  it. `--no-probe` is the only way to scaffold on unmeasured sources, and it prints that nothing was
  fetched.

## Checks

- **A check states what it read**: deployment config, example mocks, or a fixture
  (`tools/ptconfig.py`, printed by the battery).
- **A check that cannot be made here says so and skips with a reason** — it never passes vacuously and
  never fails a clone for lacking this deployment's subject.
- **A missing tool is a skip that names the binary**, never a pass and never a crash.
- **A check that names a function that no longer exists is vacuous**; renaming a function must rename
  the assertions about it in the same commit.
- **A check that races the page or pins a number the pipeline is designed to change is a bug in the
  check.** Wait for the render; assert relationships, not counts.
- **A check that runs the pipeline points it at a scratch site**, with `PT_SITE_DIR` and `PT_DOTENV=off`,
  so it cannot write a live deployment's lock, state, corpus or run report. The scratch site is given the
  two files the pipeline dies without (`categories.json`, `rss-feeds.json`) and a feed on a port nothing
  listens on: enough to reach the question under test quickly, nothing to fetch. A check whose fixture
  reads this deployment's 72 feeds is slow, network-dependent and no more informative.
- **A check that asks whether a process is running excludes itself.** `pgrep -f '<the very command line
  you are about to run>'` matches its own probe, and a poll loop built on it reports "still running"
  forever. Ask the thing being asked about instead: the lock's `--status`, the unit's state, the run
  report's timestamp.

## Two repositories, and the promises between them

- **A pin is a claim about bytes, and it gets checked.** `ENGINE.lock` says "the engine here is version X";
  `tools/check-pin.py` compares every file that version ships, except the ones the site owns, against what
  is on disk, and names what disagrees. Without it, a merge, a hand-fix made during an outage, or a bump
  interrupted halfway leaves a site whose pin and code disagree — and the next bump then computes "what
  changed" from a version that was never there, so a site edit is mistaken for an engine change and an
  engine fix goes missing. Enforced: `tools/check-pin.py` in every pinned site's battery; measured when it
  caught this deployment's pin one commit stale on its first run.
- **Instructions are not code, so they do not travel.** The engine's `AGENTS.md` says "this directory is the
  engine, it is not a site". Vendoring copied it into a site checkout, where it told the next agent working
  there that the site's deployment was engine work and named another project as its home — the same class of
  defect as a copied donation link or a foreign sitemap line. `SITE_OWNED` keeps it out of a site; a site
  that wants instructions writes its own. Enforced by `tools/check-vendor.py`.
- **A tool may remove only what it can prove it placed.** "Byte-identical to what the previous pin placed"
  is not proof: this deployment's `.gitignore` coincides with the engine's, the rule fired, and a bump
  deleted the file that keeps `app/data.json`, `.state/`, `corpus/` and `.locks/` out of git — the next
  `git add -A` would have committed the pipeline's memory. Removal is now a named list with one entry
  (`AGENTS.md`), the only thing the engine writes that a site must never hold. Enforced: the site's own
  ignore rules survive every bump, asserted in `check-vendor`.
- **Comparison ignores carriage returns and says so.** A tag stores LF; a Windows checkout may store CRLF.
  Treating that as "the site edited this file" would leave every engine file behind on every bump and bury
  the two the site really changed. A match that needed the ignoring is reported by name.
- **The engine's line-ending rule is offered, not imposed.** `.gitattributes` with `* text=auto eol=lf`
  dropped into a checkout that already stores CRLF makes git report every text file as modified, turning an
  engine bump into a line-ending diff nobody asked for. It is named and deferred; a site adds it in a commit
  that is only about endings.
- **A tool that copies a lot must be narrow, dry-runnable, and counted.** `tools/papertrail-export.py`
  builds an engine tree out of a deployment, and it read the deployment's legacy `engine/` directory for
  `README.md`, `CONTRACT.md` and `docs/invariants.md` — copies that stopped being current the moment the pin
  began shipping the real ones. Every export therefore reverted whatever this repository had gained:
  `docs/invariants.md` 20,394 bytes at v0.9.15 and 17,508 at v0.9.16, `README.md` 11,793 then 11,476,
  `CONTRACT.md` 10,071 then 9,867 — and the reverted files then looked like an engine change in every pinned
  site. A pinned site never exports the engine's prose back; `--only` narrows a run to the paths a legacy fix
  touched; `--dry-run` answers "what would this write?" and writes nothing; and `tools/check-export.py` counts
  the files in the tree it builds (which is how 25 `__pycache__/*.pyc` riding along were found).
- **A tool's report is not its work, so nothing may be able to stop the work by refusing the report.**
  `papertrail-vendor.py` printed as it copied, so piping an engine bump through `| head -2` killed the run
  between `ENGINE.lock` and the generated operator page: the live site's pin moved three versions while
  `START-HERE.md` still said "engine pinned at v0.9.16", and no check objected because a generated page is
  prose, not an engine file. Reports are buffered and written once at the end. Measured by `check-vendor`:
  plant a stale pin line, bump with stdout closed after one line, require rc=0 with both the pin and the page
  naming the new tag; strip the buffering and it fails with rc=120.
- **A heartbeat has to beat from inside the work, not only at its boundaries.** The update server spent nine
  minutes in `classifying` with the site lock's heartbeat aged to 505 seconds — past the five-minute stale
  window — for a run that was alive and working, because pulses were written at stage boundaries and the
  thread meant to pulse them was never started. Liveness is a question about the process (3.14.5) and that is
  what protects a run; the heartbeat is still the instrument an operator reads and the number another
  checkout on the same machine sees, so a long stage pulses it itself, rate-limited, and pulses only the
  claims it holds — a site lock for a run, an endpoint claim for anything waiting on the model. Measured by
  `check-endpoint-lock` section M.
- **Engine prose is authored where the engine is.** If a file is shipped by a pin, the copy in a site exists
  because the pin put it there. Editing it in a site, or exporting it back from one, reverts the version that
  was written where it belongs.
- **Adoption is allowed only when the files match the claim.** `--adopt` writes the first pin for a site that
  already carries the engine; it refuses if an engine file genuinely differs, because the pin would then
  misdescribe the code beside it. `--take-engine` is the deliberate way through, keeping the site's copy as
  `<file>.site-old`. Enforced: `tools/check-vendor.py`.


## Identity on the wire, and a translation cache that remembers its rules (2026-12-06)

- **A site introduces itself to feeds by its own name.** The default user-agent is built from `site.json`
  (`slug`, `base_url`) and the engine version; `fetch_user_agent` replaces it whole. The engine source holds
  no site name and no ancestor product in any string that could reach the wire — `PeaceMeter` survives only
  in the comment that explains what it used to be. Measured first, over all 72 feeds from the update server:
  the name changes nothing about what answers, and five feeds refuse this machine for every user-agent
  including a browser's, while `health.json` calls them healthy because the corpus's conditional GET answers
  `304`. Measured after: `tools/check-fetch-identity.py` catches the string off a socket, so the row is about
  the request the pipeline sends.
- **A cached translation is a decision, and it says what it was decided under.** Each entry carries a
  fingerprint of that language's translation ask; `health.json → translation` publishes
  `cacheEntries/cacheStaleConfig/cacheUnlabelled/translationContract`. A superseded entry is kept and counted,
  never silently evicted — changing a site's voice is an editorial act, and the operator does it
  (`pt translations --term … --drop`, `--stale-config`). An entry written before labels existed is served and
  reported as unknown rather than rewritten as if it were current. Asking must not create runtime directories.
- **A translation decision is validated before it is kept, and the policy says what contamination is.**
  Measured on the live deployment (audit 56, 2026-12-17): 80 entries carrying CJK inside Hebrew/Arabic
  answers, or Latin fused into a Hebrew or Arabic word, entered `.state/translation-cache.json` through the
  per-line fallback, which cached every answer without checking it; cache hits were served without
  re-checking; and the strict batch rule rejected the legitimate carry-over tokens beside them (IMEC,
  UKMTO, DW.com). One policy now holds the batch answer, the fallback and the cache read: a token the
  original carries is legitimate in whatever script it is written; a script fused into a word, a
  foreign-script token the original does not carry, and another published language's script the original
  does not carry are contamination; spaced Latin is legitimate (the ambiguous set the audit left alone on
  purpose). A failure is never a decision: a model failure or a rejected answer comes back empty, uncached
  and counted (`translation.fallbackEmpty / fallbackRejected / cacheRejected` in `health.json`), so the
  next run asks again. Enforced: `tools/check-translation-cache.py` row 7.
- **The working-language field carries the working language.** Measured on the live deployment
  (2026-12-16): two rows from Hebrew-language feeds carried Hebrew in the `en` field, because
  event text is built from the raw headline and the frontend's script guard for the working
  language performs no check; five native-language feeds added the same day made it a daily
  path. Headlines whose script is not English's are normalised in one batched ask per chunk
  before classification — the corpus keeps the item as it arrived, a title the ask did not
  clean keeps its original, and `health.json → headlines` plus the run line say how many were
  normalised and how many were kept. The template's script check stays a backstop, not the
  fix. Enforced: `tools/check-languages.py`.

- **A deployment names the ref its update machine stands on.**
- **A pin bump changes the protocol underneath a site, so the protocol travels with the pin and the reading of it is recorded.** `SEAM.md` (the engine's half, shipped inside the copy) lists what may not move silently and carries a change-log row per tag; `SEAM-SITE.md` (the site's half, never rewritten by the tool) answers what only a site knows, and its `Read at:` line is what `check-pin.py` holds against `ENGINE.lock`. A tool may write that line when it creates the file — at creation the pin and the file are the same fact — and may never move it on a site's behalf, because the line claims somebody read something. A release with no change-log row is refused in the engine tree for the same reason: the bump would arrive with nothing to re-check.
- **The questions in a site's half stay questions until the site answers them.**
- **A fixture that asks *how old* takes its dates from the clock the code reads.** A fixture pinned to `2026-12-02` while `_merge_daily_archive` measured `ARCHIVE_RETENTION_DAYS` from the wall clock failed a week later on the calendar, and a fixture feed with literal `pubDate`s stopped being inside the fetch window. Pin a clock only where age is never compared; otherwise build rows from `datetime.now(...)`, or shift every date by the same span so the *relative* ages the check depends on survive. The starter file carries `TBD` markers and `check-pin.py` refuses an unanswered note; the engine must not guess which keys a site reads or what that site wants changed. `DEPLOY_REF` in a site repository names a tag  like `deploy/v0.9.36`; `check-pin` fails while it names a tag that does not exist, is not on the remote,
  or points at a commit carrying a different pin. The point is that production moves when the *ref* moves, not
  when somebody remembers to push: measured, a bump committed locally and never pushed simply never arrived,
  and both machines' batteries stayed green because each was reading its own tree.
- **An update machine selects a tag, not a branch, and reads nothing from its own working tree to do it.**
  The newest `deploy/*` tag by version order is what it checks out; `DEPLOY_REF` is what the checked-out tree
  declares, and `check-pin` proves tree, pin and tag agree. Reading `DEPLOY_REF` from the tree to decide what
  to check out cannot work the first time it is introduced: measured, that version printed `grep: DEPLOY_REF:
  No such file or directory` and `fatal: empty string is not a valid pathspec`, and would have run on whatever
  the machine already had. A detached HEAD on an update machine is by design; the unpushed-commits row skips
  there and says why, because on a working machine the same state means a bump that was never committed.
  (`deploy/<engine-tag>`), the vendor tool writes it with every pin and prints the command that makes it real,
  and `tools/check-pin.py` refuses while it names a tag that does not exist, is not on the remote, or points at
  a commit carrying a different pin. A branch tip is not a deployment: this repository's deployment once ran a
  day behind the pin its own working tree recorded, because the bump was committed locally and never pushed,
  and *both* batteries were green — each on its own tree, neither wrong about what it was reading.
- **A check that asks the engine for an answer reads a file, not its stdout.** Importing `ai-analyze-prod.py`
  replaces `sys.stdout` with a fresh `TextIOWrapper` when the inherited encoding is not UTF-8 (line 91), so a
  child that was asked to `print` its answer can return rc=0 with no output at all: a failing row that measured
  nothing but plumbing (measured with `check-fetch-identity.py` under `run-checks.py`, where the same check
  passed standalone). And any check reading a pipeline child's pipes must say `encoding="utf-8"`: the engine
  prints Hebrew and Arabic, and the Windows default codepage raises `UnicodeDecodeError` in the parent while it
  reads the answer.

## Rules that were written in a deployment's instruction file (lifted out on 2026-12-06)

Six rules about how the pipeline judges content were recorded only in the Peace Paths repository's
`AGENTS.md` — a place a site should not have to keep, and a place the engine's own checks would not
notice them. They move here, with their measurements intact, and a site receives them as pinned prose.
Each one is enforced by a check that runs in every site:

- **A rename on the wire ships as a switch the payload carries.** The engine's first deployments answered
  under `X-Peace-Paths-Data`; the contract declares `X-Papertrail-Data`. Emitting both names forever would
  make the engine keep a promise nobody reads, while dropping the old one in one commit breaks the page in
  between — the Functions and a site's frontend do not deploy at the same moment, and a browser may hold an
  older frontend than the Functions answering it. So: the declared name always, the older name only while the
  payload being served asks for it (`site.json → legacy_data_header` → `meta.legacyDataHeader`), a payload
  with no such key keeps both, and a 503 with no payload at all answers under both because there is no choice
  to read and a monitor on either name should see the outage.
- **A check that probes a file writes the file it probes.** The first version of the header-switch row asked a
  preview server about `app/data.json` and expected the fixture's planted contents — but an earlier row in the
  same block writes its own payload into that fixture, so the row was reading whatever the last row left
  behind. It reported `payload false: old=kv` for a switch that was working. A probe that does not state the
  bytes it is probing is measuring the check, not the code.
- **Event resolution:** similarity is IDF-weighted over title+snippet inside a solution bucket,
  threshold 0.52, entity-gated, with a headline-subset rule. Judge any change with
  `python tools/check-clustering.py --fixture tests/fixtures/articles-2026-11-27.json` — it prints
  the old rule's merge groups next to the new rule's. 0.45 already merges different events that
  merely share a topic.

- **The classifier must not see a tracker's own recent headlines.** `_make_classifier_prompt(cat_map)`
  is called without `solution_contexts` in `main()`. Injecting them made a mislabelled bucket recruit
  more of the same (measured: the Costa Rica/Albanese saga reproduced 8/8). Phase and narrative
  prompts may still use context.

- **Snippets are prose, never markup.** `_extract_text` unescapes (twice — some feeds double-escape),
  strips tags and drops URL debris. Google News escapes its anchor markup inside CDATA and BeautifulSoup
  unescapes it, so `get_text()` handed back a `<a href="https://news.google.com/rss/articles/CBMi…">`
  blob: 34 of 130 archived rows had that as their snippet, it was the classifier's `[SNIPPET]` for all
  eight Google News feeds, and it invented fake entities for the resolution entity gate. New rows are
  clean at ingest; `_fix_event_snippet` repairs memory rows at publish. Do not let a snippet field
  contain tags or links — the link lives in `link`.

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
