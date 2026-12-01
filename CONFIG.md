# Local configuration

The repository is a **general engine**: fetching, filtering, classifying, resolving, narrating,
translating, publishing, and the front-end. What it publishes is decided by files that stay on
the machines that run it. Nothing that encodes one person's subject, sources, wording, AI server
or Cloudflare account is in git.

| Local file (gitignored) | Example in git | What it decides |
|---|---|---|
| `.env` | `.env.example` | AI server URL and model, Cloudflare token/account, KV namespace id |
| `categories.json` | `categories.example.json` | which subjects the site tracks, their stages, and their `keywords` — the keyword *prior* handed to the classifier comes only from here, never from the code |
| `vocabulary.json` | `vocabulary.example.json` | the words and sentences the engine cannot know: `exclude_terms` (what this site never wants — sports, celebrity, product spam), `subject_terms` (what rescues an otherwise-excluded item), `outlet_names` (publishers that appear as headline suffixes without being feeds we read), `calque_repairs` (a loanword the model writes instead of the site's term, and what to replace it with), and `ui` — the phase ladder, the direction words, and the sentence templates that state a change of phase or direction, in each language the site speaks |
| `rss-feeds.json` | `rss-feeds.example.json` | which feeds are read. Rows are `[feed name, url, tag]`, optionally `[name, url, tag, publisher]` — the 4th element names the real publisher when the feed is a section of a larger outlet or an aggregator link |
| `rss-feeds.retired.json` | — | feeds that were measured to return nothing; a log, not input |
| `source-profiles.json` | `source-profiles.example.json` | how each publisher leans (`lean`, `region`) — fed to the classifier and shown to readers as the source mix |
| `stakeholders.json` | `stakeholders.example.json` | per-subject people and organisations to contact; reaches readers through the published payload |
| `taxonomy.json` | `taxonomy.example.json` | output of `--review-taxonomy`, working data for proposing new subjects |
| `prompts.json` | `prompts.example.json` | the editorial policy in words: what counts as relevant, what counts as progress, and the translation ask — `translation.he_glossary` / `.ar_glossary` (the terms your site insists on), `translation.rules` (how a sentence must read, including the calques your readers stumble over) and `translation.system`; an optional `translation.user` replaces the whole ask |
| `wrangler.toml` | `wrangler.example.toml` | KV namespace id for local `wrangler` use; a git-integrated Pages project takes its binding from the dashboard |

Two rules the code enforces rather than assumes:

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
  a ratchet that fails if a Hebrew or Arabic word reappears in the code outside the month table and
  the translation rules, pass-1 outcomes over 266 real fetched articles, and the fact that a
  keyword tie is settled by category order rather than by dictionary order.

## The two running copies

`prompts.json`, the feed list, the source profiles and the rest exist **on the laptop and on the
update server**, and since neither is in git they do not sync on their own.

```bash
# laptop -> server (checks every file parses on both ends before and after copying)
./sync-local-config.sh erez@<AI_SERVER_IP>
```

After a `git pull` on the server, files that were removed from tracking are deleted from the
working tree — restore them from the local copy first (the operator keeps theirs in
`~/peace-paths-local/`, and the laptop's copy lives in `local-config/`).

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
