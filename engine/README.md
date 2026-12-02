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
  data, `health.json` reporting its own run, and the offline battery (10 checks) that pins the rules.
- **One template, not several:** the default frontend is the only one. `pt build` substitutes a
  site's identity, languages, footer links and shell labels from `site.json` into static HTML — so a
  crawler reads the real name without running JavaScript. Multiple visual templates are on the
  roadmap, not built.
- **Not built yet:** `pt new` (the interview that scaffolds a site and probes candidate feeds),
  pip packaging, a shared fetch corpus across sites, multi-site in one process. `pt` today is
  `sites / doctor / check / build / serve / run / publish --dry-run`.
- **Deliberately not supported:** publishing a payload that hides how old it is, or a page that
  counts the same development more than once. Those are invariants, not settings.

## The checks

```bash
python tools/run-checks.py          # offline: languages, frames, vocabulary, narrative contract,
                                    # signal levels, archive rules, tuning, pt, the Functions, py_compile
python tools/run-checks.py --live   # adds model-dependent evaluations against your endpoint
```

A machine missing a tool reports it: a check that could not run is a skip that names the binary,
never a pass.

## Licence

MIT — see [LICENSE](LICENSE).
