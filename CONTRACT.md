# The contract between the engine and a site

The engine and a site are not separated by folders — folders drift. They are separated by three
agreements. Anything the engine may not assume is on this page; anything a site may not rely on is
here too.

```
   SITE (a repo of config)                    ENGINE (papertrail)
   site.json  categories.json  feeds    ──►   fetch → classify → resolve → narrate → publish
   prompts.json  vocabulary.json  …            │
                                              ▼
                                      data.json + events/<id>.json + health.json   ──►  KV
                                              │
                                              ▼
                                   functions/ + app/  (the page a reader opens)
```

## 1. Config in — what a site provides

Every file below is local config: **never committed** by a site repo, and shipped by the engine as a
tested `.example` twin. The battery runs against the examples, so an example that stops satisfying
the contracts fails CI-like checks in the engine repo.

| file | what it decides | engine reads it in |
|---|---|---|
| `site.json` | who the site is (`slug`, `name`, `tagline`, `base_url`), which `languages` it publishes and in what order, `default_language`, and every behaviour knob under `tuning` | `load_site()` |
| `categories.json` | the trackers: ids, names, descriptions, keywords, stage ladders, `frame: process\|facet` | `load_categories()` |
| `rss-feeds.json` | which feeds to read, and **which publisher** each feed belongs to (a feed name is not a publisher) | `load_rss_feeds()` |
| `prompts.json` | the site's words for the model: classifier ask, narrative ask, translation system/rules and per-language term lists | `load_prompts()` |
| `vocabulary.json` | the site's language hygiene, including `calque_repairs` (a term the site forbids **and** its better word) | `load_vocabulary()` |
| `source-profiles.json` | each publisher's lean, so `sourceMix` can say what a tracker's coverage leans toward | `load_source_profiles()` |
| `stakeholders.json`, `taxonomy.json` | actor groups; what kinds of change this subject counts | `load_stakeholders()`, `load_taxonomy()` |
| `.env` | endpoints and secrets: `LLAMA_CPP_URL`, `AI_MODEL`, `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_KV_NAMESPACE_ID` | `load_env()` |

**Hard rule: none of this belongs in the engine repo.** No model names, no KV namespace ids, no LAN
addresses, no feed lists, no subject lists, no editorial policy in git — the engine ships mocks.

**Precedence, and one missing library.** A checkout can hold more than one site, so the checkout's
`.env` is read first and the site directory's last: the KV namespace and the Pages project are
per-site, the AI endpoint is shared. And the engine may not assume `python-dotenv` exists — when it is
absent the engine parses the file itself and prints how many values it read, rather than quietly
running on built-in defaults next to a file it never opened.

**Who writes a new site's config.** `pt wizard` drafts `site.json` and `rss-feeds.json` from what it
measured, and a `categories.json` whose trackers were proposed from the headlines the chosen sources
published. It does not draft `prompts.json`, `vocabulary.json` or the Cloudflare half: subject,
editorial policy, wording and publishing are the operator's, and a missing required answer stops the
run instead of being guessed.

### Which directory a site is (`PT_SITE_DIR`)

The engine's code stays where it is installed. A **site is a directory of its own**, and
`PT_SITE_DIR=<path>` points one process at it — that is how one checkout runs more than one site.

| moves with the site | stays with the engine |
|---|---|
| the eight config files above, plus a `.env` of its own | `ai-analyze-prod.py`, `pt.py`, `tools/`, the frontend template, `functions/` |
| `.state/` (seen store, translation cache), `.locks/`, `staging/` | the model endpoint (`LLAMA_CPP_URL`), which is usually shared |
| `app/data.json` (its memory), `public/` (its deploy tree) | the KV **key names** (`data.json`, `events/<id>.json`, `health.json`) |
| its `.state/` seen-store, verdicts, categories and translation cache | the corpus (`corpus/articles.sqlite`), which is shared by every site in the checkout |

Unset, `PT_SITE_DIR` changes nothing: the site is the folder the pipeline script lives in, which is
how every deployment of this engine has always run. Two consequences are not enforced in code, so
they are stated here:

- **KV keys are not namespaced by site.** Two sites writing one namespace overwrite each other's
  history. Each site names its own namespace id in its own `.env`; `pt new` leaves the field empty
  and says why in a comment.
- **The endpoint is shared, and the engine queues it.** A site's own lock protects it from itself; a
  second lock, keyed by the endpoint's host and kept in the engine checkout, makes the stages that
  ask the model take turns. A site whose wait budget runs out stops before publishing rather than
  starting a second model pass beside a neighbour. The queue is per checkout: two checkouts on one
  machine do not share it. Timers should still be staggered — the queue prevents collision, it does
  not spread the load.

### health.json describes the last *run*, not the last publish

`published: true/false`, and when false: `stopped` (why), `stillPublishedAt` (the payload a reader is
still seeing) and `endpoint` (who held the model, how long this run waited, whether it gave up). A
run that stopped mid-way is a fact a reader and an operator both deserve; inferring it from the
absence of a fresh `generatedAt` is how an outage becomes invisible.

### The corpus is shared text, never shared judgement

`corpus/articles.sqlite` sits with the engine checkout: raw items as they arrived, plus each feed's validators (`ETag`, `Last-Modified`, last status, failure count). A second ask for a feed is conditional, a `304` is not a feed failure, and a feed that answers with nothing gets back what it gave within `corpus_retention_days`. What the corpus may never carry is a verdict: categories, keyword priors, vocabulary, signal levels, milestones and translations stay per site, because the same item is on-topic for one tracker and off-topic for another.
- **The work files of building a site belong to the checkout that ran the command, not to the site**
  (`.state/probe-<slug>.json`, `.state/wizard-<slug>/`): the evidence about the feeds is gathered
  before the site directory exists, and refusing to scaffold must not leave a directory behind. No run
  ever reads them; they are what the operator is shown.

## 2. Payload out — what the engine publishes

The published artefacts are a protocol. A site's frontend and Cloudflare Functions read them, so a
change here is a rename protocol, not a refactor (see `docs/invariants.md`).

| key / route | contents |
|---|---|
| `data.json` (KV) | the publish view: `meta` (site identity, from `site.json`), trackers with counts/`signalCounts`/`sourceMix`/`sharedWith`, inline recent events, `eventsFiles`, `recentEventsTotal` |
| `data.json.prev` (KV) | the last good publish — the fallback `functions/data.json.js` answers with, and says it did (`X-Papertrail-Data: snapshot`) |
| `events/<id>.json` (KV) | one tracker's history: `events` (capped by `archive_publish_rows`, carrying `shown` and the true `total`), `milestones`, `weeklyHistory` |
| `health.json` (KV) | the run's own report: counts, feed failures, narrative/phase/translation/archive stats, `staleAfterHours`, `warnings`. **Written last, always.** |
| `/s/<id>` | server-rendered history page: title, OG, canonical, `hreflang`, JSON-LD — all from payload `meta` |
| `/sitemap.xml` | built from `meta.baseUrl` and `meta.languages` |

**The header saying where the data came from.** `X-Papertrail-Data: kv | snapshot | none` is the declared
name, on every answer a payload makes. `X-Peace-Paths-Data` is the name this engine's first deployments used,
and it is sent beside the declared one only while the payload being served asks for it — `site.json →
legacy_data_header`, published as `meta.legacyDataHeader` — because "someone here still acts on the old name"
is a fact about one site and its monitors, not about the engine. A payload that predates the switch carries no
such key and keeps both names, so a Functions deploy never has to land in the same second as a pipeline
deploy. Where there is no payload to read the choice from (a 503 with nothing published), both names are sent:
a monitor on either one should see the outage. A frontend reads the declared name first and falls back to the
older one.

Publish order is fixed: **snapshot → event archives → `data.json` → `health.json`.** A page that
admits it is stale beats a blank one.

## 3. Who deploys — the part that keeps a site alive

- **A site repo owns its deployment.** Its Cloudflare Pages project is git-integrated to *its own*
  repository. The engine repo never deploys a site it does not own.
- **A git-integrated Pages project can never become Direct Upload.** Choose the layout before the
  first deploy.
- The engine arrives inside the site repo as a **pinned copy at a tag** (vendored), never as a
  runtime download and not as a submodule the deploy server might silently leave behind.
- Engine updates land in a site repo by an explicit version bump, and the site's battery must be
  green before the bump is pushed. A site that cannot run the battery is a site that will ship a
  regression it cannot see.
- A site's runtime state (`app/data.json`, `.state/`, `.locks/`) is never committed and never
  reaches a deploy tree.

## 4. What the engine may not assume

Anything not in section 1 or 2. Concretely, from measurements: the number of trackers, the language
list, the existence of stages, one subject's vocabulary, one deployment's address, one deployment's
editorial line about what counts as progress. If the engine needs a number that changes what a
reader sees, it is a `tuning` knob with a documented range and a checker that proves the knob moves
behaviour, not a constant in code.

Nor may it assume anything about the machine that was not asked: that `python-dotenv` is installed;
that a web search command exists (`websearch` is used only when it is on PATH, and the wizard runs
without it); that a feed which answers is a feed that can *feed* a run (recency inside the run window
is measured before a source is recommended); or that a source publishes in a language the site does
(the script of its sampled headlines is checked against the site's languages, and the mismatch is
reported before the site is built).
