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

### Which directory a site is (`PT_SITE_DIR`)

The engine's code stays where it is installed. A **site is a directory of its own**, and
`PT_SITE_DIR=<path>` points one process at it — that is how one checkout runs more than one site.

| moves with the site | stays with the engine |
|---|---|
| the eight config files above, plus a `.env` of its own | `ai-analyze-prod.py`, `pt.py`, `tools/`, the frontend template, `functions/` |
| `.state/` (seen store, translation cache), `.locks/`, `staging/` | the model endpoint (`LLAMA_CPP_URL`), which is usually shared |
| `app/data.json` (its memory), `public/` (its deploy tree) | the KV **key names** (`data.json`, `events/<id>.json`, `health.json`) |

Unset, `PT_SITE_DIR` changes nothing: the site is the folder the pipeline script lives in, which is
how every deployment of this engine has always run. Two consequences are not enforced in code, so
they are stated here:

- **KV keys are not namespaced by site.** Two sites writing one namespace overwrite each other's
  history. Each site names its own namespace id in its own `.env`; `pt new` leaves the field empty
  and says why in a comment.
- **The endpoint is shared and nothing schedules it.** The lock lives inside the site directory, so it
  protects a site from itself and not from its neighbours. Stagger the timers.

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
