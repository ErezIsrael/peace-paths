# papertrail

A news tracker: it reads feeds, classifies what they report against **your** subject, resolves
duplicates across publishers, writes the result in **your** languages, and publishes a page plus a
per-tracker history a crawler can index. It runs on your own AI endpoint and publishes wherever you
like — a local file, Cloudflare Pages, anything that can serve a JSON payload and a static shell.

It is not a crawler-dashboard or a chat-with-your-news tool. It answers one question well: *what has
actually happened about this subject, how far has each effort got, and who reported it?*

```
feeds ──► classify ──► cluster ──► resolve the archive ──► narrate ──► publish
                     (your categories, your prompts,        (data.json, events/<id>.json,
                      your languages, your thresholds)       health.json, /s/<id> pages)
```

## Where it came from

This engine is the machinery behind a live site that has been running daily since 2026, so its rules
are measurements rather than opinions. The defects it fixed are recorded with their numbers in
[docs/invariants.md](docs/invariants.md) — for example: an event archive that was silently replaced
by a fetch window every night (441 published rows → 151), the same development counted three times
because three outlets covered it, a "signal strength" score of 1–10 that meant nothing, and a Hebrew
translation that used a word the site had already decided was wrong.

## Quickstart

```bash
git clone <this repo> mysite && cd mysite
cp site.example.json site.json          # who the site is: name, url, languages, thresholds
cp categories.example.json categories.json   # what it tracks: subjects, keywords, stages
cp rss-feeds.example.json rss-feeds.json     # which feeds, and which publisher each belongs to
cp prompts.example.json prompts.json         # the words the model is asked in
cp .env.example .env                         # your llama.cpp endpoint (+ optional Cloudflare)
python pt.py doctor                          # what is configured, what is missing, what it will do
python pt.py check                           # the offline battery: rules the engine will not break
python ai-analyze-prod.py --fast --skip-upload   # one pass: fetch → classify → publish locally
python pt.py serve                           # open the page on http://127.0.0.1:8766
```

`--skip-upload` keeps everything local; publishing to Cloudflare is a separate, explicit step
(`docs/invariants.md` and `CONTRACT.md` describe what gets uploaded where).

Requirements: Python 3.9+, a llama.cpp-compatible OpenAI-style endpoint (`LLAMA_CPP_URL`) — or
`--fetch-only` to run the pipeline with no model at all — and Node 18+ only for the Function tests.

## What a site is

A site is **config**, and the config files are never in git: `site.json` (identity, languages,
thresholds), `categories.json` (the trackers), `rss-feeds.json`, `prompts.json`, `vocabulary.json`
(language hygiene incl. forbidden terms and their replacements), `source-profiles.json` (publisher
leans), `stakeholders.json`, `taxonomy.json`, `.env`. The engine ships an `.example` twin of each,
and those examples are **tested artefacts**: the battery runs against them, so a clone with no config
of its own still proves the engine's rules.

The seam between engine and site — config in, payload out, who deploys — is
[CONTRACT.md](CONTRACT.md). The rules the engine will not trade away, each with the measurement that
taught us, are [docs/invariants.md](docs/invariants.md).

## Reader-visible behaviour you can turn

`site.json → tuning` holds 22 knobs with documented ranges — the archive's similarity thresholds,
how many days of history are kept (`archive_retention_days`) and how many rows are published per
tracker (`archive_publish_rows`), the fetch windows, the translation cache size, when a page admits
it is stale. A bad knob name, a wrong type or an out-of-range value is reported and left at its
default, and `tools/check-tuning.py` proves that moving a knob moves *behaviour*, not a variable.

## What works today, and what does not

- **Works:** the pipeline, the archive resolution, trilingual (or single-language) output, the
  published payload and its KV fallback, server-rendered `/s/<id>` history pages with structured
  data, `health.json` reporting its own run, a wizard that turns a subject into a running local site,
  and the offline battery (12 checks) that pins the rules.
- **One template, not several:** the default frontend is the only one. `pt build` substitutes a
  site's identity, languages, footer links and shell labels from `site.json` into static HTML — so a
  crawler reads the real name without running JavaScript. Multiple visual templates are on the
  roadmap, not built.
- **Not built yet:** pip packaging, a second visual template, and a scheduler that *spreads* several
  sites across the day. What is built: the fetch corpus (shared per checkout, conditional GET,
  recovery for a feed that goes quiet) and the endpoint queue (one model, one site asking at a time).
  `pt` today is
  `wizard / new / sites / doctor / check / build / serve / run / publish --dry-run`.
- **Deliberately not supported:** publishing a payload that hides how old it is, or a page that
  counts the same development more than once. Those are invariants, not settings.

## The checks

```bash
python tools/run-checks.py          # offline: languages, frames, vocabulary, narrative contract,
                                    # signal levels, archive rules, tuning, pt, the Functions, the
                                    # wizard, a whole new site, py_compile
python tools/run-checks.py --live   # adds model-dependent evaluations against your endpoint
```

A machine missing a tool reports it: a check that could not run is a skip that names the binary,
never a pass.

### From a question, with no config written by hand

```bash
python pt.py wizard                       # asked at a keyboard
python pt.py wizard --slug my-site --answers answers.json --yes
```

Six questions, then it finds feeds, measures them, proposes trackers from what those sources actually
published, runs the first run and builds the page. The answers file has the same shape as the
questions (`subject`, `name`, `languages`, `urls`, `queries`, `keep`, `base_url`), so the same path
runs unattended — which is how `tools/check-wizard.py` proves it, offline, against a localhost
fixture world that contains the traps.

### A second site in the same checkout

```bash
cp candidates.json /tmp/candidates.json     # [["Wire", "https://…/feed.xml"], …] as rss-feeds rows
python pt.py new quiet-ledger --name "Quiet Ledger" --tagline "what moved" \
       --languages en --base-url https://quiet-ledger.example --feeds /tmp/candidates.json
python pt.py run   --site quiet-ledger --fast --skip-upload --fetch-only   # no model needed
python pt.py build --site quiet-ledger && python pt.py serve --site quiet-ledger --port 8770
python pt.py sites                                                 # both sites, separate state and locks
```

`pt run` points the pipeline at that directory with `PT_SITE_DIR`; see `CONTRACT.md` for exactly
what moves with a site and what stays with the engine.

## Known gaps, stated rather than discovered by you

- **One template.** Its identity, languages, footer links and shell labels come from `site.json`, but
  it is a single visual design. A second template is the first thing this engine needs.
- **No social-card picture, and the build will not fake one.** A built page names a card only when this
  site actually has one — `og.png` (1200x630) in the site's `app/`, or a url in `site.json → og_image` —
  and says nothing about a picture when it does not, rather than naming a file that is not there. The
  engine tracks no card image at all. When the frontend in a site directory was copied from another
  deployment, the build removes that deployment's card file instead of showing its brand on this site's
  links, and says so. Drawing your own is a human act, or your own tool: `pt build` cannot do it.
- **`X-Papertrail-Data` is declared in `CONTRACT.md` and not yet emitted.** The Functions still set
  only the header name this engine grew up with (`X-Peace-Paths-Data`), which readers already act on.
  Adding it is a measured change to a live response, not a rename.
- **The feed-fetching user-agent is still the engine's old name.** A UA decides which feeds answer;
  this one already sees 429s on some hosts, so renaming it needs its own measurement.
- **A fetch window is not a memory, and a shared corpus now catches part of what falls through it.**
  History is preserved deliberately (retention, merge, cap). `corpus/articles.sqlite` keeps every
  fetched item and each feed's validators: a feed that errors, answers empty or says `304` gets back
  what it gave within `corpus_retention_days`, and a second site asking the same wire is answered in
  a few hundred bytes instead of another 429. What it cannot do: reach an item no run ever fetched.
  While the engine is down, that item is still lost — RSS returns about a week, and nothing here
  grows the horizon a publisher offers.
- **The front door is `pt wizard`, and it measures instead of guessing.** It asks what the site is
  about, what to call it, which languages, which endpoint; it then finds the feeds the publishers you
  name advertise, adds query feeds built from the subject's own words, fetches every candidate with
  the pipeline's own fetcher, and proposes trackers from the headlines those sources printed. A
  source reaches `rss-feeds.json` only if it answered, had an item inside the 7-day window a run
  reads, and carried the subject in at least 15% of its sampled headlines — or its own name is built
  from those words. Everything it rejects is shown with the reason, including the two failures a
  newcomer cannot see for themselves: a relevance-ranked query feed whose newest item is years old,
  and a source writing in a language the site does not publish. What it refuses: scaffolding before
  any source answers, inventing subject / trackers / keywords when an answer is missing, and
  publishing — a KV namespace, a Pages project and a push stay human. `pt new` is the same
  scaffolding with the interview taken out, for an operator who already knows their feeds. Either
  way, the first run is the only backfill a new site ever gets: RSS does not reach behind the oldest
  item a feed offers.
- **Several sites on one AI endpoint take turns, and still need staggering.** The per-site lock stops a
  site racing itself; a second lock keyed by the endpoint's host stops two sites asking the model at
  the same moment. A site whose wait budget runs out (`endpoint_wait_minutes`, default 8) stops
  without publishing and says why in `health.json`, rather than publishing half a model pass. The
  queue prevents collisions; it does not spread the load across the day, so stagger the timers.
- **One payload per KV namespace.** Two sites writing one namespace overwrite each other's memory —
  the data keys are not namespaced by site. Each site gets its own namespace, named in its own `.env`;
  `pt new` leaves the field empty and says why.
- **Nothing here is packaged.** No pip/PyPI install, no CI. The battery is the test suite, and it runs
  on your machine, not ours.

## Licence

MIT — see [LICENSE](LICENSE).
