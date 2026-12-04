# An example site: `inspection-watch`

This directory is **not a runnable tree**. It is the small editorial core of a real second site built from
this engine, kept here so that a person cloning `papertrail` can see what a site of this engine actually
consists of before they make one. The working copy — with its pinned engine copy, its own checks and its own
runtime state — lives at `../sites/inspection-watch/`, and that directory is its **own git repository** (the
outer repository ignores it: two repositories cannot track the same files).

A site is four things and nothing else:

| what | file | here |
|---|---|---|
| who the site is, in which languages, where it lives | `site.json` | ✅ |
| what the subject is, and what counts as progress in it | `categories.json` | ✅ |
| which publishers are read | `rss-feeds.json` | ✅ |
| the wording the model is asked in, and the vocabulary it must not use | `prompts.json` | ✅ |

Everything else a site has — the pipeline, `pt.py`, the Functions, the frontend template, the checks — is a
**pinned copy** of the engine, recorded in `ENGINE.lock`, and is not the site's to edit.

## What the site is

One language (English), 2 sources, 4 trackers:

- `iaea-inspection-dispute` · `military-strikes-nuclear-sites` · `iran-nuclear-program-response` ·
  `global-diplomatic-reactions`

Two of the four are `frame: facet` rather than `process`: they have no stage ladder, publish `phases: []`,
and events can be cross-listed into them by the keyword prior (`also_in`), which is how one event can belong
to a process and be visible in a facet without being counted twice.

## How it was built, in the order it was built

```bash
# 1. from the engine checkout: ask six questions, and let the wizard find candidate feeds and probe them
#    with the pipeline's own fetcher before a single file is written
python pt.py wizard --slug inspection-watch --name "Inspection Watch" \
    --languages en --subject "inspections and verification of Iran's nuclear programme"
#    exit 3 and no half-built site if no candidate feed answers

# 2. the first run is the only backfill the site ever gets (RSS does not reach past the oldest item a
#    feed offers), so it is done deliberately and without publishing
python pt.py run --site inspection-watch --daily --skip-upload

# 3. look at it locally before anything is published
python pt.py serve --site inspection-watch --port 8770
python pt.py build --site inspection-watch          # the deploy tree, never committed

# 4. turn it into its own site repository carrying a pinned copy of the engine
python tools/papertrail-vendor.py --dest sites/inspection-watch --slug inspection-watch \
    --name "Inspection Watch" --languages en --tag v0.9.11
```

Then it was carried forward by pin bumps only, from v0.9.11 to **v0.9.24**, each one:

```bash
cd sites/inspection-watch
python tools/papertrail-vendor.py --dest . --revendor          # the engine is found by walking up
python tools/run-checks.py                                    # the site's own battery
python tools/check-pin.py                                     # proves the pin matches the bytes
git commit -am "engine update: pinned copy v0.9.23 -> v0.9.24"
```

## What was edited by hand afterwards, and why

- `AGENTS.md` — the site writes its own instructions. The engine's instructions are never vendored into a
  site: a site told "this directory is the engine" makes the next agent treat a deployment as engine work.
- `categories.json` — the wizard's first answer needed narrowing; two trackers became `facet`s.
- `vocabulary.json` — one site-specific `calque_repairs` entry, which is what evicts stale cached
  translations when the site decides on a different word.
- `app/` — untouched so far: this site still runs on the template frontend, which is why it is unpublished.

## What is deliberately *not* here

- `base_url`, the Pages project and the KV namespace: this site is local only, on purpose. Publishing one
  needs its own GitHub repository, its own KV namespace, and a decision about how the built tree reaches a
  git-integrated Pages build (`pt build` writes a rendered shell; the tracked `app/index.html` is still the
  `{{marker}}` template).
- Its runtime state: `app/data.json`, `.state/`, `.locks/`, `build/`, `corpus/` — the pipeline's memory,
  never source.
- Its pinned engine copies, because those are this repository's own files at a tag.
