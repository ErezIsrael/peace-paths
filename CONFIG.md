# Local configuration

The repository is a **general engine**: fetching, filtering, classifying, resolving, narrating,
translating, publishing, and the front-end. What it publishes is decided by files that stay on
the machines that run it. Nothing that encodes one person's subject, sources, wording, AI server
or Cloudflare account is in git.

| Local file (gitignored) | Example in git | What it decides |
|---|---|---|
| `.env` | `.env.example` | AI server URL and model, Cloudflare token/account, KV namespace id |
| `site.json` | `site.example.json` | who the site is for its readers: `slug`, `name` and `tagline` (one string, or one per language), `base_url` (the address it answers on), `languages` and `default_language`. The pipeline publishes this into the payload as `meta`, and the pages read it from there |
| `categories.json` | `categories.example.json` | which subjects the site tracks, what kind of thing each one is (`frame`: a `process` with a stage ladder, or a `facet` with none), their stages, and their `keywords` — the keyword *prior* handed to the classifier comes only from here, never from the code |
| `vocabulary.json` | `vocabulary.example.json` | the words and sentences the engine cannot know: `exclude_terms` (what this site never wants — sports, celebrity, product spam), `subject_terms` (what rescues an otherwise-excluded item), `outlet_names` (publishers that appear as headline suffixes without being feeds we read), `calque_repairs` (a loanword the model writes instead of the site's term, and what to replace it with), and `ui` — the phase ladder, the direction words, and the sentence templates that state a change of phase or direction, in each language the site speaks |
| `rss-feeds.json` | `rss-feeds.example.json` | which feeds are read. Rows are `[feed name, url, tag]`, optionally `[name, url, tag, publisher]` — the 4th element names the real publisher when the feed is a section of a larger outlet or an aggregator link |
| `rss-feeds.retired.json` | — | feeds that were measured to return nothing; a log, not input |
| `source-profiles.json` | `source-profiles.example.json` | how each publisher leans (`lean`, `region`) — fed to the classifier and shown to readers as the source mix |
| `stakeholders.json` | `stakeholders.example.json` | per-subject people and organisations to contact; reaches readers through the published payload |
| `taxonomy.json` | `taxonomy.example.json` | output of `--review-taxonomy`, working data for proposing new subjects |
| `prompts.json` | `prompts.example.json` | the editorial policy in words: what counts as relevant, what counts as progress, and the translation ask — `translation.he_glossary` / `.ar_glossary` (the terms your site insists on), `translation.rules` (how a sentence must read, including the calques your readers stumble over) and `translation.system`; an optional `translation.user` replaces the whole ask |
| `wrangler.toml` | `wrangler.example.toml` | KV namespace id for local `wrangler` use; a git-integrated Pages project takes its binding from the dashboard |

Three rules the code enforces rather than assumes:

- **Missing input fails loudly.** A missing `rss-feeds.json` or `categories.json` stops the run
  and names the example to copy. A missing `prompts.json` prints that the run is using the
  built-in generic prompts, which state the output contract and hold no opinion about news.
- **Nothing is baked in.** `ai-analyze-prod.py` has no model name, no KV namespace id, and no
  subject vocabulary: no category keywords, no exclusion list, no outlet aliases, and no
  reader-facing sentence of its own in any language but English. If `AI_MODEL` is
  empty, `_resolve_model()` asks the server (`GET /v1/models`) and prints which model it chose. If
  `CLOUDFLARE_KV_NAMESPACE_ID` is empty, publishing is refused rather than silently writing
  somewhere else. If `vocabulary.json` is missing the run continues with no exclusion policy and
  says so — because silence there would read as "the site excludes nothing"; a `ui` block that is
  absent leaves the reader with English-only momentum and phase-change sentences, and the run says
  that too.
  `python tools/check-vocabulary.py` pins all of it: the shape of the lists, the absence of any
  term list inside the pipeline, the exact wording a reader gets ("שינוי שלב: נוהל משא ומתן אל נחתם"),
  a ratchet that fails if a Hebrew or Arabic word reappears in the code outside the month table —
  the translation rules used to be exempt too, and are not any more —
  pass-1 outcomes over 266 real fetched articles, and the fact that a
  keyword tie is settled by category order rather than by dictionary order.
- **Identity is configuration too, and it travels with the data.** `site.json` says who the site is
  for its readers; the pipeline publishes it into the payload as `meta`, and everything that has to
  name or address the site reads it from there — the server-rendered history page, the sitemap, the
  language switcher in the browser. A missing `site.json` publishes the site with no name of its own
  and says so; a `base_url` that is not an absolute URL, a `slug` with anything but lowercase letters,
  digits and hyphens in it, and a `default_language` that is not one of `languages` are each reported
  and then ignored, because the alternative is publishing a canonical URL, a storage key or a language
  default that is quietly wrong. `python tools/test-functions.mjs` pins what the pages do with it: a
  page titled with the name the payload carries, alternates only for the languages the payload
  declares, and a sitemap and a page that cannot disagree about where the site lives.

## What a clone gets, and what it can prove

A fresh clone has none of the files above — only their `.example` twins. That is enough to run every
offline check:

```bash
git clone <this repository> && cd <this repository>
python tools/run-checks.py

  config: example mocks only — this checkout has no local config at all
  PASS  check-languages                    PASS: 0 problem(s)
  …
  9 passed, 0 failed, 4 skipped (pass --live for the model and live-site checks)
```

The rule that keeps that honest, in `tools/ptconfig.py`: a checker reads the deployment's file when
the checkout has one and the shipped example when it does not, and the runner prints which. A check
that would be measuring nothing says so — the 266-article keyword-prior counts and the pinned
Hebrew/Arabic sentences are `skip`ped on mocks, because those numbers describe this deployment's
keywords and words, and over the example they would describe the example.

Two consequences worth knowing before you read a green row:

- **The mocks are tested artifacts, not comments.** `prompts.example.json` and
  `vocabulary.example.json` must agree — every term the example repairs is a term the example forbids,
  and a replacement must not contain the word it replaces. (The example Arabic pair did exactly that,
  which made one checker unsatisfiable for months.) Bans in an example are written one word at a
  time, because that is the shape the coherence check can read; a phrase ban is split apart and stops
  matching its repair pair.
- **A missing tool is a skip that names the binary, never a pass.** `test-functions` needs `node`; the
  model server has none, so its battery ends `8 passed, 0 failed, 5 skipped` plus
  `⚠ 1 of those skips is a missing tool, not a choice: test-functions`.

The local admin panel (`test/dev-serve.py`) needs one more piece of config, because it sshes to the
machine that runs the pipeline: `PT_AI_SERVER=user@host`, in the environment or in `.env`. It is not
a default in the code — a tracked address is one operator's network in everyone's clone — and with it
unset the panel says so instead of failing to connect to a stranger's IP.

## The identity the payload carries

| field | who reads it |
|---|---|
| `meta.slug` | the browser, as the prefix of the storage key holding the reader's chosen language |
| `meta.name` | the tab title, `og:site_name`, the JSON-LD brand, and the wordmark — each in the language the reader is being served |
| `meta.tagline` | the strapline under the title, and the history page's one-line description |
| `meta.baseUrl` | every `rel=canonical`, `og:url` and `hreflang` on a server-rendered page, and every `<loc>` in the sitemap. When it is set it wins over the request host, so a custom domain and the `pages.dev` mirror cannot disagree |
| `meta.languages` | the language buttons a reader is offered, in the order the site lists them, and the alternates in the sitemap — always intersected with the languages `translations.json` can label |
| `meta.defaultLanguage` | what a first-time visitor is served, in the browser and at `/s/<id>` with no `?lang=` |

The site's **name in git is not its name in the world**: the Pages project, the KV namespace and the
server directory keep whatever they were created with, while the reader-facing name lives only in
`site.json`.

### The links a site points at

These are optional. Every one of them is a choice the operator makes, and the page says nothing about
them if the operator says nothing.

| key | what it is for | what happens when it is absent |
|---|---|---|
| `logo` | the glyph beside the wordmark (default `🕊`) | — |
| `issues_url` | the "report a problem" link, and the tracker named in the sitemap of a copied page | no report-a-bug link |
| `contact_email` | the `mailto:` in the footer, and the `email` in the structured data | no contact link |
| `donate_url` | a donation link, **only ever** asked for by the site's own config | no donation link at all |
| `dataset_name` / `dataset_description` | the `Dataset` in the structured data, which otherwise falls back to a sentence the engine wrote | the engine's own sentence is used |
| `footer_links` | replaces the whole footer link list; `{site}` in a url expands to `base_url` | privacy / terms / accessibility, plus report-a-bug and contact when those keys are set |

**What a build does when the frontend in the site directory is another site's finished page.** A site
directory may carry its own `app/` instead of the engine's template — that is how this deployment works.
When such a page calls itself a name that is not this site's, `pt build`:

- restates the crawler-visible identity: title, description, social card, canonical, `og:url`, structured data;
- restates the **accessible name of the page's landmark** and the **wordmark text**, which a crawler and a
  link preview read before any script runs;
- restates the previous owner's **donation, mailbox and repository links** from `site.json`, or removes
  them when this site names nothing to put in their place. A donation link is the starkest case: money,
  asking a reader to send it to a stranger;
- says all of this in the build note, and says out loud how many static strings are in a language this
  site does not publish — a reader with JavaScript sees this site's language, while a crawler, a preview
  and a no-JS browser see the copied page's.

Two things it will not do. It will not rewrite the copied page's **UI strings**: the page has no markers
for the build to work from, so guessing at them would change meaning. And it will not touch any of this
when the page already calls itself this site's name — otherwise building a deployment would edit the
deployment, removing links its owner chose. `tools/check-new-site.py` tests that pair: a copied page gets
restated, a site's own page does not.

### Which header names one answer is published under (`site.json → legacy_data_header`)

`X-Papertrail-Data: kv | snapshot | none` is the response header CONTRACT.md declares: only the Pages
Function knows whether it answered from the current publish or rescued the site with `data.json.prev`, and a
payload cannot say that about itself. `X-Peace-Paths-Data` is the same answer under the name this engine's
first deployments used.

It is now a switch rather than a permanent pair, because "someone here still acts on the old name" is a fact
about one site — its own frontend, its monitors — and a header nobody reads is a promise the engine keeps
making forever:

| `legacy_data_header` | what a reader gets |
|---|---|
| absent / `false` (default) | `X-Papertrail-Data` only |
| `true` | both names, with the same value |

The choice is published in the payload (`meta.legacyDataHeader`), not read from `site.json` by the Functions —
they are a separate deployment that cannot see the file. Two consequences worth knowing before you turn it:

- **A payload that predates the switch has no such key, and keeps both names.** So deploying the Functions
  never has to happen in the same second as the next pipeline publish; the change takes effect at the publish
  after that, and turning it back on needs no redeploy at all.
- **A 503 with nothing published answers under both names.** There is no payload to read the choice from, and
  a monitor on either name should see the outage rather than a differently-shaped deployment.

`tools/test-functions.mjs` asserts all four shapes (off, on, a snapshot carrying the snapshot's own choice,
and the 503), and `tools/check-pt.py` asks a local preview the same question, so the mechanism is measured on
both the Function and the preview server rather than in one place only.

### Which header names one answer is published under (`site.json → legacy_data_header`)

`X-Papertrail-Data: kv | snapshot | none` is the response header `CONTRACT.md` declares: only the Pages
Function knows whether it answered from the current publish or rescued the site with `data.json.prev`, and a
payload cannot say that about itself. `X-Peace-Paths-Data` is the same answer under the name this engine's
first deployments used.

It is a switch now, not a permanent pair, because "someone here still acts on the old name" is a fact about
one site — its own frontend, its monitors — while a header nobody reads is a promise the engine keeps making
forever:

| `legacy_data_header` | what a reader gets |
|---|---|
| absent or `false` (default) | `X-Papertrail-Data` only |
| `true` | both names, same value in each |

The choice travels in the payload (`meta.legacyDataHeader`) rather than being read from `site.json` by the
Functions, which are a separate deployment and cannot see that file. Two consequences worth knowing before
turning it:

- **A payload that predates the switch carries no such key and keeps both names.** Deploying the Functions
  therefore never has to land in the same second as the next pipeline publish; the change takes effect at the
  publish after that, and turning it back on needs no redeploy of anything.
- **A 503 with nothing published answers under both names.** There is no payload there to read a choice from,
  and a monitor watching either name should see the outage rather than a differently-shaped deployment.
- **The other direction cannot be fixed from here.** A browser holding a frontend older than the switch reads
  only the older name, so a rescued answer would look to it like an ordinary one. That window closes when the
  site's own frontend — which is the site's file, not the engine's — moves to the declared name; the engine's
  template already reads the declared name first and falls back, and `tools/check-pt.py` refuses a checkout
  whose frontend reads only the older name.

`tools/test-functions.mjs` asserts all four shapes — off, on, a snapshot carrying the snapshot's own choice,
and the 503 — and `tools/check-pt.py` asks a local preview the same question, so the rule is measured against
the Function *and* the preview server rather than in one place only.

### Who a feed sees (`site.json → fetch_user_agent`)

Every site built from this engine used to knock on publishers' doors as `Mozilla/5.0 (compatible;
PeaceMeter/1.0)` — a name from the project this one grew out of, printed by every deployment, answering a
publisher with something they cannot look up. The default is now built from the site itself:

```
Mozilla/5.0 (compatible; <slug>/<engine version>; +<base_url>)
```

`fetch_user_agent` replaces that whole string, for a deployment that would rather name a mailbox of its own.
`pt settings` prints what will be sent and where it came from, and `tools/check-fetch-identity.py` measures
the string off a socket, so the row is about the request the pipeline sends rather than about a function that
returns something.

Measured on the update server against all 72 configured feeds *before* changing anything: the old string, the
site-derived string and a desktop-browser string fail **the same 5 feeds** (Guardian, Amnesty, Euronews-ME,
Iran International, CCHR — 403/406 from that machine, for every user-agent tried). Those feeds read as healthy
in `health.json` only because the corpus holds their validators and conditional GET answers `304`: the blocked
body is never asked for again. A bare `Mozilla/5.0` is strictly worse (one extra refusal). So this is an
identifiability change, not an access trick — a feed that refuses this machine will not be argued out of it by
a different string, and the name is free to change precisely because nothing on the wire depends on it.

**There is no per-feed identity, and that is a decision, not an omission** (ask A4, raised from those five
feeds). A third element on an `rss-feeds.json` row would key a credential-like setting to a URL, and a feed's
URL is the one part of it that changes — the same argument that refused per-feed tuning at A64, and it would put
two kinds of fact in one file. What the engine offers instead is the fact that decides the question: a feed that
has not returned a **body** in `feed_body_stale_days` is named in the run, in `health.json → corpus.bodyStale`
and in `--corpus-status`. That is the evidence for retiring a source, or for carrying it knowingly — a green
`failing: []` has never meant more than "the exchange answered".

### The languages a site publishes

`site.json → languages` is not a display preference; it is what the pipeline is allowed to produce.
It decides:

- **which languages exist in the payload.** A reader-facing text carries one field per published
  language (plus the engine's own working-language field, English, which the archive and the event
  resolution compare — even on a site that publishes no English).
- **what the translator is asked for.** One LLM call per chunk answers for every published language
  at once; the answer shape, the count in its wording and the languages it names are built from this
  list. A site publishing `en` alone runs **no translation stage at all**: no ask, no cache read,
  no batch counter, no foreign-language field.
- **which term lists are read**: `prompts.json → translation.<lang>_glossary`, one per target
  language. A language the site publishes but names no terms for is reported, not left silent.
- **what counts as a real translation.** The batch validator rejects a line that copies the source or
  is written in a script no language of this site's is written in. Which scripts those are comes from
  the site's own languages, so a site publishing Russian has its Cyrillic accepted and its stray
  CJK rejected, while a Hebrew site is protected exactly as it always was.

`language_names` is optional and only tells the model what to call a language ("Russian", not "ru");
an unnamed code reaches the model as itself.

`python tools/check-languages.py` pins all of the above by pointing the engine at throwaway
`site.json` files and watching what it does — including that an English-only site makes **zero** LLM
calls in the translation stages, which is the measurable half of PLAN.md milestone M0 0-4.

### What a tracker is: a process with stages, or a facet without

A `categories.json` row may say `"frame": "facet"`. Absent means `process` — the shape every tracker
had before frames existed — and the difference is not cosmetic:

| `process` (the default) | `facet` |
|---|---|
| publishes a ladder (`phases`, from the category, else the engine's generic one) and a rung inside it | publishes `phases: []` and `phaseIndex: null` |
| is asked which stage the week reached | is not asked; an answer naming it is refused and counted in `phases.rejected` |
| can report a stage change | cannot |
| is told its rung in the narrative ask (`{STAGE_LINE}`) | is told it has no rungs, so the model cannot describe stages that do not exist |

A facet that declares `phases` is told, at load, that its stages are ignored; a `frame` that is
neither word is reported and treated as `process`.

### One development, two facets: `also_in` and `sharedWith`

An event may carry `also_in`: up to two *other* published subjects it can be read from. Each solution
carries `sharedWith` — the same fact from the other side, `[{id, count}…]`, three at most, ordered by
amount shared and then by id so the page does not reshuffle between runs.

Membership stays single. The row lives in one tracker's `events` and gets one `solutionId`, so
`keyMetric`, `initiativeCount`, `signalCounts` and `sourceMix` keep meaning "these rows, counted
once". `also_in` is a pointer, and it is rendered as one: a chip beside a row in the archive naming
the other facet, and one line above the archive saying how many of its rows another facet reads too.

Which subjects qualify is decided by the same keyword prior the classifier is handed, not by the
model, and the threshold is measured rather than guessed (on this site's archive):

- a second subject needs **two of its own distinct terms** in the row's text, **or one term of three
  words or more** — 11 of 123 sampled rows qualified, and every sample read correctly;
- allowing a **single short term** put 63 of 123 rows in a second subject, most of them wrong.

So `CROSS_LIST_MIN_TERMS = 2`, `CROSS_LIST_PHRASE_WORDS = 3` and `CROSS_LIST_MAX = 2` are constants
for now; `pt calibrate` is the plan for making them configuration.

`python tools/check-frames.py` (62 checks) pins all of it against the engine — including that
cross-listing changes no number a reader sees, and that a tracker which already had a published
history still gets its `frame` from `categories.json` rather than from the payload of an older run.

### The numbers a site can turn (`tuning`)

Every measurement decision the engine makes is a number, and a site about a subject with 300 reports
a week is not served by the same similarity cut as one about a subject with 20. An optional
`"tuning"` object in `site.json` sets them; leave it out (or leave a key out) and the default below
is used. Every default is the value measured on this deployment, and `site.example.json` lists all of
them.

| `site.json → tuning` key | default | range | turning it up does |
|---|---|---|---|
| `archive_max_passes` | `4` | 1…10 | the merge keeps looking for pairs, one pass at a time |
| `archive_chain_floor` | `0.6` | 0…1 | a row must resemble every member of a group, not just its combined wording, before it joins — 0 allows folding through a bridging headline |
| `archive_retention_days` | `45` | 7…365 | how long an event row stays in the pipeline's memory. `--daily` fetches a window; before this knob the window *was* the archive, and the published history lost everything older than it every night |
| `archive_publish_rows` | `200` | 20…2000 | how many newest rows per tracker are published to `events/<id>.json` and rendered on `/s/<id>`. The file carries the true total beside them and the page says "newest N of M" — a capped list that reads as the whole subject is a lie by layout |
| `archive_gate_sim` | `0.4` | 0.05…1 | how far below `archive_sim_threshold` a pair may go and still fold, once `archive_gate_words` is turned on |
| `archive_gate_words` | `0` (off) | 0…12 | shared words that are **not** this tracker's own vocabulary needed for that lower tier. Turned on for this site's archive it folds 31 of 427 published rows, and reading those folds: five are re-phrasings of one attack, three are a statement *about* an event merged into the event, or one state's statement merged into another's. The archive stores who reported an event, not who did it, so words alone cannot separate them — which is why the default is off. See `tools/check-archive-dedupe.py`. |
| `archive_sim_threshold` | `0.55` | 0.05…1.0 | rows merge into one development more easily — and a false merge deletes an event |
| `paraphrase_sim` | `0.45` | 0.3…0.9 | how alike two headlines' character sequences must be for a retelling of one development to fold when the token rule says no. Measured on the live archive (2026-12-17, 17913 within-tracker pairs): same-story retellings score 0.47–0.64, different stories 0.10, unrelated pairs p99=0.29 — the default sits in that gap, and a shared proper-noun token guards the archive path. Lower merges more easily, and a false merge deletes an event. Word-divergent paraphrases (the G20-remarks type, ~0.21) sit inside the unrelated distribution; catching those needs embeddings or an LLM pass, not a lower bar |
| `llm_paraphrase_fold` | `0` (off) | 0…1 | W7: `1` turns on the LLM-confirmed pass that folds the word-divergent retellings `paraphrase_sim` cannot reach — asks the model once per candidate group (events inside 72 h sharing 2+ rare entities) whether they are one discrete event, and folds only a confident yes. **Off by default on purpose:** the fold deletes rows, so it wakes up only after `tools/measure-paraphrase-fold.py` measures the false-merge rate against the live archive and it comes back clean. Mixed reporting+opinion groups are reactions, not retellings, and stay put |
| `archive_window_hours` | `192` | 1…1440 | rows further apart in time can still be recognised as one development |
| `articles_per_feed` | `8` | 1…50 | more rows arrive from each feed |
| `corpus_retention_days` | `30` | 7…365 | how long a fetched item stays in the shared corpus, which is how far back a feed that **stops answering** can still be recovered from. It is not the site's history (that is `archive_retention_days`) — it is the safety net under a fetch |
| `cross_list_max` | `2` | 1…6 | one event may name more facets it can be read from |
| `cross_list_min_terms` | `2` | 1…8 | an event is read from another facet on fewer matching terms — measured, 1 would cross-list half a corpus |
| `cross_list_phrase_words` | `3` | 2…8 | a shorter phrase from another facet is enough to cross-list |
| `daily_window_days` | `7` | 1…30 | a daily run reads further back |
| `endpoint_wait_minutes` | `8` | 0…180 | how long a site waits its turn at the AI endpoint before it stops the run rather than starting a second model pass beside another site. Keep it **below the timeout of your shortest service unit**: if the unit kills the run at 15 min and the queue waits 20, the queue's patience is replaced by a kill and nobody is told which happened. `0` means "do not queue": a busy endpoint stops the run immediately |
| `fast_window_hours` | `6` | 1…72 | a fast run reads further back |
| `feed_body_stale_days` | `14` | 1…365 | how old a feed's last **body** may get before the run names it. This is the content question the feed column cannot ask: a `304` refreshes the exchange and proves nothing arrived. Lower it to hear about a blocked feed sooner; raise it for a site that reads slow-moving sources on purpose |
| `milestone_shared_entities` | `3` | 1…12 | fewer shared actors are needed to call two turning points the same event |
| `milestone_sim_threshold` | `0.2` | 0.01…1.0 | milestones merge on less shared wording |
| `milestone_window_hours` | `36` | 1…336 | a turning point re-proposed later is still recognised as the same one |
| `recent_events_inline` | `40` | 1…200 | more of the activity feed travels inside data.json instead of being fetched per tracker |
| `seen_days` | `30` | 1…180 | an article key is remembered longer before it may be fetched again |
| `shared_facets_listed` | `3` | 1…10 | a tracker's page names more of the facets it shares rows with |
| `stale_after_hours` | `26` | 2…168 | the site waits longer before telling a reader it is out of date |
| `translation_cache_max` | `8000` | 100…100000 | more past translation decisions are kept between runs |

Three rules, pinned by `python tools/check-tuning.py`:

- **A knob is wired, not read into a variable.** The checker runs the engine's own functions and
  proves that raising `archive_window_hours` folds a pair the default keeps two rows apart, that
  lowering `recent_events_inline` ships fewer rows, and that `cross_list_min_terms: 1` cross-lists an
  event that the default refuses to. (It also looks for the trap that made two of these knobs inert
  while they were being written: a default *argument* — `def f(threshold=ARCHIVE_SIM_THRESHOLD)` —
  is bound at import, so a site could set the constant and the function would keep working to the
  old one.)
- **A typo is reported, not obeyed.** An unknown key, a value of the wrong kind, a boolean in place
  of a number, and a value outside the range where it means anything are each printed and left at the
  default. Silence there would mean a config file quietly changing what counts as one development.
- **The table, the constants and the example cannot drift.** The checker asserts that every
  documented default equals the value the engine actually starts with, and that
  `site.example.json` shows every knob at that default.

Choosing these numbers from a corpus rather than from one deployment's measurements is
`pt calibrate` (deferred). Until then they are at least visible and settable.

## The translation ask, and the two lists behind it

`prompts.json → translation` holds the whole ask, assembled by the mechanism out of four parts:
`system` (who the model is told to be), `rules` (how a translated sentence must read, including the
literal calques this site forbids), `he_glossary` / `ar_glossary` (the terms the site insists on,
term by term), and an optional `user` that replaces the assembled ask outright. The engine ships a
fallback that keeps the style rules and **no** term list, because the engine has no vocabulary.

That distinction is measured, not assumed. `python tools/ab-translate.py` runs a reassembly of this
prompt over 25 published lines — lines chosen because they tempt the forbidden forms, and real
reporting — and reports per variant: parse rate, per-line completeness in both scripts, how many
forbidden forms came back, how often the term list was obeyed, and how long each chunk took. It
re-sends a second identical variant as a control, which is how we know the ask is deterministic on
this endpoint. Measured on 2026-12-01: the configured ask and its control returned 0 forbidden
calques and identical output; the engine fallback returned 4 (`רטוריקה`, `חיכוך`, `استقطاب`,
`احتكاك`); and a variant that moved the ban list into the term lists instead of the rules returned
0 — so *whether* the site lists its bans matters, *where* it lists them does not.

`vocabulary.json → calque_repairs` is the enforcement half of the same decision: it rewrites the
forbidden term in published text, and on load it drops cache entries that still carry it, so an old
answer cannot survive a new decision. Only terms with a known better word are in that list — a prose
ban in `rules` with no replacement deliberately does not evict, because it would evict, be
retranslated into the same word, and churn forever. `check-vocabulary.py` reports which forbidden
terms have a repair pair and which rely on the model alone.

### The translation cache is a decision log (`pt translations`)

`.state/translation-cache.json` remembers how a line was rendered, and it outlives every edit to the ask.
Because the payload carries a translation's **output** but never its **input**, an entry cannot be re-derived
from what the site publishes — so each entry carries a fingerprint of the ask that produced it
(`TRANSLATION_CONTRACT` plus that language's `system`, `rules`, `<lang>_glossary`, and the `calque_repairs`
terms). `health.json → translation` publishes `cacheEntries`, `cacheStaleConfig`, `cacheUnlabelled` and
`translationContract`.

Nothing is evicted automatically. Rewording one sentence of the ask must not silently re-word a whole site:
that is a larger editorial change than the one the operator asked for, and it costs an hour of model time to
do it. The operator asks, and the unit of repair is the term:

```bash
pt translations                          # how many decisions, and how many predate the current ask
pt translations --term "מستوطنות"         # what would change; removes nothing
pt translations --term "מטבע"            # a term in Hebrew, if that is where the word appears
pt translations --term "مستوطنات" --drop  # the same word in Arabic, asked in Arabic
pt translations --stale-config --drop    # every decision made under an ask this site no longer has
pt translations --unlabelled             # the decisions written before entries carried a label at all
pt translations --json                   # the same answer as one object, for a script or the panel
```

Two honest edges, both asserted by `tools/check-translation-cache.py`. `--term` is matched against what a
reader was shown, not against the English line it came from — that is all the cache holds, so a term has to be
asked in the language it appeared in. And a decision written before entries carried a label counts as
`cacheUnlabelled`, rules unknown, while still being served: reporting uncertainty must not cost a site its
memory. Those entries are neither current nor superseded, so they get their own selection (`--unlabelled`)
rather than being swept up by `--stale-config` — on the day the label shipped, 4448 of 4486 live decisions
fell in that class, and there was no way to name them.

## The shared corpus (`corpus/articles.sqlite`)

RSS answers with roughly a week of items, so a fetch that failed is gone for good: audit 34 measured 276 rows of a site's published history deleted by one nightly run that published exactly what a 7-day window happened to return. The corpus is the safety net under the fetch — one SQLite file **per engine checkout**, shared by every site in it.

```
corpus/articles.sqlite
  articles   one row per item as it arrived: feed url, publisher, title, snippet, published, fetched_at
  feeds      one row per feed url: the ETag / Last-Modified the host gave us, when we last asked,
             what status it answered, and how many failures that is in a row
```

Three behaviours follow, and each is asserted by `tools/check-corpus.py`:

- **A second ask is a question, not a download.** The stored `ETag` goes out as `If-None-Match`; a host that has nothing new answers `304`, which is **not** recorded as a feed failure and does not grow the corpus. This is what makes several sites reading the same wire without a 429 epidemic possible — the second site pays a few hundred bytes.
- **A feed that goes quiet is not amnesia.** A feed that answers with nothing — an error, an empty document, a `304` — gets back the items it gave earlier, within `corpus_retention_days`. They re-enter as ordinary articles, so they pass the same age, title-hygiene and dedupe filters as a live fetch, and the site's own seen-store decides whether they were already judged. The run says where they came from: `corpus: 3 item(s) recovered for 1 feed(s) that gave nothing this run`. Recovery is bounded by the run's own window — a fast run gets back the hours it reads, a daily run the days it reads — because the alternative is old news arriving as if it were new.
- **A brand-new site in an existing checkout does not start from zero.** If a feed it wants is already in the corpus, its first run gets those items back. Otherwise its history still starts today — nothing here reaches further back than the oldest item any feed ever gave.
- **A `304` is not a feed failure, and it is not content either.** Each corpus row keeps two stamps: `last_fetch` (the last exchange, which a `304` refreshes) and `last_body` (the last answer that carried a body). Measured on a real deployment on 2026-12-07 against all 72 of its feeds: five return 403/406 to every fetch identity the pipeline can send — the predecessor's name, the site-derived string, a desktop browser string — and because the corpus holds their validators, every later run is answered `304`, so `feeds.failing` printed `[]` over a body last read weeks ago. A run now prints an overdue feed (`⚠ The Guardian: no body from this feed for 26 days …`), `health.json → corpus.bodyStale` names every one with its age, and `corpus-status` shows both stamps per feed. A row written before the body column exists falls back to the last item that feed stored, and says so (`from: item`) rather than reporting a healthy feed as overdue.

**What is shared is raw text. Judgements are not.** Categories, keyword priors, vocabulary, signal levels, milestones and the translation cache stay per site: the same item can be on-topic for one tracker and off-topic for another, and no site's opinion is inherited by a neighbour. The KV keys are unchanged and still not namespaced by site, so each site keeps its own namespace.

```bash
python ai-analyze-prod.py --corpus-status     # what it holds, and what each feed last did
PT_CORPUS=off      python ai-analyze-prod.py --fast --skip-upload   # no corpus this run
PT_CORPUS=/path/to/articles.sqlite …                                # or point it elsewhere
```

An unwritable or missing corpus path is **reported and survived**: the run continues and prints that it keeps no memory, and `health.json → warnings` says so too. A safety net that crashes the run it is supposed to protect would be worse than none.

`health.json → corpus.error` is the field to watch, because a corpus can be **half** working and look
fine: the first deployment run of this feature reported no warning at all until that field named
`articles table: bad parameter or other API misuse` — twelve fetch threads on one sqlite3 connection,
501 store calls, 433 rows in the table, and the engine's own counters claiming more rows than the file
held. It is fixed (one connection, one lock), and `tools/check-corpus.py` section E now drives the
real fetch loop and a twelve-thread write and compares the engine's counters with the file on disk.

## More than one site in one checkout

A site is a **directory of config plus its own memory**, and `PT_SITE_DIR` says which directory a
process is working on. `pt` sets it for you:

```bash
python pt.py wizard --slug quiet-ledger --answers answers.json --yes   # subject → measured site
python pt.py new quiet-ledger --name "Quiet Ledger" --tagline "what moved" \
       --languages en --base-url https://quiet-ledger.example --feeds candidates.json
python pt.py run   --site quiet-ledger --fast --skip-upload --fetch-only   # no model needed
python pt.py build --site quiet-ledger && python pt.py serve --site quiet-ledger --port 8770
python pt.py sites                                                          # both sites, separate state
```

| moves into `sites/<slug>/` | stays at the checkout root |
|---|---|
| the config files, and a `.env` of its own (shared endpoint, **own** KV namespace id) | the engine: pipeline, `pt`, `tools/`, `functions/`, the frontend template |
| `.state/`, `.locks/`, `staging/`, `app/data.json` | this deployment's own memory |
| `public/` — the deploy tree `pt build` writes (gitignored) | the KV key names, which are **not** namespaced by site |

### Several sites, one AI endpoint: the queue

A site's own lock stops *that site* racing itself. It says nothing about a neighbour, and one
llama.cpp server is one GPU: two sites classifying at once do not fail, they both go three times
slower and then one is killed by its service timeout mid-publish. So the stages that ask the model a
question take a second lock, keyed by the **host** (`http://h:8080` and `http://h:8080/v1` are one
machine) and stored in the engine checkout rather than in the site directory:

```
.locks/ai-endpoint-<hash of host>.lock     who holds it, which site, which mode, which stage,
                                           when it started, and its last heartbeat
```

What that buys, in the words the run prints:

```
⏳ the AI endpoint is busy — held by quiet-ledger (pid 4112, daily, stage translating,
   4m12s in). Waiting up to 8 min rather than crowding in.
🔒 AI endpoint ours after waiting 2m15s (last held by quiet-ledger)
⛔ stopped: the AI endpoint stayed busy for 8m00s (held by quiet-ledger, stage translating)
```

A run that stops because of the queue **publishes nothing**: the page keeps the previous payload,
`health.json` says `stopped`, `published: false` and `stillPublishedAt`, and the fetched items are
left in the corpus and unmarked in the seen-store so the next run asks for them again and is answered
from the corpus. Refusing to publish is the honest option; two sites crowding one model is how a
"quiet news day" gets published by accident.

Fetches are **not** covered by the queue — they touch no model, and serialising them would make every
site wait for the slowest publisher. `--fetch-only` makes no model call and does not join the queue.
`pt doctor` prints who wants the same machine and who holds it now; `--status` does too. In a checkout
holding several sites, doctor refuses to guess which site to doctor and answers the endpoint question
anyway — which sites want the same model, and who is at it now, are facts about the checkout.

**What a run leaves on disk.** `<site>/app/health.json`, the run report beside the payload. Every run
writes one: a run that published, a run told to skip the upload, a run that stopped at the queue, and a
run whose feeds answered nothing (`foundNothing: true`, `published: false`, `stillPublishedAt` naming what
is still serving). It is gitignored, and `pt build` refuses to copy it into a deploy tree — in production
`/health.json` is the Function's route, and a static copy next to it would be a second, quieter source of
truth. `pt serve` hands the file to the preview server, which is how a site that has never been published
can still say what its first run did. In that preview, `/sitemap.xml`, `/s/*` and `/events/*` answer 501
with the Function that owns them and the local way to render them, and a path that does not exist is a 404
naming the tree it searched — the preview is not allowed to look fine when it is not.

The queue lives at `.locks/ai-endpoint-<hash of host>.lock` — **with the checkout**, because the site
is the thing with a service-unit timeout. That is right for several sites in one checkout, and wrong
for one machine holding more than one checkout, which is the normal shape once a site repository
carries its own pinned copy of the engine: two checkouts, two `.locks`, two queues, one model. Nothing
fails; the model passes interleave, and a run can still be killed by its own timeout for a reason no
log names. So:

```bash
# one directory per MACHINE, set in every checkout on it, and the two checkouts queue as one
PT_ENDPOINT_LOCK_DIR=/home/you/.papertrail/endpoint-queue
```

`PT_ENDPOINT_LOCK_DIR` is the operator's instruction; `PT_ENDPOINT_HINT_DIR` (default
`~/.papertrail/endpoint-holders`) is where each run leaves a breadcrumb naming its checkout while it
holds the endpoint. The breadcrumb exists because a shared queue cannot be assumed: a site repository
whose engine predates the key will not take part, and silence about that is worse than a warning. So a
run reads the breadcrumbs and says, out loud and in `health.json → warnings`, either

- *"N other checkout(s) … queue directory X, so these checkouts are taking turns: <site> in <dir>"*, or
- *"… each queue in its own .locks, so they are **not** taking turns … set PT_ENDPOINT_LOCK_DIR on every
  checkout"*.

A breadcrumb whose process has exited is litter, not a neighbour: the engine asks the OS for the
process's **exit code**, because on Windows `OpenProcess` succeeds for a process that already exited
while someone still holds a handle to it — which is exactly what `subprocess.Popen` does. Measured: a
child that had been waited on still answered "alive".

`PT_ENDPOINT_LOCK=off` switches the queue off, and health then says it is off.

The arithmetic for *this* deployment, so the advice above can be checked rather than trusted: the fast
unit has a 15-minute timeout and a fast run takes about 1–2 minutes here (measured 51 s on 72 feeds),
so 8 minutes of waiting leaves several minutes of headroom before the unit would kill the run instead
of the queue stopping it politely.

`pt wizard` is the front door when the operator has a subject and no feed list. It drafts `site.json`,
`rss-feeds.json` and a `categories.json` whose trackers were proposed from the headlines the chosen
sources published, writes the site's own `.env`, and stops short of publishing. It reads the
checkout's `.env` first and the site's after — an endpoint may be shared, a KV namespace may not be —
and it reads either one with or without `python-dotenv` installed.

**What it searches with.** `PT_SEARCH_URL` in `.env` (or `--search-url` for one run) is a metasearch
endpoint that answers JSON with `{query}` in the URL — the shape a self-hosted SearXNG answers with
`format=json`. It needs no vendor key, and it is the only place the wizard sends the subject. A
`websearch` wrapper on PATH is the fallback, and it loses to a configured endpoint on purpose: a
configured endpoint is an instruction, a binary on PATH is an accident of installation. With neither, the
wizard says it looked for both and asks you to name publishers; the query feeds built from the subject's
words are added either way. Results are filtered by class — sharing link, social profile, video host,
encyclopedia, forum, document-not-a-page — with the counts printed, because the first real answer
measured here was 17 results of which 8 were WhatsApp/Meta/Wikipedia links and PDFs and 6 were trade
publishers. One page per site is kept for discovery; a result that is already a feed is kept as itself,
which is how a second language edition of a publisher survives.

Two things follow, and neither is enforced in code:

- **one KV namespace per site.** The keys (`data.json`, `events/<id>.json`, `health.json`) carry no
  site prefix, so two sites in one namespace overwrite each other's history. `pt new` writes the
  namespace field empty and comments why.
- **one AI endpoint, several sites: queued, not scheduled.** The endpoint queue (`.locks/ai-endpoint-
  <hash of host>.lock`, keyed by host) lets one site ask the model at a time, and a run whose
  `endpoint_wait_minutes` budget runs out stops without publishing. Nothing decides *when* sites start,
  so two timers overlapping by more than the budget still produce a stopped run. Staggering is the beta
  answer; the queue is what makes an overlap survivable rather than a killed service unit.

What a scaffolded site gets, and what stays the operator's job: `pt new` probes the candidate feeds
with the pipeline's own fetcher and refuses to create a site whose feeds give nothing, writes
`START-HERE.md`, a placeholder `categories.json`, `rss-feeds.json`, `site.json`, a `.env`, and copies
the engine's `.example` files next to them. It does not invent a subject: the trackers, the terms in
`prompts.json` and the exclusions in `vocabulary.json` are editorial work.

## The two running copies

`prompts.json`, the feed list, the source profiles and the rest exist **on the laptop and on the
update server**, and since neither is in git they do not sync on their own.

```bash
# laptop -> server (checks every file parses on both ends before and after copying)
./sync-local-config.sh <user>@<ai-server>
```

After a `git pull` on the server, files that were removed from tracking are deleted from the
working tree — restore them from the local copy first (the operator keeps theirs in
`~/peace-paths-local/`, and the laptop's copy lives in `local-config/`).

## Asking the engine what it reads, and changing what it reads

The engine answers questions about its own settings. It is the only thing allowed to say what a field
means, because it is the only thing that reads them:

```bash
python ai-analyze-prod.py --settings            # prints what this site is, and every number in force
python ai-analyze-prod.py --settings --settings-out report.json
pt settings --site <slug>                       # the same answer, from the front door
```

`pt settings` adds nothing to that answer and reformats none of it: it points the engine at the right
site directory and shows what the engine said. In `--json` the notice about which directory was read
goes to stderr so stdout stays parseable.

The report carries: the engine version, the path of the `site.json` it read (or where it would have
read one), the identity as parsed, the raw keys, any key nothing reads, every knob in `TUNABLES` with
its default, its accepted range, its effective value and whether this site set it, the engine's own
`⚠` sentences about values it cannot use, environment variables this engine has never heard of, the
last run's report, and where a site's payload/state/locks/corpus live. A report is a question, not a
run: it creates no `staging/`, `.locks/` or `.state/` in a site directory.

A site file may declare `schema_version` (`pt new` writes it). It is **read**, not decorative: a number
this engine does not know is reported as what it is — a file written by a newer tool, being read by an
older pinned copy of the engine, possibly holding keys that copy cannot see. A file with no version key
is read exactly as it always was, with no complaint.

`admin/`'s **General** page is built entirely out of that report plus the update server's unit files.
It holds no field list, no knob list and no range of its own — the engine's `SITE_FIELDS` table names
the identity fields and says which code reads each one, and `TUNABLES` supplies every number. The page
covers what the old "Auto-Update" tab only pictured: that tab's endpoint answered a hardcoded "off",
its interval boxes were read by nothing, and its "Deploy live" toggle had not been true since the
updates moved to the AI server. What the engine ships is the report and the endpoints; the panel that
renders them belongs to a site, and a generic one is PLAN M6.

**Writing settings.** The proposal is handed to the engine in a throwaway site directory first. If the
engine reports anything it cannot use, the write is refused and the file on disk is untouched; the
refusal quotes the engine's sentence (for example `⚠ tuning archive_retention_days = 2 is outside
7..365 — keeping 45`). A write that is allowed backs the old file up as `site.json.bak` and replaces it
atomically. `force` will write a file with keys nothing reads, and answers with which keys those are.

**Writing the schedule.** Timers are not stored by this project; they are systemd user units on the
machine that runs the updates. The panel reads the unit text and `systemctl --user show`, edits only
`OnCalendar` (all of them), `RandomizedDelaySec`, `AccuracySec`, `WakeSec` and `Persistent` inside the
`[Timer]` section, and refuses a proposal that would change any other line — an operator's comment or
`Description` survives. Expressions are validated by `systemd-analyze calendar` **on that server**
before any file is touched; then the unit is backed up there, written, `daemon-reload`ed and
restarted, and the change is confirmed by asking systemd for the timer's next elapse. If the timer is
not active with a next elapse, the backup is put back and restarted, and the answer says so.

**Settings do not travel by git.** A deployment gitignores its own `site.json`, so saving on the laptop
changes the laptop only. The panel compares the local file with the one on the update server (a sha1
over SSH, not a commit) and says which is which; "send to the update server" copies just that file and
checks it parses there. `./sync-local-config.sh` remains the way to move all of the local config.

`tools/check-admin.py` measures all of the above: the tab bar and the panel/tab/loader maps as four
lists that must agree, the page's knob groups against the engine's table, the unit-file surgery
against the deployment's real unit text, `systemctl show` parsing in the order systemd really sends
it, the arithmetic of the advice lines, the whole schedule write against a **fake update server** that
can be made to come back dead, and the paths the page fetches against the routes the preview serves.

## Where a value can come from, and which one wins

Three places can hold the same variable, in this precedence order:

1. `.env` next to `ai-analyze-prod.py` — read with `load_dotenv(override=True)`, so it **beats the
   shell and the Windows user environment**. If it is missing, the loader also looks in the script's
   parent directory once.
2. The process or user environment (`LLAMA_CPP_URL` and `AI_MODEL` are set at Windows *User* scope on
   the operator's laptop, which is why a checkout with no `.env` still finds an AI server).
3. The code's own defaults — which are deliberately unusable-but-honest: `http://localhost:8080`, an
   empty model (the server is then asked), and an empty KV namespace id (publishing is refused).

A stale value in the user environment is invisible while `.env` exists, and takes over the moment
`.env` is removed. Check both when a run talks to an unexpected model or server.

`PT_DOTENV` is the switch that makes "which file did this run read?" answerable, because the order
above cannot otherwise be broken: `PT_DOTENV=off` reads only the environment, `PT_DOTENV=/path/.env`
reads that file, and a run **prints which it read** — including the case where the named file does not
exist, which it refuses to resolve by quietly reading this checkout's instead. The offline battery runs
every engine child with `PT_DOTENV=off`, and so must any automation that wants a result that survives
someone editing `.env`. Measured, in the battery itself: two children of one check reading two
different configs queued in two different folders, and the check passed off a coincidence.

**A key the engine has never heard of is reported, not ignored.** A site repository carries a pinned
copy of the engine, so the copy in front of an operator can be older than the tool that configured it.
Measured on two real checkouts: `PT_ENDPOINT_LOCK_DIR` was written into the `.env` of a site pinned at
engine v0.8.0, which has no such knob — both sites printed "🔒 AI endpoint queued", both believed they
were queueing, and each queued in its own `.locks`. The pin is correct and the instruction is correct,
so the silence is the defect: 3.14.0+ scans its own source and the CLI beside it for the `PT_`/`PP_`
names it reads and prints

```
⚠ 1 environment variable(s) this engine does not read: PT_ENDPOINT_LOCK_DIR — this checkout is engine
3.13.0-…. If a setup tool wrote them, this copy is older than that tool: check ENGINE.lock and bump the pin.
```

— in the run log, in `pt doctor`, and in `health.json → environment.unread` plus `warnings`. The scan
is used rather than a hand-written list because a hand-written list drifts from the code, and a
drifting list produces this same failure one release later. An *old* copy still cannot be made honest
after the fact; `tools/papertrail-vendor.py` now names the unread keys when it makes or bumps a pin,
and writes them into `START-HERE.md`.
