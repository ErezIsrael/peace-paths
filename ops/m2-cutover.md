Note added 2026-12-03: this runbook belongs to the Peace Paths deployment, not to the engine. It sat in `engine/docs/` from the pre-split layout; that directory used to be the export tool's docs source, which is how three engine files in `papertrail` got reverted at v0.9.16. It moved here, a site-owned path, and `engine/` is gone.

# M2 — the cutover runbook

What M2 does: this site moves from the repository root to `sites/peace/`, and the Pages project
starts serving from a generated tree at `sites/peace/public` on a `deploy` branch instead of from
`app/` on `main`. The engine, the URL, the KV keys and the reader's experience do not change.

**Status: written, not executed.** Nothing in this file has been run against the live project. The
groundwork that could be done without touching Cloudflare is done and checked
(`pt.py`, `tools/check-pt.py`, `engine/docs/invariants.md`, `PLAN.md`).

Steps marked **(owner)** need the Cloudflare dashboard or a token with Pages edit rights. Steps
marked **(safe)** have been reasoned about and can be reverted.

---

## The one fact that makes this survivable

A git-integrated Pages project keeps serving its **last successful production deployment** until a
new one succeeds. Changing build settings does not take the site down, and a build that fails does
not replace what is live. So the order below is: change settings, *then* push the branch that matches
them. The window between the two is harmless.

That is also the rollback: settings are editable back, and the previous production deployment is
still there.

## Step 0 — record what "unchanged" means (safe, read-only)

```bash
curl -s https://peace-paths.pages.dev/health.json | python -m json.tool > before-health.json
curl -sI https://peace-paths.pages.dev/            > before-headers.txt
curl -sI https://peace-paths.pages.dev/data.json   > before-data-headers.txt
curl -s https://peace-paths.pages.dev/sitemap.xml | grep -c "<loc>"   # record the number
npx wrangler pages project list
npx wrangler pages deployment list --project-name=peace-paths | head -5
# the namespace id is local config (.env: CLOUDFLARE_KV_NAMESPACE_ID), never written into git
npx wrangler kv key list --namespace-id="$CLOUDFLARE_KV_NAMESPACE_ID" --remote | head -20
```

Write down: the event count, the `<loc>` count, the KV key names, the current deployment id. Later
steps compare against these numbers, not against memory.

## Step 1 — build the tree the new settings will point at (safe, on the laptop)

```bash
python pt.py build --site peace --out sites/peace/public
git add sites/peace/public && git commit -m "deploy: the tree for the sites/ layout"
git branch deploy && git push -u origin deploy
```

`pt build` refuses a tree that is missing `_headers`, `_routes.json`, `robots.txt` or the functions,
and refuses one that contains `data.json` — so a wrong tree fails loudly here instead of serving a
frozen week. `build/` is gitignored; `sites/<slug>/public` is generated output and should be
gitignored too once the layout is the live one, with the `deploy` branch carrying it.

**Do not merge `deploy` into `main` yet.** The two branches mean different things after the cutover:
`main` = engine + site source, `deploy` = what production serves.

## Step 2 — change the Pages project (owner)

Cloudflare dashboard → Workers & Pages → **peace-paths** → Settings → **Builds & deployments**:

| setting | today | set to |
|---|---|---|
| Production branch | `main` | `deploy` |
| Build command | (whatever is set) | **empty** |
| Build output directory | `app` | `sites/peace/public` |
| Path includes (Production) | `*` | `sites/peace/public/**` |
| Preview deployments | All commits | **No previews** |

The path-includes change is the one that matters for every later site: with `*`, one push builds
every site in the repository against every project. With per-project includes, site A's push builds
site A only.

**Cannot be undone later:** a git-integrated project can never become Direct Upload (`PLAN.md`,
decision 3). Nothing here needs that.

## Step 3 — watch the first production build (owner, ~1 minute)

```bash
npx wrangler pages deployment list --project-name=peace-paths | head -3
curl -s -o /dev/null -w "%{http_code} %{size_download}B\n" https://peace-paths.pages.dev/
curl -s -o /dev/null -w "%{http_code} %{size_download}B\n" https://peace-paths.pages.dev/data.json
curl -sI https://peace-paths.pages.dev/ | grep -i content-security-policy
```

If the build fails: the site is still the previous deployment, nothing is broken. Fix the tree,
re-push `deploy`. If it must be abandoned: set production branch back to `main`, output dir back to
`app`, path includes back to `*`.

## Step 4 — verify identity, not just liveness (safe)

```bash
python "C:/Users/Erez/AppData/Local/Temp/preview/verify_live_density.py"   # or the repo's live checks
curl -s https://peace-paths.pages.dev/sitemap.xml | grep -c "<loc>"       # must equal Step 0's number
curl -s https://peace-paths.pages.dev/health.json | python -m json.tool > after-health.json
diff <(jq -r '.counts, .frames, .staleAfterHours' before-health.json) \
     <(jq -r '.counts, .frames, .staleAfterHours' after-health.json)
```

Event and `<loc>` counts may legitimately differ if the pipeline ran in between — compare
`scriptVersion`, `frames`, `warnings`, `staleAfterHours` and the header contract
(`X-Peace-Paths-Data`, and `X-Papertrail-Data` once that rename lands).

## Step 5 — move the site's own files (safe, do this after Step 4 passes)

```
sites/peace/
  site.json          # identity + tuning  (local config, gitignored; example is tracked)
  categories.json    rss-feeds.json  prompts.json  source-profiles.json
  stakeholders.json  taxonomy.json   vocabulary.json
  app/               # the frontend this site serves (moved from ./app)
  functions/         # moved from ./functions
  public/            # generated by pt build; gitignored once deploy carries it
.state/peace/        # per-site caches     .locks/peace.lock
```

`sync-local-config.sh` has to learn the new paths, and `ptconfig.py` has to resolve config inside a
site directory (`tools/ptconfig.py` currently resolves at the repository root). **This is the step
with the trap:** `git pull` deletes files git has just stopped tracking, so the server's local config
must be copied out *before* the move and restored after — that is how config was lost once before
(audit 32).

## Step 6 — the server (owner for the unit files; needs `sudo`-free user units)

```bash
# before the move, back up the live runtime state
ssh erez@<AI_SERVER> 'cd ~/peace-paths && cp -a .state ~/peace-paths-local/state-$(date +%F)'
```

Unit files become `peace-fast.service|timer` and `peace-daily.service|timer`, and the
`ExecStartPre=… git pull --ff-only origin main` line goes away: engine updates stop being automatic
and become `pt update <tag>` (pinned, checked against the site's fixtures, previous tag one command
away). Until `pt update` exists, keep the pull and say so in the unit file — an unexplained absence
is worse than a documented presence.

## Step 7 — second site (M7), once this one is stable

Create Pages project `papertrail-ai` (not `papertrail-<slug>` on a custom domain), git-integrated to
the same repository, production branch `deploy`, output dir `sites/ai/public`, path includes
`sites/ai/public/**`. Remember the cap: **5 Pages projects per connected repository**, across all
sites.

---

## What must not change during any of this

- The URL `https://peace-paths.pages.dev` and every KV key name (`data.json`, `data.json.prev`,
  `events/<id>.json`, `health.json`).
- The response contract of the Functions: status codes, the `X-Peace-Paths-Data` header (dual-read
  `X-Papertrail-Data` for one release), CSP on every HTML-returning function.
- The reader's localStorage key transition (`peace-paths-lang` → `peace-lang`).
- `app/data.json` stays out of git; a deploy tree that contains it serves a frozen week.

## Open questions the runbook does not answer

- Does the deploy branch need a dedicated deploy key, or does the server's existing credential push
  to `deploy`? Unverified.
- Are there any Pages build-time environment variables on this project today? Not inspected.
- `PEACE_PATHS_BUILD_TOKEN`: whether a deploy hook exists that uses it, and whether it should be
  revoked, is an owner check in the dashboard (Settings → Deployments → Deploy hooks).
