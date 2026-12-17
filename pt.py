#!/usr/bin/env python3
"""pt — the front door of the papertrail engine.
One engine, several sites. Every command resolves a *site* first, and a site is a directory that
holds `site.json`:
    sites/<slug>/site.json          the layout a new site gets
    ./site.json                     the single-site layout (one site at the repository root)
Nothing here re-implements the pipeline: `pt run` calls it. What `pt` owns is the parts that were
implicit — which directory is a site, which files a site's deploy tree is made of, what has to be
true before a site can run, and what a build will write where.
    pt sites                       what this checkout holds
    pt doctor  [--site SLUG]       is this machine able to run that site
    pt check   [-- args]           the offline battery (tools/run-checks.py)
    pt wizard                      one guided flow: a subject, its sources, a new site
    pt new     <slug> --name ...   create a site, after its feeds have been probed
    pt build   [--site SLUG]       assemble the deploy tree, without deploying
    pt serve   [--site SLUG]       local preview of the built tree
    pt run     [--site SLUG] --fast|--daily    the pipeline, for that site only
    pt publish [--site SLUG] --dry-run         what a publish would write to KV
`--dry-run` is the default for anything that would write outside the working tree, and `build`
never copies runtime state: a site's `data.json` is memory that lives in KV, not a file to deploy.
Safety rules this file keeps:
  - it never prints the value of a secret, only whether it is set;
  - it never writes to Cloudflare (that stays with the pipeline, which holds the lock and writes
    health last);
  - it never touches another site's state, lock or deploy tree.
"""
import argparse
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
ROOT = os.path.dirname(os.path.abspath(__file__))
# This tool prints tracker names in Hebrew and Arabic, and a Windows console defaults to cp1252.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    except (AttributeError, ValueError):
        pass
STATE_DIR = os.path.join(ROOT, ".state")
LOCKS_DIR = os.path.join(ROOT, ".locks")
ENV_NAMES = ["LLAMA_CPP_URL", "AI_MODEL", "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID",
             "CLOUDFLARE_KV_NAMESPACE_ID", "CLOUDFLARE_PAGES_PROJECT", "PT_AI_SERVER"]
CONFIG_FILES = ["site.json", "categories.json", "rss-feeds.json", "prompts.json",
                "source-profiles.json", "stakeholders.json", "taxonomy.json", "vocabulary.json"]
def _die(msg, code=2):
    print(f"❌ {msg}", file=sys.stderr)
    sys.exit(code)
def load_env(quiet=False, site_dir=None):
    """.env is the visible source of deployment config; it wins over a stale shell variable.
    A site directory's own .env is read when it has one: sites on one machine share the AI
    endpoint but must not share a KV namespace, so each site names its own."""
    path = os.path.join(ROOT, ".env")
    if site_dir:
        own = os.path.join(site_dir, ".env")
        if os.path.exists(own):
            path = own
    if not os.path.exists(path):
        return False
    try:
        from dotenv import load_dotenv
        load_dotenv(path, override=True)
        return True
    except ImportError:
        pass
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())
    return True
def discover_sites():
    """Every site this checkout knows about, newest layout first."""
    sites = []
    sites_root = os.path.join(ROOT, "sites")
    if os.path.isdir(sites_root):
        for slug in sorted(os.listdir(sites_root)):
            cfg = os.path.join(sites_root, slug, "site.json")
            if os.path.exists(cfg):
                sites.append({"slug": slug, "dir": os.path.join(sites_root, slug), "layout": "sites/"})
    if os.path.exists(os.path.join(ROOT, "site.json")):
        sites.append({"slug": None, "dir": ROOT, "layout": "repository root (legacy single site)"})
    return sites
def resolve_site(args):
    """The site this command acts on. One site is easy; with two, the choice must be named."""
    sites = discover_sites()
    if not sites:
        _die("no site.json anywhere in this checkout. `pt wizard` asks six questions and builds one; "
             "`pt new <slug>` writes one from flags you already know; or copy site.example.json to site.json")
    if args.site:
        for s in sites:
            named = s["slug"] or site_config(s)["_slug"]
            if named == args.site or os.path.basename(s["dir"]) == args.site:
                return s
        _die(f"no site named {args.site!r} here. Known: "
             + ", ".join(sorted({s['slug'] or site_config(s)['_slug'] for s in sites})))
    if len(sites) > 1:
        _die("this checkout holds more than one site; name one with --site: "
             + ", ".join(sorted({s['slug'] or site_config(s)['_slug'] for s in sites})))
    return sites[0]
def site_config(site):
    path = os.path.join(site["dir"], "site.json")
    try:
        raw = json.load(open(path, encoding="utf-8"))
    except Exception as e:                                   # noqa: BLE001
        _die(f"{path}: {e}")
    slug = site["slug"] or raw.get("slug") or os.path.basename(site["dir"])
    raw["_slug"] = slug
    return raw
def state_paths(site, cfg):
    """Per-site state and locks. In the legacy layout these are the shared ones the site has
    always used; the new layout namespaces them by slug so two sites cannot share a cache."""
    legacy = site["layout"].startswith("repository root")
    slug = cfg["_slug"]
    if legacy:
        return {"state": STATE_DIR, "lock": os.path.join(LOCKS_DIR, "ai-update.lock")}
    # The pipeline takes its lock and keeps its caches inside the site directory (PT_SITE_DIR),
    # so pt reports the ones a run of this site actually uses, not a parallel set of them.
    return {"state": os.path.join(site["dir"], ".state"),
            "lock": os.path.join(site["dir"], ".locks", "ai-update.lock")}
def data_file(site):
    return os.path.join(site["dir"], "app", "data.json")
def build_dir(site, cfg, override=None):
    if override:
        return override
    if site["layout"].startswith("sites/"):
        return os.path.join(site["dir"], "public")
    return os.path.join(ROOT, "build", cfg["_slug"], "public")
# ── commands ───────────────────────────────────────────────────────────────────────────────────
def cmd_sites(args):
    sites = discover_sites()
    rows = []
    for s in sites:
        cfg = site_config(s)
        p = state_paths(s, cfg)
        df = data_file(s)
        rows.append({
            "slug": cfg["_slug"],
            "dir": os.path.relpath(s["dir"], ROOT),
            "layout": s["layout"],
            "languages": cfg.get("languages", []),
            "defaultLanguage": cfg.get("default_language"),
            "baseUrl": cfg.get("base_url"),
            "legacyDataHeader": bool(cfg.get("legacy_data_header", False)),
            "state": os.path.relpath(p["state"], ROOT) + ("" if os.path.isdir(p["state"]) else " (absent)"),
            "lock": os.path.relpath(p["lock"], ROOT) + ("" if os.path.exists(p["lock"]) else " (free)"),
            "data.json": (os.path.relpath(df, ROOT) if os.path.exists(df) else "not built here"),
            "lastUpdated": _last_updated(df),
        })
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    if not rows:
        print("no sites")
        return 1
    for r in rows:
        print(f"◆ {r['slug']}  ({r['layout']})")
        for k in ("dir", "languages", "baseUrl", "legacyDataHeader", "state", "lock", "data.json", "lastUpdated"):
            if r.get(k) is not None:
                print(f"    {k:16} {r[k]}")
    # Ask A6: "is any site still on the legacy header?" The engine cannot enumerate every site an
    # operator runs — a site in its own repository is invisible from here — so this answers for the
    # sites it can see, and the removal of X-Peace-Paths-Data stays a decision made across all of them.
    on = [r["slug"] for r in rows if r["legacyDataHeader"]]
    if on:
        print(f"\n  {len(on)} of {len(rows)} site(s) this checkout can see still publish X-Peace-Paths-Data: "
              + ", ".join(on))
    else:
        print(f"\n  none of the {len(rows)} site(s) this checkout can see publish the legacy header; "
              "a site outside this checkout is not counted here")
    return 0
def _last_updated(path):
    if not os.path.exists(path):
        return None
    try:
        return json.load(open(path, encoding="utf-8")).get("lastUpdated")
    except Exception:                                        # noqa: BLE001
        return "unreadable"
def _is_copy_of(real, example):
    """Is this file still byte-for-byte the example that shipped with the engine?

    `pt new` and the vendoring tool copy the examples into place so a first run has something to read.
    A doctor that reports a copied mock as "✓ present" tells the operator their site is configured when
    it is running on somebody else's subject, sources and words. Only an edit earns the ✓.
    """
    if not real or not example or not os.path.exists(example):
        return False
    try:
        with open(real, "rb") as a, open(example, "rb") as b:
            return a.read() == b.read()
    except OSError:
        return False


def _env_file_keys(path):
    """Which config names one `.env` file actually sets. A commented-out line sets nothing.

    The values are never read past here: doctor reports presence, never secrets.
    """
    keys = set()
    try:
        with io.open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    keys.add(line.split("=", 1)[0].strip())
    except OSError:
        pass
    return keys


def _doctor_endpoint(notes, problems):
    """The endpoint questions a checkout can answer without being told which site you mean.

    Which sites in this checkout want the same machine, and who holds the queue for it right now, are
    facts about the checkout and its .env files — not about one site's config. A refusal to guess a site
    must not swallow them: that question is the one an operator running several sites on one GPU needs
    first, and it is the difference between "a run was slow" and "two runs killed each other on a
    service timeout and nobody knew why".
    """
    print("\nAI endpoint")
    url = (os.environ.get("LLAMA_CPP_URL") or "").rstrip("/")
    if url:
        try:
            req = urllib.request.Request(url + "/v1/models",
                                         headers={"User-Agent": "papertrail pt doctor"})
            with urllib.request.urlopen(req, timeout=8) as r:
                served = json.loads(r.read().decode())
            names = [m.get("id") for m in served.get("data", [])]
            print(f"  ✓ {url} answers; {len(names)} model(s): "
                  + ", ".join([n for n in names[:4]] + (["…"] if len(names) > 4 else [])))
            want = os.environ.get("AI_MODEL")
            if want and names and want not in names:
                notes.append(f"AI_MODEL={want} is not one of the models this endpoint names — the "
                             "pipeline may still reach it by a route, but it is worth checking")
        except Exception as e:                               # noqa: BLE001
            problems.append(f"AI endpoint {url} did not answer: {e}")
            print(f"  ✗ {url} — {e}")
    else:
        print("  · no endpoint configured")

    # One model can be wanted by several sites in this checkout. Saying who wants it, and who is
    # standing in front of it right now, is the difference between "a run was slow" and "two runs
    # killed each other on a service timeout and nobody knew why".
    def _dotenv_value(path, key):
        try:
            for line in io.open(path, encoding="utf-8", errors="replace"):
                line = line.strip()
                if line.startswith(key + "="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
        except OSError:
            pass
        return ""
    def _host_of(value):
        value = (value or "").strip()
        if "//" in value:
            value = value.split("//", 1)[1]
        return value.split("/", 1)[0].lower()
    here = _host_of(os.environ.get("LLAMA_CPP_URL") or "")
    neighbours = []
    env_paths = [os.path.join(ROOT, ".env")]
    sites_dir = os.path.join(ROOT, "sites")
    if os.path.isdir(sites_dir):
        for name in sorted(os.listdir(sites_dir)):
            env_paths.append(os.path.join(sites_dir, name, ".env"))
    for env_path in env_paths:
        host = _host_of(_dotenv_value(env_path, "LLAMA_CPP_URL"))
        if host and here and host == here:
            folder = os.path.dirname(env_path)
            neighbours.append("this checkout" if folder == ROOT else os.path.basename(folder))
    if len(neighbours) > 1:
        print(f"  ✓ {len(neighbours)} sites in this checkout want the same machine "
              f"({', '.join(neighbours)}) — they take turns at it, one run asking at a time")
    elif neighbours:
        print("  ✓ one site here wants this endpoint, so its queue is normally uncontended")
    if os.path.exists(os.path.join(ROOT, "ai-analyze-prod.py")):
        try:
            asked = subprocess.run([sys.executable, os.path.join(ROOT, "ai-analyze-prod.py"),
                                    "--status"], capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=40, cwd=ROOT)
            for line in (asked.stdout or "").splitlines():
                if ("Endpoint queue" in line or "holds the queue" in line
                        or "queue directory" in line
                        or "this engine does not read" in line):
                    # the queue directory and the unread-configuration line belong here too: the first
                    # says which folder a neighbour would have to be found in, the second says this
                    # checkout is older than whatever wrote its .env. Both are things an operator with a
                    # pinned engine copy most needs to know.
                    print("  " + line.strip())
        except Exception:                                     # noqa: BLE001
            notes.append("could not ask the pipeline who holds the endpoint queue")


def cmd_doctor(args):
    try:
        site = resolve_site(args)
    except SystemExit:
        # More than one site in this checkout and none named: the per-site questions have no answer,
        # and the refusal stands. The machine's questions do have answers, and they are the ones that
        # matter most when several sites share one model, so they are given before the refusal.
        found = [s for s in discover_sites()]
        if found:
            print("\nwhat this checkout can answer without being told which site")
            print("  sites: " + ", ".join(s["slug"] or "(repository root)" for s in found))
            load_env()
            _doctor_endpoint([], [])
        raise
    cfg = site_config(site)
    load_env(site_dir=site["dir"])
    problems, notes = [], []
    print(f"site {cfg['_slug']} — {site['layout']}  ({os.path.relpath(site['dir'], ROOT)})")
    print("\nconfig files")
    for name in CONFIG_FILES:
        real = os.path.join(site["dir"], name)
        example = os.path.join(site["dir"], name.replace(".json", ".example.json"))
        if not os.path.exists(example):
            # The engine checkout ships the examples. A site directory sitting under it does not
            # have to hold its own copy, and that is not a missing file — it is one command away.
            root_example = os.path.join(ROOT, name.replace(".json", ".example.json"))
            if os.path.exists(root_example):
                example = root_example
        if os.path.exists(real) and not _is_copy_of(real, example):
            print(f"  ✓ {name}")
        elif os.path.exists(example):
            # Which files a run cannot start without is measured, not assumed: the pipeline dies
            # without categories.json and rss-feeds.json, so an example sitting in their place is a
            # mock subject or a mock source list, and that is a blocking problem, not a note. The
            # other files only change what the site says about sources, terms and wording.
            #
            # Present is not the same as written: `pt new` copies the examples into place so a first run
            # has something to read, and a copy of a mock is still a mock. The comparison is
            # byte-for-byte against the example, so an operator who edited even one line gets the ✓.
            where = (f"{os.path.relpath(real, ROOT)} is a byte-for-byte copy of "
                     f"{os.path.relpath(example, ROOT)}" if os.path.exists(real)
                     else f"only the shipped example ({os.path.relpath(example, ROOT)})")
            if name in ("categories.json", "rss-feeds.json"):
                problems.append(f"{name} is only the shipped example \u2014 a run would follow "
                                f"someone else's subject from someone else's sources; copy "
                                f"{os.path.relpath(example, ROOT)} and write your own")
                print(f"  ✗ {name}: {where}")
            else:
                notes.append(f"{name} is only the shipped example \u2014 copy and edit it to track "
                             "your own subject")
                print(f"  … {name}: {where}")
        else:
            problems.append(f"{name} is missing and no example is present")
            print(f"  ✗ {name}: missing")
    print("\nenvironment (values are never printed)")
    # Where a value came from is part of the answer. `load_env` lets a .env win over the shell, but it
    # can only win with a key the file actually lists — and `pt new` deliberately leaves `AI_MODEL`
    # commented out so the pipeline asks the endpoint what it serves. On a machine with a stray shell
    # variable, "AI_MODEL = set" is then a statement about somebody's terminal rather than about this
    # site: that is how a site ends up running on a model its own .env never named.
    own_env = os.path.join(site["dir"], ".env")
    root_env = os.path.join(ROOT, ".env")
    own_keys, root_keys = _env_file_keys(own_env), _env_file_keys(root_env)
    for name in ENV_NAMES:
        v = os.environ.get(name)
        where = ("this site's .env" if name in own_keys
                 else os.path.relpath(root_env, ROOT) if name in root_keys
                 else "the shell — no .env here lists it" if v else "")
        print(f"  {'✓' if v else '·'} {name}{' = set' if v else ' not set'}"
              + (f"  ({where})" if v else ""))
        if v and name in ("AI_MODEL", "LLAMA_CPP_URL") and name not in (own_keys | root_keys):
            notes.append(
                f"{name} is set in the shell, not in {os.path.relpath(own_env, ROOT)}, so it is this "
                "site's value although the site never named it. "
                + ("That file leaves AI_MODEL commented so the pipeline asks the endpoint what it "
                   "serves — write the model into the site's .env, or unset the shell variable."
                   if name == "AI_MODEL" else "Put it in the site's .env to make it a site fact."))
    if not os.path.exists(root_env) and not os.path.exists(own_env):
        notes.append("no .env in this checkout — the pipeline reads config from it")
    if not os.environ.get("LLAMA_CPP_URL"):
        problems.append("LLAMA_CPP_URL is not set, so there is no AI endpoint to run against")
    if not os.environ.get("CLOUDFLARE_KV_NAMESPACE_ID"):
        notes.append("CLOUDFLARE_KV_NAMESPACE_ID unset — the pipeline will write data.json locally and refuse to publish")
    # The address a site claims to live at, measured rather than trusted. base_url wins over the request
    # host in the pages, the sitemap and every canonical, so a placeholder or a disagreeing host becomes
    # a public statement about a site that is not there.
    base = (cfg.get("base_url") or "").strip()
    project = os.environ.get("CLOUDFLARE_PAGES_PROJECT", "").strip()
    host = re.sub(r"^https?://", "", base).split("/")[0].split(":")[0].lower() if base else ""
    if base and (host.endswith((".example", ".test", ".local", ".invalid"))
                 or host in ("example.com", "localhost", "127.0.0.1")):
        notes.append(f"site.json base_url names a placeholder host ({host}) — the pipeline ignores "
                        "it, and when this site is published every canonical, hreflang and <loc> would "
                        "name a domain that does not exist. Set base_url to the address it is really "
                        "served from")
    elif base and not base.startswith(("http://", "https://")):
        problems.append("site.json base_url is not an absolute URL — the pipeline ignores it")
    elif host and project and host != (project + ".pages.dev"):
        notes.append(f"base_url host {host} is not {project}.pages.dev — fine if this site has a custom "
                     "domain, worth checking if it does not")
    _doctor_endpoint(notes, problems)
    print("\nstate")
    p = state_paths(site, cfg)
    for label, path in (("state dir", p["state"]), ("lock", p["lock"])):
        exists = os.path.exists(path)
        print(f"  {'✓' if exists else '·'} {label}: {os.path.relpath(path, ROOT)}"
              f"{'' if exists else ' (will be created on first run)'}")
    if os.path.exists(p["lock"]):
        try:
            info = json.load(open(p["lock"], encoding="utf-8"))
            notes.append(f"a lock is held right now: {info.get('stage', '?')} "
                         f"(pid {info.get('pid')}, heartbeat {info.get('heartbeat', '?')})")
        except Exception:                                    # noqa: BLE001
            notes.append("a lock file exists but could not be read")
    df = data_file(site)
    print(f"  {'✓' if os.path.exists(df) else '·'} payload: "
          f"{os.path.relpath(df, ROOT) + (' ' + _last_updated(df) if os.path.exists(df) else ' (not built here)')}")
    print()
    for n in notes:
        print(f"  ⚠ {n}")
    for pr in problems:
        print(f"  ✗ {pr}")
    if args.json:
        print(json.dumps({"slug": cfg["_slug"], "problems": problems, "notes": notes},
                         ensure_ascii=False))
    print(f"\ndoctor: {len(problems)} blocking problem(s), {len(notes)} note(s)")
    return 1 if problems else 0
def cmd_check(args):
    argv = [sys.executable, os.path.join(ROOT, "tools", "run-checks.py")] + list(args.rest or [])
    return subprocess.call(argv)
# ── the static shell ────────────────────────────────────────────────────────
# A site's name has to be in the HTML a crawler fetches, not only in what a browser renders after
# it runs JavaScript. So the template's markers are substituted here, at build time, from site.json
# and translations.json. Two ways this could fail are refused rather than tolerated: a marker left
# behind (the page would publish "{{SITE_NAME}}"), and static text in a script the site does not
# publish (an English site whose skip link is Hebrew).
_HEBREW = ("\u0590", "\u05FF")
_ARABIC = ("\u0600", "\u06FF")
_RTL = ("he", "ar", "fa", "ur", "yi", "ps", "sd")
_OG_LOCALE = {"he": "he_IL", "ar": "ar_001", "en": "en_US", "fr": "fr_FR", "ru": "ru_RU",
              "es": "es_ES", "de": "de_DE"}
def _pick(mapping, lang, fallback=""):
    """A name/tagline may be one string or one per language. Prefer the default language, then the
    working language, then whatever exists — a site that names itself in one language still gets a
    title, and a site that names itself in none gets nothing but a loud warning."""
    if isinstance(mapping, str):
        return mapping.strip()
    if not isinstance(mapping, dict):
        return fallback
    for k in (lang, "en", *(sorted(mapping))):
        val = mapping.get(k)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return fallback
def _text_nodes(html):
    import re as _re
    body = _re.sub(r"<!--.*?-->", " ", html, flags=_re.S)
    for m in _re.finditer(r">([^<>]+)<", body):
        txt = m.group(1).strip()
        if txt:
            yield txt
def _in_script(text, rng):
    return any(rng[0] <= ch <= rng[1] for ch in text)
def render_shell(out_dir, cfg, site_dir, translations_path=None):
    """Substitute the template markers in index.html / 404.html. Returns the files it rewrote."""
    default = (cfg.get("default_language") or (cfg.get("languages") or ["en"])[0]).lower()
    langs = [str(x).lower() for x in (cfg.get("languages") or [default])]
    base = (cfg.get("base_url") or "").rstrip("/")
    name = _pick(cfg.get("name"), default)
    tagline = _pick(cfg.get("tagline"), default)
    if not name:
        _die("site.json gives this site no name — the page has to say who it is")
    tr_path = translations_path or os.path.join(out_dir, "translations.json")
    try:
        tr = json.load(open(tr_path, encoding="utf-8"))
    except Exception:
        tr = {}
    def tkey(key):
        for lang in (default, "en"):
            val = (tr.get(lang) or {}).get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return "{" + key + "}"
    feeds = 0
    for cand in (os.path.join(site_dir, "rss-feeds.json"), os.path.join(ROOT, "rss-feeds.json")):
        try:
            raw = json.load(open(cand, encoding="utf-8"))
            feeds = len(raw if isinstance(raw, list) else raw.get("feeds", []))
            break
        except Exception:
            continue
    title = f"{name} — {tagline}" if tagline else name
    desc = _pick(cfg.get("description"), default) or tagline or name
    logo = cfg.get("logo") or "🕊"
    issues = cfg.get("issues_url") or ""
    contact = cfg.get("contact_email") or ""
    donate = cfg.get("donate_url") or ""
    # A social card is a picture. Either this site has one — named in site.json, or sitting in its own
    # frontend as the file the template names — or the page must say nothing about one. A tag naming a
    # file that is not there is a promise a crawler collects as a 404.
    card_cfg = (cfg.get("og_image") or "").strip()
    if "{site}" in card_cfg:
        card_cfg = card_cfg.replace("{site}", base)
    card_tree = ""
    for cand in ("og.png", "og-card.png"):
        if os.path.exists(os.path.join(out_dir, cand)):
            card_tree = (base + "/" + cand) if base else ("/" + cand)
            break
    # Which of the two a copied page may use is decided where the copy is detected: a picture sitting in
    # a frontend that belongs to another site is not this site's card just because it is in the tree.
    card = card_cfg or card_tree
    card_tags = ""
    if card:
        card_tags = ('<meta property="og:image" content="%s">' % card
                     + chr(10) + '    <meta name="twitter:image" content="%s">' % card)
    jsonld = []
    site_obj = {"@context": "https://schema.org", "@type": "WebSite", "name": name,
                "url": (base + "/") if base else "/"}
    if tagline:
        site_obj["alternateName"] = tagline
    if desc:
        site_obj["description"] = desc
    if langs:
        site_obj["inLanguage"] = langs
    jsonld.append(site_obj)
    jsonld.append({"@context": "https://schema.org", "@type": "Dataset",
                   "name": _pick(cfg.get("dataset_name"), default) or f"{name} — event archive",
                   "description": _pick(cfg.get("dataset_description"), default) or
                   ("Per-tracker event archive with publisher attribution, cross-source attestation "
                    "and importance levels. Regenerated from %d feeds." % feeds if feeds else
                    "Per-tracker event archive with publisher attribution and cross-source "
                    "attestation."),
                   "url": (base + "/") if base else "/",
                   "citation": (base + "/") if base else "/",
                   "inLanguage": langs,
                   "creator": {"@type": "Organization", "name": name}})
    jsonld_block = "\n".join(
        '    <script type="application/ld+json">\n    %s\n    </script>'
        % json.dumps(obj, ensure_ascii=False) for obj in jsonld)
    footer_links = cfg.get("footer_links")
    if footer_links is None:
        footer_links = [{"label_key": "privacyPolicy", "url": "#", "id": "privacyLink"},
                        {"label_key": "termsService", "url": "#", "id": "termsLink"},
                        {"label_key": "accessibility", "url": "#", "id": "accessibilityLink"}]
        if issues:
            footer_links.append({"label_key": "reportBug", "url": issues, "target": "_blank"})
        if contact:
            footer_links.append({"label_key": "contactEmail", "url": "mailto:" + contact})
        # A donation link is the one footer link that asks the reader for something, so it appears only
        # when this site's own config asks for it. The copied-page path already restates or removes one;
        # without this line, setting donate_url on a template build would do nothing at all.
        if donate:
            footer_links.append({"label_key": "donateLink", "url": donate, "target": "_blank"})
    nav = []
    for link in footer_links:
        url = link.get("url", "#")
        if "{site}" in url:
            url = url.replace("{site}", base)
        attrs = f'href="{url}"'
        if link.get("id"):
            attrs += f' id="{link["id"]}"'
        if link.get("target"):
            attrs += f' target="{link["target"]}" rel="noopener"'
        label = link.get("label") or tkey(link.get("label_key", ""))
        nav.append(f'<a class="footer-link" {attrs}>{label}</a>')
    footer_block = ' '.join(nav)
    font = ("./fonts/heebo-hebrew.woff2" if default == "he" else
            "./fonts/arabic.woff2" if default == "ar" else "./fonts/heebo-latin.woff2")
    font_block = (f'<link rel="preload" href="{font}" as="font" type="font/woff2" crossorigin>'
                  if os.path.exists(os.path.join(out_dir, font.replace("./", ""))) else "")
    values = {
        "{{LANG}}": default, "{{DIR}}": "rtl" if default in _RTL else "ltr",
        "{{SITE_NAME}}": name, "{{SITE_TAGLINE}}": tagline, "{{SITE_TITLE}}": title,
        "{{DESCRIPTION}}": desc, "{{BASE_URL}}": base, "{{LOGO}}": logo,
        "{{OG_LOCALE}}": _OG_LOCALE.get(default, default),
        "{{OG_LOCALE_ALTERNATES}}": " ".join(
            f'<meta property="og:locale:alternate" content="{_OG_LOCALE.get(l, l)}">'
            for l in langs if l != default),
        "{{JSON_LD}}": jsonld_block, "{{FOOTER_LINKS}}": footer_block,
        "{{FONT_PRELOAD}}": font_block, "{{FEED_COUNT}}": str(feeds),
        "{{OG_IMAGE_TAGS}}": card_tags,
        "{{ISSUES_URL}}": issues or (base + "/404" if base else "#"),
    }
    def tkey_marker(html):
        import re as _re
        return _re.sub(r"\{\{T:([A-Za-z0-9_]+)\}\}", lambda m: tkey(m.group(1)), html)
    def rewrite_identity(html, restate_body=False):
        """Fill the identity of a shell that carries no markers at all.
        A marker-free page is another site's finished front end — that is what a deployment
        repository keeps in `app/`. Its crawler-visible identity still has to say who *this* site is,
        or a built page hands every search engine and every link preview the site the template came
        from. So the fields that carry identity are rewritten from site.json: the title, the social
        card, the description, the canonical URL, the structured data, the accessible name of the page's
        own landmark and the logo text a crawler reads before app.js runs. So are the footer links that
        point at whoever wrote the copied page — an issue tracker, a mailbox, and above all a donation
        link to a person who is not this site's owner: each is restated from site.json, and removed when
        this site names nothing to put in its place.

        What is still not fixed: the UI strings themselves. The build says so out loud rather than
        guessing at them, because the copied page has no markers to map a string back to a key.
        """
        changed, replaced = [], set()
        pairs = [
            (r"(?is)(<title>)(.*?)(</title>)", title, "title"),
            (r'(?is)(<meta\s+property="og:site_name"\s+content=")(.*?)("\s*/?>)', name, "og:site_name"),
            (r'(?is)(<meta\s+property="og:title"\s+content=")(.*?)("\s*/?>)', title, "og:title"),
            (r'(?is)(<meta\s+property="og:description"\s+content=")(.*?)("\s*/?>)', desc, "og:description"),
            (r'(?is)(<meta\s+name="twitter:title"\s+content=")(.*?)("\s*/?>)', title, "twitter:title"),
            (r'(?is)(<meta\s+name="twitter:description"\s+content=")(.*?)("\s*/?>)', desc,
             "twitter:description"),
            (r'(?is)(<meta\s+name="description"\s+content=")(.*?)("\s*/?>)', desc, "description"),
        ]
        for pattern, value, what in pairs:
            def _sub(m, value=value):
                return m.group(1) + value + m.group(3)
            new_html, n = re.subn(pattern, _sub, html, count=1)
            if n and new_html != html:
                m2 = re.search(pattern, html)
                if m2 and (m2.group(2) or "").strip():
                    replaced.add(m2.group(2).strip())
                html = new_html
                changed.append(what)
        if base:
            for pattern, value, what in (
                    (r'(?is)(<link\s+rel="canonical"\s+href=")(.*?)("\s*/?>)', base + "/", "canonical"),
                    (r'(?is)(<meta\s+property="og:url"\s+content=")(.*?)("\s*/?>)', base + "/", "og:url")):
                new_html, n = re.subn(pattern, lambda m, v=value: m.group(1) + v + m.group(3), html,
                                      count=1)
                if n and new_html != html:
                    html = new_html
                    changed.append(what)
        # The accessible name of the page's own landmark, and the logo text a crawler reads before
        # app.js has run: both say who the page is, in the same sense the title does. Gated on
        # restate_body, which is the caller's judgement that this page is a copy rather than the site's
        # own finished frontend — without that gate, a deployment's own build would edit its own page.
        for old in (sorted(x for x in replaced if x) if restate_body else []):
            esc = re.escape(old)
            new_html, n = re.subn(r'(?i)(aria-label=")' + esc + r'(")',
                                  lambda m: m.group(1) + name + m.group(2), html)
            if n:
                html = new_html
                changed.append(f"landmark name ({old!r} → {name!r})")
            new_html, n = re.subn(r'(?is)(<(?:span|div|a|b)[^>]*id="logoText"[^>]*>)' + esc + r'(</)',
                                  lambda m: m.group(1) + name + m.group(2), html)
            if n:
                html = new_html
                changed.append(f"logo text ({old!r} → {name!r})")
        # Structured data is regenerated rather than patched: a hand-written block names its own
        # site, and a promise about a site the page is not is worse than no block at all.
        new_html, n = re.subn(r'(?is)<script\s+type="application/ld\+json".*?</script>',
                              jsonld_block, html)
        if n:
            html = new_html
            changed.append(f"structured data x{n}")
        # A copied page's footer is the previous owner's contact sheet. The kinds are matched by href
        # shape rather than by id, because ids belong to one design; each is restated from site.json if
        # this site names a replacement, and removed if it does not. A donation link is the starkest:
        # money asking a reader to send it to a stranger.
        for what, href_shape, replacement in (
                ("donation", r"https?://(?:www\.)?(?:ko-fi\.com|buymeacoffee\.com|paypal\.me"
                             r"|patreon\.com|liberapay\.com)/[^\"]*",
                 cfg.get("donate_url") or ""),
                ("contact", r"mailto:[^\"]*", ("mailto:" + contact) if contact else ""),
                ("issue tracker",
                 r"https?://(?:github|gitlab)\.com/[^\"]*(?:/issues|/issues/new|/issues#)[^\"]*",
                 issues),
        ):
            if not restate_body:
                break
            open_pat = r'(?is)<a\b[^>]*href="' + href_shape + r'"[^>]*>.*?</a>'
            if not re.search(open_pat, html):
                continue
            if replacement:
                html, n = re.subn(r'(?is)(<a\b[^>]*href=")(' + href_shape + r')("[^>]*>)',
                                  lambda m, v=replacement: m.group(1) + v + m.group(3), html)
                if n:
                    changed.append(f"{what} link → {replacement}")
            else:
                html, n = re.subn(open_pat, "", html)
                if n:
                    changed.append(f"{what} link removed ({n}: site.json names nothing for it)")
        # A copied page's card tag names the picture somebody drew for the site it came from, at that
        # site's address. Restated when this site names a card of its own; otherwise the two tags are
        # taken out, because a preview showing another site's branded card is a false statement about
        # who is speaking.
        card_tags_here = []
        # og:image, its width/height/alt companions and the twitter equivalent describe one picture, so
        # they travel together or not at all. Orphan width/height tags next to no image are the kind of
        # detail only a crawler notices.
        card_probes = (r'(?is)[ \t]*<meta\s+(?:property|name)="(?:og|twitter):image(?::[a-z]+)?"'
                       r'\s+content="[^"]*"\s*/?>[ \t]*\n?')
        card_tags_here = re.findall(card_probes, html)
        if card_tags_here:
            if card_cfg:
                html = re.sub(r'(?is)(<(?:meta)\s+(?:property|name)="(?:og|twitter):image"\s+content=")[^"]*(")',
                              lambda m, v=card_cfg: m.group(1) + v + m.group(2), html)
                changed.append(f"card image -> {card_cfg}")
            else:
                html, n = re.subn(card_probes, "", html)
                changed.append(f"card image tags removed, all {n} of them "
                               "(this site has no card of its own)")
        # The name, in prose. A copied page may still say "X is an experimental project..." in a
        # sentence app.js replaces at runtime — a reader with script never reads it, a crawler, a link
        # preview and a no-JS browser all do. Only the name itself is touched: the old one is known
        # exactly, the new one is known exactly, and the sentence around it is not ours to rewrite.
        if restate_body:
            for old in sorted(x for x in replaced if x and x.strip()):
                parts = re.split(r"(?is)(<script\b.*?</script>|<style\b.*?</style>)", html)
                hit = 0
                for i, chunk in enumerate(parts):
                    if i % 2:
                        continue        # a script or style block: its strings belong to the code

                    def _text_only(m, _old=old, _new=name):
                        nonlocal hit
                        seg = m.group(1)
                        if _old in seg:
                            hit += seg.count(_old)
                            return ">" + seg.replace(_old, _new) + "<"
                        return m.group(0)

                    parts[i] = re.sub(r">(.*?)<", _text_only, chunk)
                if hit:
                    html = "".join(parts)
                    changed.append(f"prose naming the copied site ({old!r} → {name!r}) x{hit}")
        return html, changed, replaced
    touched, notes = [], []
    # The identities this build had to replace. If a comment block in a copied robots.txt names one of
    # them, that block belongs to the site the template came from, not to this one.
    foreign_names = set()
    # Every identity string this site owns, in every language it writes its identity in. A site called
    # both "Peace Paths" and "נתיבי השלום" must not have its own robots.txt judged foreign because the
    # copied page happened to use the other one of its names.
    own_words = set()
    for _key in ("name", "tagline", "description"):
        _val = cfg.get(_key)
        if isinstance(_val, dict):
            own_words.update(str(v).strip().lower() for v in _val.values() if str(v).strip())
        elif _val:
            own_words.add(str(_val).strip().lower())
    for fname in ("index.html", "404.html"):
        path = os.path.join(out_dir, fname)
        if not os.path.exists(path):
            continue
        html = io.open(path, encoding="utf-8").read()
        if "{{" not in html:
            # A marker-free page is either another site's finished front end, or this site's own. The
            # difference decides whether the body's identity slots and footer links may be touched: a
            # deployment's own page keeps its own donation, repository and contact links even when its
            # site.json names nothing for them. Decided by what the page calls itself, in any language
            # the site writes its name in.
            calls_itself = []
            for probe in (r"(?is)<title>(.*?)</title>",
                          r'(?is)<meta\s+property="og:site_name"\s+content="([^"]*)"',
                          r'(?is)<[^>]*id="logoText"[^>]*>([^<]*)<'):
                m = re.search(probe, html)
                if m and (m.group(1) or "").strip():
                    calls_itself.append(m.group(1).strip())
            restate_body = bool(calls_itself) and any(
                not any(w in s.lower() or s.lower() in w for w in own_words) for s in calls_itself)
            html, changed, replaced = rewrite_identity(html, restate_body=restate_body)
            # The strings themselves cannot be mapped back to keys — a copied page has no markers — so
            # this is said out loud instead of guessed at. It matters because a reader with JavaScript
            # sees this site's language while a crawler, a link preview and a no-JS browser see the
            # language of whoever wrote the page.
            unwanted = [(_HEBREW, "Hebrew"), (_ARABIC, "Arabic")]
            unwanted = [(rng, nm) for rng, nm in unwanted if nm.lower() not in langs]
            if unwanted:
                wrong = [t for t in _text_nodes(html)
                         if any(_in_script(t, rng) for rng, _ in unwanted)]
                if wrong:
                    notes.append(
                        f"{fname}: {len(wrong)} static string(s) are in a language this site does not "
                        f"publish — e.g. {wrong[0][:34]!r}. app.js replaces most of them at runtime, so "
                        "a reader sees this site's language while a crawler, a link preview and a no-JS "
                        "browser see the copied page's. Edit app/translations.json, or build from the "
                        "engine's template, to fix it properly.")
            # What the copied page used to call itself. A comment block naming one of those is the old
            # site's prose; a comment naming this site's own name is not, which is why the deployment's
            # own robots.txt — whose old and new names are the same string — is never rewritten.
            foreign_names.update(x for x in replaced
                                 if x and not any(w in x.lower() or x.lower() in w
                                                  for w in own_words))
            if changed:
                io.open(path, "w", encoding="utf-8", newline="").write(html)
                touched.append(fname)
                notes.append(f"{fname}: identity fields taken from site.json "
                             f"({', '.join(changed)})")
            if restate_body:
                gone = []
                for cand in ("og.png", "og-card.png", "og-quoted.png"):
                    p = os.path.join(out_dir, cand)
                    if card_cfg and (card_cfg.endswith("/" + cand) or card_cfg == cand):
                        continue        # this site named this picture: it is the site's own
                    if os.path.exists(p):
                        try:
                            os.remove(p)
                            gone.append(cand)
                        except OSError:
                            pass
                if gone:
                    notes.append(
                        f"{', '.join(gone)} removed from the deploy tree: that picture belongs to the "
                        "site this frontend came from, and a preview of this site must not show it. "
                        "pt build cannot draw one — put a 1200x630 image named og.png in the site's "
                        "app/, or name one with og_image in site.json.")
                elif not card_cfg:
                    notes.append("this site has no social-card image, so its link previews will show "
                                 "no picture: add a 1200x630 og.png to the site's app/, or name one "
                                 "with og_image in site.json")
            continue
        # A checkout with no feeds configured must not publish "Data from 0 sources": the count
        # sentence is dropped rather than zeroed. app.js writes the real number from feedsStatus the
        # moment one exists, so this only affects the static page a crawler reads.
        if feeds == 0:
            needle = ('<p>{{T:footerDataBefore}}<span id="feedCount">{{FEED_COUNT}}</span> '
                      '{{T:footerDataAfter}}</p>')
            if needle in html:
                html = html.replace(needle, '<p>{{T:footerDataNoCount}}</p>')
        for marker, val in values.items():
            html = html.replace(marker, val)
        html = tkey_marker(html)
        left = []
        i = html.find("{{")
        while i != -1:
            j = html.find("}}", i)
            left.append(html[i:j + 2] if j != -1 else html[i:i + 24])
            i = html.find("{{", i + 2)
        if left:
            _die(f"{fname}: markers left in the built page ({', '.join(left)}) — the template asks "
                 "for something site.json does not provide")
        for rng, script_name in ((_HEBREW, "Hebrew"), (_ARABIC, "Arabic")):
            if default in ("he",) and script_name == "Arabic":
                continue
            if default in ("ar",) and script_name == "Hebrew":
                continue
            bad = [txt for txt in _text_nodes(html) if _in_script(txt, rng)]
            if bad and default not in ("he", "ar"):
                _die(f"{fname}: static {script_name} text in the shell of a site whose default "
                     f"language is {default!r}: {bad[:3]}")
        io.open(path, "w", encoding="utf-8", newline="").write(html)
        touched.append(fname)
    # robots.txt travels as a template too. A Sitemap line naming someone else's domain is
    # how a new site begins telling crawlers about the site its template came from, so the
    # line is filled from site.json, or commented out when the site has no base_url yet.
    robots = os.path.join(out_dir, "robots.txt")
    if os.path.exists(robots):
        text = io.open(robots, encoding="utf-8", newline="").read()
        if "{{BASE_URL}}" in text:
            if base:
                text = text.replace("{{BASE_URL}}", base)
            else:
                text = text.replace(
                    "Sitemap: {{BASE_URL}}/sitemap.xml",
                    "# Sitemap: set base_url in site.json and an absolute URL appears here")
            io.open(robots, "w", encoding="utf-8", newline="").write(text)
            touched.append("robots.txt")
        else:
            lines, rewrote = text.splitlines(), False
            for i, line in enumerate(lines):
                if not line.strip().lower().startswith("sitemap:"):
                    continue
                want = ("Sitemap: " + base + "/sitemap.xml") if base else \
                    "# Sitemap: set base_url in site.json and an absolute URL appears here"
                if line.strip() != want.strip() and (base or not line.startswith("#")):
                    lines[i] = want
                    rewrote = True
            # Comments are not directives. A copied file's comment block explains why *its* site wants
            # to be crawled, and a new site has no business telling crawlers someone else's purpose. The
            # block is replaced only when it names an identity this build just replaced, and the
            # directives around it are kept exactly as they were.
            hits = [ln for ln in lines if ln.strip().startswith("#")
                    and any(x.lower() in ln.lower() for x in foreign_names)]
            if hits:
                # Directives and the space around them are kept as they were; only the comment lines go.
                mine = [ln for ln in lines if not ln.strip().startswith("#")]
                head = [f"# {name}" + (f" \u2014 {tagline}" if tagline else ""),
                        "# This is a public record of sourced developments: read it, cite it, index it.",
                        "# Every /s/<tracker> page is one trail of those developments, made to be "
                        "linked to."]
                lines = head + mine
                rewrote = True
                notes.append("robots.txt: this site's own words in the comments; the copied file's "
                             "directives kept as they were")
            if rewrote:
                io.open(robots, "w", encoding="utf-8", newline="").write(
                    "\n".join(lines) + ("\n" if text.endswith("\n") else ""))
                touched.append("robots.txt")
                notes.append("robots.txt: the Sitemap line now names this site, not whoever wrote "
                             "the template")
    for note in notes:
        print("       " + note)
    return touched
WIZARD_AGGREGATOR = "https://news.google.com/rss/search?q={q}&hl={hl}&gl={gl}&ceid={ce}:{cl}"
# Which locale of the aggregator to ask, per published language: a query feed in the wrong locale
# returns the wrong country's press, and a site that publishes Arabic should not be built on
# English-language coverage of its own subject.
WIZARD_LOCALES = {"en": ("en", "US", "US", "en"), "he": ("he", "IL", "IL", "he"),
                  "ar": ("ar", "IL", "IL", "ar")}
# A candidate is recommended when it answers and at least this share of the headlines it published
# carry a word of the subject. The bar was set from a real subject against real feeds: a broad
# newspaper's general section carried the subject in roughly one headline in twenty, a trade paper in
# one in four, and a query feed built from the subject's own words in most of them. The first version
# counted how many of the subject's words appeared anywhere in the sample, and it was wrong in both
# directions: a general paper looked on-subject because two of the words turned up somewhere, and a
# scoped trade paper looked off-subject because its own vocabulary differs. Measured per headline, the
# number says what it looks like it says.
WIZARD_KEEP_ITEM_SHARE = 0.15
WIZARD_FEED_HINT = re.compile(r"(\.rss$|\.xml$|/feed\b|/rss\b|action/rss)", re.I)

# Hosts that publish no feed a tracker can read, by class so the filter can be argued with. Measured,
# not guessed: a metasearch for "Red Sea port railway news" returned 17 results, eight of them
# WhatsApp, Meta and Wikipedia links, and six trade publishers.
WIZARD_SEARCH_SKIP = {
    "sharing link": ("web.whatsapp.com", "faq.whatsapp.com", "whatsapp.com", "wa.me"),
    "social profile": ("facebook.com", "fb.com", "meta.com", "instagram.com", "twitter.com",
                       "x.com", "tiktok.com", "linkedin.com", "pinterest.com", "t.me",
                       "telegram.org"),
    "video host": ("youtube.com", "youtu.be", "vimeo.com", "dailymotion.com"),
    "encyclopedia": ("wikipedia.org", "wikihow.com", "britannica.com"),
    "forum": ("reddit.com", "quora.com", "medium.com", "trustpilot.com"),
}

# A document, not a page: it cannot advertise a feed, and fetching it costs whatever the file weighs.
# Measured on the first real run of this step — two of the twenty kept URLs were PDFs.
WIZARD_SEARCH_DOC = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".zip", ".epub")


def _search_noise(host, url=""):
    """Why a search result is not a publisher, or '' when it may be one."""
    if not host:
        return "no host"
    if url.lower().split("?")[0].endswith(WIZARD_SEARCH_DOC):
        return "document, not a page"
    for reason, names in WIZARD_SEARCH_SKIP.items():
        for n in names:
            if host == n or host.endswith("." + n):
                return reason
    return ""
def _host_of_url(url):
    from urllib.parse import urlparse
    return (urlparse(str(url)).netloc or str(url)).replace("www.", "")
def _slugify(text):
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    s = re.sub(r"-{2,}", "-", s)[:38]
    return s if re.match(r"^[a-z0-9][a-z0-9-]{1,38}$", s) else ""
def _title_from_subject(text):
    words = [w for w in re.split(r"[^A-Za-z0-9]+", text or "") if w]
    return " ".join(w[:1].upper() + w[1:] for w in words[:5]).strip()
def _wizard_search_template(args):
    """Where the wizard's search comes from. --search-url beats PT_SEARCH_URL, and which one answered
    is printed, because a run that searched on its own and a run that used a configured endpoint are
    different facts about the same site."""
    load_env(quiet=True)
    tpl = ((getattr(args, "search_url", None) or "").strip()
           or (os.environ.get("PT_SEARCH_URL") or "").strip())
    if tpl:
        print("   search endpoint: " + tpl
              + ("  (--search-url)" if (getattr(args, "search_url", None) or "").strip()
                 else "  (PT_SEARCH_URL in the environment)"))
    return tpl


def _wizard_answers(path):
    if not path:
        return {}
    try:
        data = json.load(io.open(path, encoding="utf-8"))
    except Exception as e:                                       # noqa: BLE001
        _die(f"--answers {path}: {e}")
    if not isinstance(data, dict):
        _die(f"--answers {path}: expected a JSON object of answers")
    return data
# The two scripts this engine can tell apart, and which of a site's languages covers them.
SCRIPT_RANGES = {"Hebrew": ("֐", "׿"),
                 "Arabic": ("؀", "ۿ")}
LANG_SCRIPT = {"he": "Hebrew", "ar": "Arabic"}
def _wizard_script_of(text):
    """Which of those scripts a headline is written in; None means a script the wizard cannot name."""
    for name, (lo, hi) in SCRIPT_RANGES.items():
        if any(lo <= ch <= hi for ch in text):
            return name
    return None
def _wizard_script_blind(samples, words):
    """True when counting headline words cannot judge this source at all: its headlines are written
    in a script none of the subject's words are in, so a 0% is blindness, not a verdict. Measured on
    the live site (peace-paths, 2026-12-17): ~10% of articles are non-Latin-script and rising, and a
    Hebrew publisher scored 0% against an English subject — the gate threw away ~10% of the evidence
    base for a reason that was not a reason. A source counts as blind when more than half of its
    headlines are in a script the subject's words are not written in."""
    if not samples or not words:
        return False
    wsc = set()
    for w in words:
        if any("a" <= c <= "z" for c in w):
            wsc.add("Latin")
        if any("\u0590" <= c <= "\u05ff" for c in w):
            wsc.add("Hebrew")
        if any("\u0600" <= c <= "\u06ff" for c in w):
            wsc.add("Arabic")
    blind = n = 0
    for s in samples:
        s = str(s)
        sc = _wizard_script_of(s)
        if sc is None and any(("a" <= c <= "z") or ("A" <= c <= "Z") for c in s):
            sc = "Latin"
        if sc is None:
            continue                            # digits and punctuation are not a headline to judge
        n += 1
        if sc not in wsc:
            blind += 1
    return n > 0 and blind * 2 > n
def _wizard_relevance(row, words):
    """What share of what this source published carried the subject that was asked for.
    Counted per headline, not per word of the subject. "Does this source ever carry my subject" is a
    question about the source's output, and a paper that runs the subject once a week answers it
    honestly with a low number. Counting how many subject words appear somewhere in a sample answered
    a different question, and could not tell a scoped trade paper from a general one.
    """
    samples = [str(s).lower() for s in (row.get("samples") or [])]
    if not samples:
        return 0.0, 0
    if not words:
        return 1.0, len(samples)
    hits = [s for s in samples if any(x in s for x in words)]
    return round(len(hits) / len(samples), 3), len(hits)
def _wizard_web_search(queries, limit=6):
    """Pages and feeds a search on this machine can find for the subject.

    Two providers, neither needing a vendor key, and the engine never sends the subject anywhere else:

      * `PT_SEARCH_URL` — a metasearch endpoint that answers JSON, which is what a self-hosted SearXNG
        does with `format=json`. `{query}` in the template is replaced with the query; `--search-url`
        overrides it for one run.
      * a `websearch` wrapper on PATH, answering `--json <query> -n <limit>`.

    Which one answered is printed, because "the wizard searched" and "the wizard used the endpoint I
    configured" are different claims. With neither, that is said out loud and the operator names
    publishers instead — the query feeds are built either way, since they need no search at all.

    One page per site is kept: a search answer is a sample of a site, and feed discovery starts at a
    homepage anyway. Hosts that publish no feed a tracker can read are dropped with their reason counted
    in front of the operator, and listed at the end in case one of them is actually theirs.
    """
    exe = shutil.which("websearch")
    tpl = (getattr(_wizard_web_search, "url_template", None)
           or os.environ.get("PT_SEARCH_URL") or "").strip()
    if tpl and "{query}" not in tpl:
        print(f"  \u26a0 the search endpoint has no {{query}} placeholder in it, so it is not used: {tpl}")
        tpl = ""
    # A configured endpoint is an instruction; a binary on PATH is an accident of installation. The
    # one that ran is printed either way, because "the wizard searched" is not the claim most people
    # think they are making.
    provider = "PT_SEARCH_URL" if tpl else ("websearch (on PATH)" if exe else "")
    if tpl:
        exe = None
    if not provider:
        print("  no web search on this machine (looked for PT_SEARCH_URL and a `websearch` wrapper on "
              "PATH) \u2014 name publisher pages or feeds yourself; the query feeds below are built "
              "either way")
        return [], []
    print(f"  searching with: {provider}"
          + (f"  {tpl}" if provider == "PT_SEARCH_URL" else ""))
    pages, feeds = [], []
    seen_hosts, seen_feeds, dropped = set(), set(), {}
    for q in queries:
        data = None
        try:
            if exe:
                p = subprocess.run([exe, "--json", q, "-n", str(limit)], capture_output=True,
                                   text=True, encoding="utf-8", errors="replace", timeout=90)
                data = json.loads(p.stdout or "{}")
            else:
                import urllib.request
                from urllib.parse import quote as _quote
                req = urllib.request.Request(
                    tpl.replace("{query}", _quote(q, safe="")),
                    headers={"User-Agent": "papertrail pt wizard search",
                             "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=45) as resp:
                    data = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as e:                                   # noqa: BLE001
            print(f"  \u26a0 search for {q!r} failed: {type(e).__name__}: {str(e)[:120]}")
            continue
        if not isinstance(data, dict):
            print(f"  \u26a0 search for {q!r} did not answer in JSON")
            continue
        rows = data.get("results") or data.get("web") or []
        got, this_run = 0, {}
        p0, f0 = len(pages), len(feeds)          # per-query counts, not running totals
        for r in rows:
            if not isinstance(r, dict):
                continue
            url = (r.get("url") or r.get("link") or r.get("href") or "").strip()
            if not url.startswith("http"):
                continue
            got += 1
            host = _host_of_url(url)
            why = _search_noise(host, url)
            if why:
                dropped[why] = dropped.get(why, 0) + 1
                this_run[why] = this_run.get(why, 0) + 1
                continue
            if WIZARD_FEED_HINT.search(url):
                # Already a feed: no discovery needed, so the per-site rule does not apply to it. This
                # is where a second language edition of a publisher survives a search answer.
                if url in seen_feeds:
                    continue
                seen_feeds.add(url)
                feeds.append(url)
            else:
                if host in seen_hosts:
                    continue
                seen_hosts.add(host)
                pages.append(url)
        skipped = sum(this_run.values())
        print(f"  searched {q!r}: {got} result(s) \u2192 {len(pages) - p0} page(s), "
              f"{len(feeds) - f0} feed(s) kept"
              + (f", {skipped} dropped ({', '.join(f'{k}\u00d7{v}' for k, v in
                                                  sorted(this_run.items(), key=lambda x: -x[1]))})"
                 if skipped else ""))
    if dropped:
        print("  why they were dropped, in case one of those classes is yours: "
              + ", ".join(f"{k}\u00d7{v}" for k, v in sorted(dropped.items(), key=lambda x: -x[1])))
    return pages, feeds


def _wizard_aggregator_feeds(queries, lang):
    """Query feeds from a public news aggregator, built from the subject's own words."""
    from urllib.parse import quote
    hl, gl, ce, cl = WIZARD_LOCALES.get(lang, (lang, "US", "US", "en"))
    rows = []
    for q in queries:
        rows.append([f"News search — {q}",
                     WIZARD_AGGREGATOR.format(q=quote(q), hl=hl, gl=gl, ce=ce, cl=cl)])
    return rows
def _pipeline_call(*argv, out=False, env=None):
    """Ask the pipeline a question, in this checkout, and hand back what it said.
    The endpoint is handed down rather than read from a file: the wizard may be told about one on the
    command line while there is still no site directory to keep it in a .env.
    """
    argv = [sys.executable, os.path.join(ROOT, "ai-analyze-prod.py")] + list(argv)
    child = dict(os.environ, **env) if env else None
    if not out:
        return subprocess.call(argv, env=child), "", ""
    p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", cwd=ROOT, timeout=900, env=child)
    return p.returncode, p.stdout or "", p.stderr or ""
def _echo(stdout):
    for ln in stdout.splitlines():
        if ln.strip():
            print(f"   {ln}")
class Wizard:
    """The questions a new site has to answer, asked in one place, in one order.
    Two readers need this: a person who has never seen the engine and wants a page about their
    subject by the end of it, and a checker that has to drive the same flow with no terminal. So
    every question is one call to `ask`, and `ask` either reads a terminal or reads the answers file
    — never two code paths that could drift apart.
    """
    def __init__(self, answers, interactive=True):
        self.answers = answers
        self.interactive = interactive
        self.source = {}
    def ask(self, key, prompt, default=None, required=False, is_list=False):
        if key in self.answers and self.answers[key] not in (None, "", []):
            value = self.answers[key]
            shown = ", ".join(value) if is_list and isinstance(value, list) else value
            print(f"   · {prompt} {shown}   (answers file)")
            self.source[key] = "answers file"
            return value
        if not self.interactive:
            if default is None:
                _die(f"no answer for {key!r} and no terminal to ask in. Put \"{key}\" in the "
                     f"answers file, or run this in a terminal.")
            shown = ", ".join(default) if is_list and isinstance(default, list) else default
            print(f"   · {prompt} {shown}   (default)")
            self.source[key] = "default"
            return default
        suffix = "" if is_list or default is None else f" [{default}]"
        while True:
            try:
                raw = input(f"   {prompt}{suffix}: ").strip()
            except EOFError:
                _die(f"the terminal closed before answering {key!r} — re-run with "
                     f"--yes (defaults and the answers file) or --answers FILE")
            if not raw and default is not None:
                self.source[key] = "default"
                return default
            if not raw and required:
                print("     this one is needed — the site cannot be built without it")
                continue
            if is_list:
                items = [x.strip() for x in re.split(r"[,;]", raw) if x.strip()]
                if items or not required:
                    return items
                continue
            return raw
def _plain_ns(**kw):
    """The arguments one `pt` command needs when the wizard calls it in-process instead of spawning
    itself. Every attribute a handler reads is here with a neutral default, so a wizard call cannot
    hand a command a half-built view of the world."""
    base = {"site": None, "json": False, "out": None, "dry_run": False, "fast": False,
            "daily": False, "skip_upload": False, "fetch_only": False, "rest": []}
    base.update(kw)
    return argparse.Namespace(**base)
def cats_now(slug):
    """The trackers a site has right now, read out of its own directory."""
    try:
        data = json.load(io.open(os.path.join(ROOT, "sites", slug, "categories.json"),
                                 encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:                                            # noqa: BLE001
        return []
def cmd_wizard(args):
    """One guided flow: a subject, its sources, and a site built on top of them.
    The order is deliberate. Sources are found and *measured* before a single site file is written,
    because the cheapest moment to learn that a subject has no feedable sources is before anyone has
    written categories for it. Then the trackers are proposed from headlines the probe just fetched,
    so a new site's spine is grounded in what its sources actually publish rather than in a guess
    made cold. Publishing stays a human decision: this command never touches Cloudflare.
    """
    # A person at a terminal is asked; a scripted run is not. --interactive forces the questions even
    # with a pipe for stdin, which is how a wrapper or a checker drives the same code path a human
    # walks through, and --yes forces the other way.
    interactive = args.interactive or (sys.stdin is not None and sys.stdin.isatty() and not args.yes)
    w = Wizard(_wizard_answers(args.answers), interactive=interactive)
    if not interactive:
        print("   (not a terminal, or --yes: every question is answered from the answers file and "
              "the defaults, and a missing required answer stops the run rather than guessing)")
    slug0 = args.slug or str(w.answers.get("slug") or "") or "site"
    work = os.path.join(ROOT, ".state", f"wizard-{slug0}")
    os.makedirs(work, exist_ok=True)
    print("\nwhat this builds")
    print("  a page about one subject, rebuilt from the sources you approve: feeds in, the model")
    print("  sorts what matters, and the site publishes trackers, milestones and who reported what.")
    print("  Six questions: the subject, where it will live, which sources to read, which trackers")
    print("  to follow, whether to run it now, and what to build. Nothing is published from here.\n")
    # ── 1. the subject, and the name a reader will see ──
    print("1. what is this site about?")
    subject = w.ask("subject", "the subject in one line:", required=True)
    name = w.ask("name", "what should it be called in front of readers?",
                 default=_title_from_subject(subject) or "My Tracker")
    slug = args.slug or w.ask("slug", "the short id used in URLs (lower case, hyphens):",
                              default=_slugify(name) or _slugify(subject) or "site")
    if not re.match(r"^[a-z0-9][a-z0-9-]{1,38}$", slug):
        _die(f"{slug!r} cannot be a URL segment — lower case letters, digits and single hyphens")
    tail = subject[:60].strip().rstrip(".")
    tagline = w.ask("tagline", "one line under the name:", default=f"what actually changed on {tail}")
    languages = w.ask("languages", "which languages will it publish? (comma separated):",
                      default=["en"], is_list=True)
    langs = [x.strip().lower() for x in (languages if isinstance(languages, list)
                                         else str(languages).split(",")) if x.strip()]
    for lang in langs:
        if not re.match(r"^[a-z]{2,3}$", lang):
            _die(f"language {lang!r} is not a two- or three-letter code")
    base_url = w.ask("base_url", "where will it be published? (absolute URL; change it any time)",
                     default=f"https://{slug}.pages.dev")
    if base_url and not base_url.startswith(("http://", "https://")):
        _die(f"base_url {base_url!r} must be absolute — https://…")
    print(f"\n   ✓ {name} — sites/{slug} — {', '.join(langs)} — {base_url or 'not set yet'}")
    # ── 2. sources: what the operator knows, what a search finds, and what the subject's words query ──
    print("\n2. where will it read from?")
    print("   Name publishers you already trust; the engine looks for the feeds those pages")
    print("   advertise, and adds query feeds built from your subject's own words.")
    known = w.ask("urls", "publisher pages or feed URLs you know (comma separated):",
                  default=[], is_list=True)
    given_pages, given_feeds = [], []
    for u in known:
        (given_feeds if WIZARD_FEED_HINT.search(u) else given_pages).append(u)
    queries = w.ask("queries", "words to search the news for (comma separated):", default=[subject])
    queries = [q for q in (queries if isinstance(queries, list) else str(queries).split(","))
               if q.strip()]
    found_pages, found_feeds = [], []
    if not args.no_web:
        _wizard_web_search.url_template = _wizard_search_template(args)
        found_pages, found_feeds = _wizard_web_search(queries[:2])
    given_hosts = {_host_of_url(u) for u in given_pages}
    # A search hit for a publisher the operator already named is not a new source, and a search
    # tool's tenth hit is usually noise. Both are cut before anything is fetched.
    found_pages = [u for u in found_pages if _host_of_url(u) not in given_hosts]
    pages = list(dict.fromkeys(given_pages + found_pages))[:12]
    candidates = list(given_feeds) + list(found_feeds)
    if pages:
        pages_file = os.path.join(work, "pages.json")
        json.dump(pages, io.open(pages_file, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        cand_file = os.path.join(work, "feeds-from-pages.json")
        print(f"   looking for feeds advertised by {len(pages)} page(s)...")
        rc, out, err = _pipeline_call("--find-feeds", pages_file, "--find-feeds-out", cand_file, out=True)
        _echo(out)
        if rc == 5:
            print("   none of those pages advertised a feed — the query feeds may still carry it")
        elif rc == 0 and os.path.exists(cand_file):
            for row in json.load(io.open(cand_file, encoding="utf-8")).get("feeds", []):
                candidates.append(row)
        elif err.strip():
            print(f"   ⚠ {err.strip()[:200]}")
    if not args.no_search_feeds and str(w.answers.get("search_feeds", True)).lower() != "false":
        candidates += _wizard_aggregator_feeds(queries, langs[0])
    else:
        print("   the aggregator query feeds are switched off, so the list is only what the operator "
              "named and what those pages advertise")
    from urllib.parse import urlsplit
    rows, seen, used = [], set(), set()
    for row in candidates:
        if isinstance(row, str):
            row = [_host_of_url(row), row]
        url = str(row[1]).strip()
        if not url or url in seen:
            continue
        seen.add(url)
        label = str(row[0] or _host_of_url(url)).strip() or _host_of_url(url)
        if label in used:
            # Two sections of one publisher arrive under one name, and the probe report is keyed by
            # name: a collision would attach one feed's measurements to both of them, and the
            # operator would see one source where there are two. The path says which one it is, and
            # a counter behind it catches the case where even the paths match.
            tail = [x for x in urlsplit(url).path.split("/") if x]
            base = f"{label} / {'/'.join(tail[-2:]) or 'root'}"
            label, round_number = base, 1
            while label in used:
                round_number += 1
                label = f"{base} #{round_number}"
        used.add(label)
        rows.append([label, url])
    if not rows:
        _die("no candidate sources at all — name a publisher page or a feed URL next time")
    cand_path = os.path.join(work, "candidates.json")
    json.dump(rows, io.open(cand_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"   {len(rows)} candidate source(s) to measure")
    words = [x for x in re.findall(r"[a-z\u0590-\u05ff\u0600-\u06ff]{4,}", subject.lower())][:10]
    report_path = os.path.join(work, "probe-report.json")
    report = None
    if args.no_probe:
        print("\n   ⚠ --no-probe: none of these were fetched, so all of them are kept blind.")
        scored = [{"n": i, "name": r[0], "url": r[1], "items": -1, "relevance": 1.0, "hits": 0,
                   "oldest": "?", "keep": True, "fresh": -1, "general": False,
                   "sampled": 0, "scoped": False} for i, r in enumerate(rows, 1)]
    else:
        print("\n   probing each one with the fetcher a real run would use...")
        rc, out, err = _pipeline_call("--probe-feeds", cand_path, "--probe-json", report_path, out=True)
        _echo(out)
        if os.path.exists(report_path):
            report = json.load(io.open(report_path, encoding="utf-8"))
        if rc == 3 or not report or not report.get("answered"):
            print("\n   ✗ not one candidate gave a single item. Either this subject has no feedable")
            print("     sources, or this machine cannot reach them.")
            again = w.ask("retry", "add more sources and start over? [y/N]:", default="n")
            if str(again).strip().lower().startswith("y"):
                _die('re-run with "urls" in the answers file (or a terminal) carrying more sources')
            _die("nothing to build on: a site with no reachable source publishes nothing")
        by_name = {str(r.get("name")): r for r in report.get("feeds", [])}
        scored = []
        for i, row in enumerate(rows, 1):
            measured = by_name.get(row[0]) or {}
            items = measured.get("entries", 0)
            relevance, hits = _wizard_relevance(measured, words)
            blind = _wizard_script_blind(measured.get("samples") or [], words)
            sampled = len(measured.get("samples") or [])
            scoped = any(x in (row[0] + " " + row[1]).lower() for x in words)
            fresh = int(measured.get("fresh") or 0)
            # A blind source is kept, not rejected: the word count cannot judge it, so the model's
            # later scope judgement decides it. That is the whole of W9 — the gate stops throwing
            # away evidence it cannot see.
            on_subject = bool(words) and not blind and relevance >= WIZARD_KEEP_ITEM_SHARE
            keep = items > 0 and fresh > 0 and (not words or blind or on_subject or scoped)
            general = items > 0 and fresh > 0 and not keep and not blind
            scored.append({"n": i, "name": row[0], "url": row[1], "items": items, "fresh": fresh,
                           "relevance": relevance, "hits": hits, "sampled": sampled,
                           "scoped": scoped, "blind": blind, "keep": keep, "general": general,
                           "oldest": measured.get("oldest") or "?"})
    print(f"\n   {'#':>3} {'items':>6} {'in 7 days':>10}  {'carries the subject':>19}  "
          f"{'furthest back':>13}  source")
    for r in sorted(scored, key=lambda r: (-(r["items"] > 0), -r["fresh"], -r["relevance"],
                                           -r["items"], r["name"])):
        verdict = ("unmeasured" if r.get("blind")
                   else "keep" if r["keep"] and r["relevance"] >= WIZARD_KEEP_ITEM_SHARE
                   else "keep: scoped" if r["keep"]
                   else "keep: general" if r["general"]
                   else "no answer" if r["items"] == 0
                   else "stale" if r["items"] and not r["fresh"] else "off-subject")
        rel = (" " * 6 if r["items"] < 0 else "unmeasured" if r.get("blind")
               else f"{r['relevance']:6.0%} ({r['hits']}/{r['sampled']})")
        fresh = f"{'blind':>10}" if r["items"] < 0 else f"{r['fresh']:>10}"
        print(f"   {r['n']:>3} {r['items']:>6} {fresh}  {rel:>19}  {r['oldest']:>13}  "
              f"{r['name'][:40]:40}  {verdict}")
    print(f"   keep = it answers, it offered something inside the last 7 days (the window a run")
    print(f"   reads), and at least {WIZARD_KEEP_ITEM_SHARE:.0%} of the headlines it published carried a")
    print("   word of the subject — or the subject's own words are in the feed's name or URL, which is")
    print("   what a query feed built from your words looks like.")
    print("   keep: general = it is fresh but did not show your subject in its headlines. A general")
    print("   paper is still a source: the model judges every row's scope, and measured better at that")
    print("   than a word count. It is a smaller site's fallback, not its first choice.")
    print("   stale = it answers, and nothing in it is recent enough for a run to read.")
    measured_rows = [r for r in scored if r["items"] > 0]
    blind_rows = [r for r in measured_rows if r.get("blind")]
    if blind_rows:
        print()
        print(f"   note: {len(blind_rows)} of these sources publish in a script your subject's words")
        print("   are not written in, so counting headline words cannot judge them — a 0% there is")
        print("   blindness, not a verdict. They are kept as unmeasured rather than thrown away: the")
        print("   model judges every row's scope later, in any language the site publishes. To judge")
        print("   them here, describe the subject in the language its press writes in.")
    nonblind = [r for r in measured_rows if not r.get("blind")]
    if words and nonblind and all(r["relevance"] == 0 for r in nonblind):
        print()
        print("   note: none of the sources written in your subject's own language put a word of it")
        print("   into a headline. For those that is a real off-subject signal, not blindness — but")
        print("   the model still judges every row's scope later, and a general paper is a fallback,")
        print("   not a first choice.")
    keep = w.ask("keep", "which sources should it read? (numbers, `all`, `recommended`):",
                 default="recommended")
    keep = str(keep).strip().lower()
    if keep.startswith("rec"):
        keep_rows = [r for r in scored if r["keep"]]
        if not keep_rows and [r for r in scored if r.get("general")]:
            keep_rows = [r for r in scored if r.get("general")]
            print(f"\n   none of these sources carries your subject in its own headlines. What is left")
            print(f"   is {len(keep_rows)} general source(s) that are fresh: kept, on the understanding")
            print("   that the model's scope judgement is what will keep this site about your subject.")
            print("   If that turns out to be too noisy, the answer is a publication that covers the")
            print("   subject, not a wider filter — add it with a later run of this wizard.")
        if not keep_rows:
            print("\n   nothing met the bar. That has two ordinary explanations: the sources you")
            print("   named carry this subject rarely, or the subject is narrower than anything these")
            print("   feeds publish. Either way the choice is yours, not the machine's.")
            if w.interactive:
                keep = str(w.ask("keep", "which sources should it read? (numbers, or `all`):",
                                 required=True)).strip().lower()
            elif [r for r in scored if r["items"] > 0]:
                keep_rows = sorted([r for r in scored if r["items"] > 0],
                                   key=lambda r: (-r["items"], -r["relevance"]))[:6]
                print(f"   no terminal to ask in, so the {len(keep_rows)} source(s) with the most items")
                print("   are kept — none of them proved they carry the subject.")
                print(f"   subject. Edit sites/{slug}/rss-feeds.json before the first run if you know")
                print("   better ones.")
            else:
                _die("no candidate answered at all: there is nothing for this site to read")
    elif keep.startswith("all") or keep == "":
        # `all` means every source the operator named, including one that failed its probe: a feed
        # that was unreachable for one minute is still a source, and a run will retry it and report
        # it if it stays silent. What this command refuses is a site with *no* source at all.
        keep_rows = list(scored)
        silent = [r for r in keep_rows if report is not None and r["items"] == 0]
        if silent:
            print(f"   `all` keeps {len(silent)} source(s) that gave no answer when probed; every run "
                  f"will retry them and report them if they stay silent")
    else:
        want = {int(x) for x in re.findall(r"\d+", keep)}
        keep_rows = [r for r in scored if r["n"] in want]
    if not keep_rows:
        _die("no sources kept — there is nothing for this site to read")
    feeds_path = os.path.join(work, "rss-feeds.json")
    json.dump([[r["name"], r["url"]] for r in keep_rows], io.open(feeds_path, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print(f"   ✓ {len(keep_rows)} source(s) selected")
    # A source whose script the site does not publish is not a matter of taste. The engine translates
    # out of English into the published languages; it never translates a source's own language into
    # English, and every word-based measure above is blind to a script it does not cover. Such a site
    # would read headlines it cannot show its readers, and the trackers it is handed would not match
    # them. This is said after the choice, because the choice is what makes it true.
    published_scripts = {LANG_SCRIPT.get(x, "Latin") for x in langs}
    foreign = {}
    for row in keep_rows:
        if row["items"] > 0:
            samples = (by_name.get(row["name"], {}) or {}).get("samples") or []
            for script in {x for x in (_wizard_script_of(str(sp)) for sp in samples)
                           if x and x not in published_scripts}:
                foreign.setdefault(script, []).append(row["name"])
    if foreign:
        print()
        for script, who in sorted(foreign.items()):
            print(f"   ⚠ {len(who)} of the sources this site will read publish in {script}, and this")
            print("   site does not publish that language. Two mechanical consequences, not an opinion")
            print("   about quality: the subject measure above cannot see those headlines, and neither")
            print("   can a tracker's keywords; and the engine translates out of English into your")
            print("   languages, not from a source's language into English. Either add")
            print(f"   {script.lower()} to the languages this site publishes, or read sources that write in a")
            print("   language it does:")
            for name in who[:4]:
                print(f"        · {name}")
            print("   (now is cheaper than later: the payload starts accumulating at the first run)")
    # ── 3. the trackers, proposed from the headlines the probe just fetched ──
    # The proposal must read the sources the operator kept, not every candidate that was probed: the
    # ones just marked off-subject would otherwise water down the evidence the trackers are learned
    # from, and the operator would be handed trackers for somebody else's news.
    propose_report = report_path
    if report is not None:
        keep_names = {r["name"] for r in keep_rows}
        kept = [r for r in report.get("feeds", []) if str(r.get("name")) in keep_names]
        if kept:
            kept_path = os.path.join(work, "probe-report-kept.json")
            json.dump({"feeds": kept,
                       "answered": sum(1 for r in kept if r.get("entries")),
                       "entries": sum(int(r.get("entries") or 0) for r in kept)},
                      io.open(kept_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            propose_report = kept_path
            print(f"   the trackers will be learned from the {len(kept)} source(s) you kept, not from "
                  "every candidate that was probed")
    endpoint = args.llama_url or os.environ.get("LLAMA_CPP_URL")
    categories_file = None
    if args.no_ai or str(w.answers.get("trackers", "ai")).strip().lower() == "placeholder":
        print("\n3. trackers: writing a placeholder, as asked — you will edit categories.json")
    elif not endpoint:
        print(f"\n3. trackers: no AI endpoint, so a placeholder is written and you edit "
              f"sites/{slug}/categories.json yourself")
    else:
        print("\n3. proposing the trackers to follow, from the headlines the sources just published...")
        proposed = os.path.join(work, "categories.json")
        rc, out, err = _pipeline_call("--propose-categories-from", propose_report, "--subject", subject,
                                      "--categories-out", proposed, out=True,
                                      env={"LLAMA_CPP_URL": endpoint})
        _echo(out)
        if rc == 0 and os.path.exists(proposed):
            categories_file = proposed
        else:
            print("   ⚠ nothing usable came back; a placeholder will be written instead")
    # ── 4. write the site ──
    print(f"\n4. creating sites/{slug}")
    rc = cmd_new(argparse.Namespace(slug=slug, name=name, tagline=tagline, description=subject,
                                    languages=",".join(langs), default_language=langs[0],
                                    base_url=base_url, feeds=feeds_path, no_probe=True,
                                    template=args.template, force=bool(args.force), json=False,
                                    categories=categories_file, llama_url=args.llama_url,
                                    probe_note=(f"the {len(keep_rows)} source(s) written into this "
                                                f"site were fetched first: "
                                                f"{sum(1 for r in keep_rows if r['items'] > 0)} of "
                                                f"them answered")))
    if rc:
        return rc
    # ── 5. the first run, which is the only backfill this site will ever get ──
    site_dir = os.path.join(ROOT, "sites", slug)
    if args.skip_run or not w.answers.get("run", True):
        print(f"\n5. skipped the first run. When you are ready: python pt.py run --site {slug} "
              "--daily --skip-upload")
    else:
        print(f"\n5. first run — read what the sources hold, write {slug}'s payload")
        if not endpoint:
            print("   no AI endpoint: using the keyword prior, which classifies without a model")
        rc = cmd_run(_plain_ns(site=slug, daily=True, skip_upload=True, fetch_only=(not endpoint)))
        payload = os.path.join(site_dir, "app", "data.json")
        if os.path.exists(payload):
            data = json.load(io.open(payload, encoding="utf-8"))
            sols = data.get("solutions", [])
            n = sum(len(s.get("events", [])) for s in sols)
            if n == 0:
                blank = [c.get("id") for c in cats_now(slug) if not c.get("keywords")]
                if blank:
                    print("   nothing was published because the trackers are a placeholder with no")
                    print("   keywords: the keyword prior cannot tell this subject's news from anyone")
                    print("   else's, so every row it fetched was set aside. Either write")
                    print(f"   sites/{slug}/categories.json yourself, or run this wizard with")
                    print("   --llama-url <endpoint> so the trackers are proposed from the headlines")
                    print("   your own sources published, and run again.")
                else:
                    print("   the sources answered, but the trackers' keywords matched no headline:")
                    print(f"   widen the keywords in sites/{slug}/categories.json, or run with an AI")
                    print("   endpoint so the model, not the keyword list, decides what belongs here.")
            print(f"   ✓ {len(sols)} tracker(s), {n} event row(s) in "
                  f"{os.path.relpath(payload, ROOT)}")
    # ── 6. the tree a host would serve ──
    print(f"\n6. building the deploy tree for {slug}")
    cmd_build(_plain_ns(site=slug))
    print("\nwhat to do next")
    print(f"   look at it:  python pt.py serve --site {slug} --port 8770")
    print(f"   read/edit:   sites/{slug}/START-HERE.md, then categories.json and prompts.json")
    print("   version:     this site is engine-local — not a git repository, and this repository "
          "ignores `sites/`,")
    print("                so nothing in it is versioned. Make it a site carrying a pinned copy of the "
          "engine:")
    print(f"                python tools/papertrail-vendor.py --dest sites/{slug} --slug {slug} "
          f"--name \"{name}\" --languages {','.join(langs)} --tag <engine tag>")
    print(f"   publish:     1. create a Cloudflare KV namespace; put its id in sites/{slug}/.env")
    print(f"                2. create a git-integrated Pages project whose build command is "
          f"`python pt.py build --site {slug}`")
    print(f"                   and whose output directory is sites/{slug}/public")
    print(f"                3. bind that namespace to the Functions as `site_data`")
    print(f"                4. then `python pt.py run --site {slug} --daily` publishes as its last step")
    print(f"   keep it fed: a daily run, and a run every couple of hours in between. RSS reaches back")
    print(f"                about a week, so a week of stopped timers is a week of history this")
    print(f"                site never gets, and cannot be asked for later.")
    return 0
def _identity_map(value, langs, default_language=None):
    """One string, in the shape a site's identity fields take.
    The engine works in English, and an operator types their site's name in whatever language they
    happen to type in. So the words land under English *and* under every language the site publishes:
    a page that had to reach for a language it does not publish would show its reader a blank
    wordmark. Copying one wording under several codes is not a translation, and START-HERE says so in
    those words rather than letting it be discovered on the live page.
    """
    keys = ["en"] + [x for x in (langs or []) if x != "en"]
    if default_language and default_language not in keys:
        keys.append(default_language)
    return {k: value for k in keys if k}
def cmd_new(args):
    """Scaffold a site, and refuse to scaffold one that has nothing to read.
    Three things make this command exist. The first is honest ordering: a feed probe runs *before*
    any file is written, with the pipeline's own fetcher, because a subject with no feedable sources
    is not a site and the cheapest time to learn that is before an operator has written categories.
    The second is that a new site's memory must not be a shared memory: the scaffold gets its own
    .state, .locks and .env, and the .env carries an empty KV namespace id, because two sites writing
    one namespace overwrite each other's history. The third is a sentence no operator learns later:
    RSS does not reach back past the oldest item a feed offers, so the first run is the only backfill
    a site ever gets.
    Answers come as flags, never as prompts: `pt new` has to be runnable from a script, and a checker
    has to be able to assert what it said.
    """
    slug = (args.slug or "").strip()
    if not re.match(r"^[a-z0-9][a-z0-9-]{1,38}$", slug):
        _die(f"{slug!r} is not a usable slug — lower case letters, digits and single hyphens, "
             "2-39 characters. It becomes the /s/<id> path segment and the language-storage prefix.")
    if not args.name or not args.name.strip():
        _die("pt new needs --name: the page has to say who it is. "
             "pt new <slug> --name \"Quiet Ledger\" --feeds candidates.json")
    if not args.feeds:
        _die("pt new needs --feeds FILE: a site is its sources. Write the candidate feeds as "
             "rss-feeds.json rows ([name, url] or [name, url, tag, publisher]) and pass that file.")
    if not os.path.exists(args.feeds):
        _die(f"--feeds {args.feeds}: no such file")
    try:
        with open(args.feeds, encoding="utf-8") as f:
            feeds = json.load(f)
        if not isinstance(feeds, list) or not feeds:
            raise ValueError("expected a JSON list of [name, url] rows")
    except Exception as e:                                        # noqa: BLE001
        _die(f"--feeds {args.feeds}: {e}")
    langs = [x.strip() for x in (args.languages or "en").split(",") if x.strip()]
    for lang in langs:
        if not re.match(r"^[a-z]{2,3}$", lang):
            _die(f"language {lang!r} is not a 2-3 letter code")
    if len(set(langs)) != len(langs):
        _die(f"languages repeats one of {langs} — a language list is a set of published languages")
    target = os.path.join(ROOT, "sites", slug)
    if os.path.isdir(target) and os.listdir(target) and not args.force:
        _die(f"{os.path.relpath(target, ROOT)} already holds a site. Edit it, or pass --force to "
             "overwrite the configuration files this command writes (it never deletes the site).")
    # The site directory is made before the probe, not after it, so that the probe's record can live where
    # it is about. Three batteries on one machine each left `.state/probe-ptnew-quiet.json` behind in the
    # tree that happened to run them — the engine checkout and two live sites — a record of feeds that were
    # fetched once for a fixture site and then deleted. A record about a site belongs to that site: it is
    # the answer to "which feeds were checked when this site was made, and what did each say", and the
    # person who wants that answer is the site's operator, looking in the site.
    probe_report = None
    made_site_dir = not os.path.isdir(target)
    if made_site_dir:
        os.makedirs(target, exist_ok=True)

    def _abandon():
        """Remove the site directory only if this command created it and nothing of value is in it.
        `pt new` promises to leave no half-built site behind when the probe refuses, and this tree's rule is
        that a tool removes only what it can prove it placed: a directory that already held a site is never
        touched, and a directory holding something other than the probe record is left alone."""
        if not made_site_dir:
            return
        keep = []
        state = os.path.join(target, ".state")
        for root, _dirs, files in os.walk(target):
            for f in files:
                full = os.path.join(root, f)
                if os.path.dirname(full) == state:
                    continue                      # the probe record this very command wrote
                keep.append(os.path.relpath(full, target))
        if keep:
            print(f"  ℹ leaving {target} in place: it holds {', '.join(sorted(keep)[:4])}, "
                  "which this command did not write")
            return
        shutil.rmtree(target, ignore_errors=True)
        print(f"  ℹ removed the empty "
              f"{os.path.relpath(target, ROOT).replace(os.sep, '/')} again: the probe refused, "
              "and a half-built site is not a site")

    if not args.no_probe:
        report_path = os.path.join(target, ".state", f"probe-{slug}.json")
        os.makedirs(os.path.dirname(report_path), exist_ok=True)
        argv = [sys.executable, os.path.join(ROOT, "ai-analyze-prod.py"),
                "--probe-feeds", os.path.abspath(args.feeds), "--probe-json", report_path]
        rc = subprocess.call(argv)
        try:
            probe_report = json.load(open(report_path, encoding="utf-8"))
        except Exception:                                         # noqa: BLE001
            probe_report = None
        if rc == 3:
            _abandon()
            _die("none of these feeds gave a single item, so there is nothing to build a site on. "
                 "Fix the sources, or pass --force if you are sure they are reachable from the "
                 "machine that will run this site (this probe ran from here).")
        elif rc == 2:
            _abandon()
            _die("the probe could not read the feeds file — the site was not created")
    else:
        note = getattr(args, "probe_note", None)
        if note:
            print(f"  \u2139 {note}")
        else:
            print("\u26a0 --no-probe: the feeds were never fetched, so nothing here proves they answer. "
                  "A site with no reachable source publishes nothing.")
    os.makedirs(target, exist_ok=True)
    written = []
    def dump(name, obj):
        path = os.path.join(target, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
            f.write("\n")
        written.append(name)
    dump("site.json", {
        "schema_version": 1,
        "slug": slug,
        "name": _identity_map(args.name.strip(), langs, args.default_language),
        "tagline": _identity_map((args.tagline or "").strip(), langs, args.default_language),
        "description": _identity_map((args.description or args.tagline or "").strip(), langs,
                                     args.default_language),
        "base_url": (args.base_url or "").strip(),
        "languages": langs,
        "default_language": args.default_language or langs[0],
    })
    dump("rss-feeds.json", feeds)
    chosen, chosen_path = None, None
    if getattr(args, "categories", None):
        try:
            loaded = json.load(io.open(args.categories, encoding="utf-8"))
            chosen_path = args.categories
            if not isinstance(loaded, list) or not loaded:
                raise ValueError("expected a JSON list of trackers")
            for c in loaded:
                if not isinstance(c, dict) or not c.get("id") or not c.get("name"):
                    raise ValueError("a tracker has no id or no name")
            chosen = loaded
        except Exception as e:                                        # noqa: BLE001
            print(f"  ⚠ --categories {args.categories}: {e}; writing the placeholder instead")
    if chosen:
        dump("categories.json", chosen)
        print(f"  the trackers came from {os.path.relpath(chosen_path, ROOT)}: "
        f"{len(chosen)} of them, and the placeholder was not written")
    else:
        starter = [{"id": slug + "-subject", "name": {"en": args.name.strip()},
                "description": {"en": (args.description or args.tagline or "").strip()},
                    "keywords": [],
                    "phases": ["proposals", "agreement", "implementation"]}]
        dump("categories.json", starter)
        print(f"   ⚠ {slug}-subject is a placeholder: open sites/{slug}/categories.json and write "
              f"the trackers")
    tmpl_app = os.path.abspath(args.template or os.path.join(ROOT, "app"))
    tmpl_fn = os.path.join(ROOT, "functions")
    if not os.path.isdir(tmpl_app):
        _die(f"--template {tmpl_app}: no frontend to copy")
    shutil.copytree(tmpl_app, os.path.join(target, "app"), dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("data.json", "solutions.json",
                                                  "health.json", ".wrangler"))
    if os.path.isdir(tmpl_fn):
        shutil.copytree(tmpl_fn, os.path.join(target, "functions"), dirs_exist_ok=True)
    else:
        print(f"\u26a0 {tmpl_fn} is missing — a site without Functions serves no data.json")
    env_path = os.path.join(target, ".env")
    if not os.path.exists(env_path):
        shared = {}
        if getattr(args, "llama_url", None):
            shared["LLAMA_CPP_URL"] = "LLAMA_CPP_URL=" + args.llama_url
        root_env = os.path.join(ROOT, ".env")
        if os.path.exists(root_env):
            for line in open(root_env, encoding="utf-8"):
                for key in ("LLAMA_CPP_URL", "AI_MODEL"):
                    if line.startswith(key + "="):
                        shared[key] = line.strip()
        env_lines = [
            "# this site's deployment config — never committed",
            "# the AI endpoint is usually shared by every site on this machine:",
            (shared.get("LLAMA_CPP_URL") or "LLAMA_CPP_URL=http://localhost:8080"),
            (shared.get("AI_MODEL") or "# AI_MODEL=  \u2014 left unset, the pipeline asks the endpoint what it serves"),
            "# a KV namespace of its own: two sites in one namespace overwrite each other's memory",
            "CLOUDFLARE_KV_NAMESPACE_ID=",
            "CLOUDFLARE_PAGES_PROJECT=",
            "# the token and account id can be copied from the repository root's .env",
            "CLOUDFLARE_API_TOKEN=",
            "CLOUDFLARE_ACCOUNT_ID=",
        ]
        with open(env_path, "w", encoding="utf-8") as f:
            f.write("\n".join(env_lines) + "\n")
        try:
            os.chmod(env_path, 0o600)
        except OSError:
            pass
        written.append(".env")
    # The note a newcomer reads first has to describe the file they actually got. `pt new` writes a
    # placeholder tracker; the wizard hands over trackers a model proposed from this site's own
    # fetched headlines. Calling the second one a placeholder tells the operator to undo work that is
    # already evidence, and calling the first one a subject tells them there is nothing left to write.
    if chosen:
        sh_spine = [
            f"**categories.json** is the site's editorial spine. It holds the {len(chosen)} tracker(s)",
            f"proposed from what these sources published ({os.path.relpath(chosen_path, ROOT)}) —",
            "evidence, but not a decision you made. Narrow them to the processes you intend to follow,",
            "give each `keywords` (they are a prior for the classifier, not a filter), and set",
            "`frame` to `facet` for a tracker that reports a state rather than a process with stages.",
        ]
    else:
        sh_spine = [
            "**categories.json** is the site's editorial spine: one placeholder tracker is there because",
            "the pipeline needs a file, not because that is your subject. Name the processes you intend",
            "to follow, give each `keywords` (they are a prior for the classifier, not a filter), and set",
            "`frame` to `facet` for a tracker that reports a state rather than a process with stages.",
        ]
    start_here = "\n".join([
        f"# what to do before {slug} means anything", "",
        *sh_spine,
        "",
        "**prompts.json** (optional) is where a site's terms live. Without it the pipeline runs on",
        "generic prompts and warns, and the translator has no ban list for your subject's words —",
        "measured once: a translation ask with no term list produced the very calques the site would",
        "have to correct afterwards.",
        "",
        "**vocabulary.json** (optional) is the exclusion and alias list: terms that mark an article as",
        "off-topic, and outlets whose several names mean one publisher.",
        "",
        "**site.json** names the site in each language it publishes. The words you typed are copied"
        "under each of those codes so no page is ever blank; that is a placeholder, not a translation."
        " If your readers speak a language other than the one you typed in, write the name, tagline"
        "and description in their language yourself — a reader should not have to read a site"
        "that is named in somebody else's language.",
        "",
        "**your history starts today, and today is wider than it looks.** The probe above said how far",
        "back these feeds reach, and no feed reaches further. A daily pass reads `daily_window_days` of",
        "that — 7 by default, up to 30 — and `site.json → tuning` is where the key lives. Measured on a",
        "brand-new site: the same 5 sources published 1 event at 7 days and 6 events at 30, with",
        "nothing else changed. Widen it for the first pass and record that you did; after that the",
        "archive, not the window, is the history.",
        "",
        "**nothing here is versioned yet.** A site made inside the engine checkout lives under `sites/`,",
        "which the engine repository ignores, and it is not a repository of its own — so `git status`",
        "says nothing about these files. Make it a site carrying a pinned copy of the engine with:",
        "",
        f"    python tools/papertrail-vendor.py --dest sites/{slug} --slug {slug} \\",
        f"        --name \"{args.name.strip()}\" --languages {','.join(langs)} --tag <engine tag>",
        "",
        "That writes `ENGINE.lock`, and `python tools/run-checks.py` in the site then proves the pin",
        "against the bytes on disk.",
        "",
        "The shipped `*.example.json` files sit beside this note: copy whichever you need ("
        "`prompts.example.json` is the one that carries a site's terms) and edit the copy.",
        "",
    ])
    with open(os.path.join(target, "START-HERE.md"), "w", encoding="utf-8") as f:
        f.write(start_here)
    written.append("START-HERE.md")
    examples = [n for n in sorted(os.listdir(ROOT)) if n.endswith(".example.json")]
    carried = 0
    for n in examples:
        dst = os.path.join(target, n)
        if not os.path.exists(dst):
            shutil.copyfile(os.path.join(ROOT, n), dst)
            carried += 1
    if carried:
        print(f"  the shipped examples came along: {carried} .example.json file(s) \u2014 copy the one "
              "you need and edit it")
    # A first run should read this site's own files rather than the engine's compiled-in fallbacks. The
    # optional config therefore starts as a copy of the shipped example, in place, and `pt doctor` keeps
    # calling it "example only" until the operator edits it — which is the honest report, not a complaint.
    seeded = []
    for name in ("prompts.json", "vocabulary.json", "source-profiles.json", "stakeholders.json",
                 "taxonomy.json"):
        ex = os.path.join(target, name.replace(".json", ".example.json"))
        dst = os.path.join(target, name)
        if os.path.exists(ex) and not os.path.exists(dst):
            shutil.copyfile(ex, dst)
            seeded.append(name)
    if seeded:
        print(f"  seeded from the shipped example so a first run has files to read: {', '.join(seeded)}")
        print("  `pt doctor` will name each of those 'example only' until you write your own — that is a "
              "report, not a complaint")
    static = os.path.join(target, "app", "index.html")
    if os.path.exists(static):
        head = io.open(static, encoding="utf-8", errors="replace").read(4000)
        if "{{SITE_NAME}}" not in head:
            title = ""
            for line in head.split("\n"):
                if "<title>" in line:
                    title = line.strip()
                    break
            print(f"\u26a0 the frontend copied here is not a marker template: it is another site's "
                  f"finished page ({title or 'no <title>'}). The build rewrites the fields that carry "
                  "identity (title, social card, description, canonical, structured data, the robots "
                  "Sitemap line), but the footer links, UI strings, logo and fonts are still that "
                  "site's. In the engine repository `app/` is a marker template and this is not a "
                  "warning.")
    print(f"\n\u2728 sites/{slug} created ({len(written)} file(s) written, plus the copied frontend "
          "and functions)")
    print(f"   name: {args.name.strip()}   languages: {', '.join(langs)}   "
          f"feeds: {len(feeds)}")
    if probe_report:
        print(f"   evidence: {probe_report['answered']}/{len(probe_report['feeds'])} feeds answered, "
              f"{probe_report['entries']} items, oldest {probe_report['oldest']}")
        print(f"   the record of that probe is kept with the site: "
              f"{os.path.relpath(report_path, ROOT).replace(os.sep, '/')}")
    if chosen:
        print(f"   the trackers in categories.json were proposed from fetched headlines — evidence, "
              f"not yet your subject. Open sites/{slug}/categories.json and narrow them.")
    else:
        print("   edit START-HERE.md before running it: categories.json is a placeholder until you "
              "write your subject.")
    print("\nnext:")
    print(f"  1. python pt.py run --site {slug} --daily --skip-upload    # the only backfill you get")
    print(f"  2. python pt.py build --site {slug} && python pt.py serve --site {slug} --port 8770")
    print("  3. publish: create a KV namespace for this site, put its id in sites/"
          f"{slug}/.env, and bind it to the Pages project as `site_data`;")
    print(f"     the Pages project is git-integrated with output directory sites/{slug}/public "
          "(a git-integrated project can never become Direct Upload).")
    print(f"  4. this site is engine-local: it is not a git repository, and this repository ignores "
          "`sites/`,")
    print("     so none of its files are versioned yet. Make it its own site carrying a pinned copy of "
          "the engine:")
    print(f"     python tools/papertrail-vendor.py --dest sites/{slug} --slug {slug} "
          f"--name \"{args.name.strip()}\" --languages {','.join(langs)} --tag <engine tag>")
    if args.json:
        print(json.dumps({"slug": slug, "dir": os.path.relpath(target, ROOT), "written": written,
                          "languages": langs, "feeds": len(feeds),
                          "probe": probe_report,
                          "probeRecord": (os.path.relpath(report_path, ROOT).replace(os.sep, "/")
                                          if not args.no_probe else None)},
                         ensure_ascii=False, indent=1))
    return 0
def cmd_build(args):
    site = resolve_site(args)
    cfg = site_config(site)
    src = os.path.join(site["dir"], "app")
    fns = os.path.join(site["dir"], "functions")
    if not os.path.isdir(src):
        _die(f"{src}: a site's frontend directory is missing")
    out = build_dir(site, cfg, args.out)
    runtime = {"data.json", "solutions.json", "health.json", ".wrangler"}
    if args.dry_run:
        print(f"would build {os.path.relpath(src, ROOT)} + "
              f"{os.path.relpath(fns, ROOT) if os.path.isdir(fns) else 'no functions/'}")
        print(f"       → {out}")
        print("       excluding runtime state: " + ", ".join(sorted(runtime)))
        return 0
    if os.path.isdir(out):
        shutil.rmtree(out)
    # The deploy tree's root is the site root: index.html has to sit where Cloudflare serves from.
    shutil.copytree(src, out, dirs_exist_ok=True, ignore=shutil.ignore_patterns(*runtime))
    total, files = 0, 0
    if os.path.isdir(fns):
        shutil.copytree(fns, os.path.join(out, "functions"))
    for base, _dirs, names in os.walk(out):
        for n in names:
            total += os.path.getsize(os.path.join(base, n))
            files += 1
    print(f"built {files} files, {total/1024:.0f} KB → {out}")
    rendered = render_shell(out, cfg, site["dir"])
    if rendered:
        print(f"       shell rendered from site.json: {', '.join(rendered)}")
    missing = [n for n in ("index.html", "app.js", "styles.css", "translations.json",
                           "_headers", "_routes.json", "robots.txt")
               if not os.path.exists(os.path.join(out, n))]
    if missing:
        _die(f"the tree is missing deployable files that should be there: {', '.join(missing)}")
    if os.path.exists(os.path.join(out, "data.json")):
        _die("the build copied runtime state into the deploy tree; data.json is served from KV")
    if os.path.exists(os.path.join(out, "health.json")):
        _die("the build copied the run report into the deploy tree; /health.json belongs to the "
             "Function, and a static copy there would be a second, quieter source of truth")
    for needed in ("functions/data.json.js", "functions/health.json.js", "functions/s/[id].js",
                   "functions/sitemap.xml.js"):
        if not os.path.exists(os.path.join(out, needed.replace("/", os.sep))):
            _die(f"{needed} is missing from the built tree")
    print("  frontend, functions, headers, routes and robots present; runtime state excluded")
    return 0
def cmd_serve(args):
    site = resolve_site(args)
    cfg = site_config(site)
    out = build_dir(site, cfg, args.out)
    if not os.path.isdir(out):
        _die(f"{out} has not been built — run `pt build --site {cfg['_slug']}` first")
    payload = data_file(site)
    run_report = os.path.join(site["dir"], "app", "health.json")
    # The local server reads PP_* today. PT_* is the name the protocol is moving to (PLAN.md,
    # "Renames that are protocol, not prose"), so both are set for one release and the server
    # gains the PT_ spelling when it is next touched.
    env = dict(os.environ,
               PT_SERVE_DIR=out, PP_SERVE_DIR=out,
               PT_DATA_FILE=payload, PP_DATA_FILE=payload,
               PT_PORT=str(args.port), PP_PORT=str(args.port),
               PT_HEALTH_FILE=run_report if os.path.exists(run_report) else "",
               PP_HEALTH_FILE=run_report if os.path.exists(run_report) else "")
    return subprocess.call([sys.executable, os.path.join(ROOT, "test", "dev-serve.py")], env=env)
def cmd_run(args):
    site = resolve_site(args)
    cfg = site_config(site)
    env = dict(os.environ)
    if site["layout"].startswith("sites/"):
        # One process, one site: the pipeline reads its config, state, locks and local payload
        # from this directory, while its code stays in the engine checkout. The KV namespace
        # comes from this site's own .env, which is what keeps two sites from writing the same
        # memory.
        env["PT_SITE_DIR"] = site["dir"]
    mode = "--daily" if args.daily else "--fast"
    argv = [sys.executable, os.path.join(ROOT, "ai-analyze-prod.py"), mode]
    if args.skip_upload:
        argv.append("--skip-upload")
    if args.fetch_only:
        argv.append("--fetch-only")
    if site["layout"].startswith("sites/"):
        print(f"site directory: {os.path.relpath(site['dir'], ROOT)} \u2014 config, state and "
              "payload are read and written there")
        sys.stdout.flush()                                  # before the child writes to the same pipe
    if args.dry_run:
        print("would run: " + " ".join(argv))
        return 0
    return subprocess.call(argv, env=env)
def cmd_settings(args):
    """`pt settings` — the engine's own answer about this site: identity, knobs, ranges, verdicts.

    `pt` adds nothing to the answer and reformats none of it. It points the engine at the right site
    directory and shows what the engine said. A wrapper that re-types a settings report becomes a second
    description of the settings, and a second description is what drifted in the admin panel's
    Auto-Update tab: three interval boxes describing a schedule that lived in unit files elsewhere.
    """
    site = resolve_site(args)
    env = dict(os.environ)
    if site["layout"].startswith("sites/"):
        env["PT_SITE_DIR"] = site["dir"]
        line = (f"site directory: {os.path.relpath(site['dir'], ROOT)} \u2014 the settings read are "
                "the ones in that directory")
        # --json keeps stdout pure JSON, so the notice goes where a notice belongs in that mode.
        # Either way it is written and flushed before the child speaks: a parent that buffers prints
        # its own line after the answer it was meant to introduce.
        (sys.stderr if args.json else sys.stdout).write(line + "\n")
        sys.stderr.flush()
        sys.stdout.flush()
    argv = [sys.executable, os.path.join(ROOT, "ai-analyze-prod.py"), "--settings"]
    if args.json:
        fd, out = tempfile.mkstemp(prefix="pt-settings-", suffix=".json")
        os.close(fd)
        argv += ["--settings-out", out]
        try:
            rc = subprocess.call(argv, env=env,
                                 stdout=subprocess.DEVNULL if not args.verbose else None)
            if os.path.exists(out):
                sys.stdout.write(io.open(out, encoding="utf-8").read())
            else:
                print("the engine wrote no report; its own sentences above say why")
        finally:
            try:
                os.remove(out)
            except OSError:
                pass
        return rc
    return subprocess.call(argv, env=env)


def cmd_translations(args):
    """`pt translations` — what the translation cache remembers, and which decisions to forget.

    The engine owns the cache and the answers about it, so this command adds no arithmetic of its own: it
    points the pipeline at the right site directory and passes the selection through. Asking is the default;
    removal needs `--drop`, because a cache entry is a published sentence's past and dropping thousands of
    them re-writes a site's voice.
    """
    site = resolve_site(args)
    env = dict(os.environ)
    if site["layout"].startswith("sites/"):
        env["PT_SITE_DIR"] = site["dir"]
        print(f"site directory: {os.path.relpath(site['dir'], ROOT)} \u2014 the cache read is the one in "
              "that directory")
        sys.stdout.flush()
    argv = [sys.executable, os.path.join(ROOT, "ai-analyze-prod.py"), "--translations"]
    if args.term:
        argv += ["--term", args.term]
    if args.lang:
        argv += ["--lang", args.lang]
    if args.stale_config:
        argv.append("--stale-config")
    if getattr(args, "unlabelled", False):
        argv.append("--unlabelled")
    if args.drop:
        argv.append("--drop")
    if getattr(args, "json", False):
        # --json keeps stdout pure JSON, so the engine's prose sentences go to the terminal and the object
        # is streamed here — the same arrangement `pt settings` uses.
        fd, out = tempfile.mkstemp(prefix="pt-translations-", suffix=".json")
        os.close(fd)
        argv += ["--translations-out", out]
        try:
            rc = subprocess.call(argv, env=env)
            if os.path.exists(out):
                sys.stdout.write(io.open(out, encoding="utf-8").read())
            else:
                print("the engine wrote no report; its own sentences above say why")
        finally:
            try:
                os.remove(out)
            except OSError:
                pass
        return rc
    return subprocess.call(argv, env=env)


def cmd_publish(args):
    """Report what a publish would write. The write itself belongs to the pipeline: it holds the
    lock, snapshots the previous payload and writes health last."""
    site = resolve_site(args)
    cfg = site_config(site)
    df = data_file(site)
    if not os.path.exists(df):
        _die(f"{df}: nothing published from this checkout — run `pt run` first")
    try:
        payload = json.load(open(df, encoding="utf-8"))
    except Exception as e:                                   # noqa: BLE001
        _die(f"{df}: {e}")
    sols = payload.get("solutions", [])
    events = sum(len(s.get("events", [])) for s in sols)
    kb = os.path.getsize(df) / 1024
    print(f"{cfg['_slug']}: {len(sols)} trackers, {events} inline event rows, {kb:.0f} KB local payload")
    keys = ["data.json", "data.json.prev (the previous payload is snapshotted first)",
            "health.json (the run report; a local run also leaves it at <site>/app/health.json)"]
    keys += [f"events/{s['id']}.json  ({len(s.get('events', []))} inline rows; the archive is "
             f"stored separately)" for s in sols]
    print("would write:")
    for k in keys:
        print(f"  {k}")
    if args.dry_run:
        print("\ndry run: nothing was written. Publishing runs inside the pipeline, which takes the "
              "lock, snapshots the last good payload and writes health last.")
        return 0
    _die("pt does not write to KV. Run `pt run --daily` (or --fast): the pipeline publishes as its "
         "last two stages.", code=3)


def cmd_calibrate(args):
    """Benchmark the configured endpoint with a fixed fixture battery, and print the numbers.

    Ask A7: the engine's thresholds are still one deployment's measurements, and a future reader
    should not mistake today's tuning for tuning measured across sites. This answers a smaller,
    honest question about the endpoint that is configured: can it answer the engine's standard asks
    at all, how fast, and does its JSON hold together. A fixture benchmark, not the real workload —
    thresholds still want measurement against live traffic (the A/B harnesses are where that
    happens). It reads the endpoint from this checkout's .env, the way `pt doctor` does.
    """
    url = (os.environ.get("LLAMA_CPP_URL") or "").rstrip("/")
    model = (os.environ.get("AI_MODEL") or "").strip()
    if not url:
        print("no endpoint configured — set LLAMA_CPP_URL (and AI_MODEL) in this checkout's .env "
              "to calibrate")
        return 1
    if not model:
        try:
            req = urllib.request.Request(url + "/v1/models", headers={"User-Agent": "papertrail pt"})
            with urllib.request.urlopen(req, timeout=8) as r:
                names = [m.get("id") for m in json.loads(r.read().decode()).get("data", [])]
            model = names[0] if names else ""
        except Exception:                                       # noqa: BLE001
            model = ""
    if not model:
        print(f"{url} answered but named no model — set AI_MODEL to the one you want measured")
        return 1
    # The engine's standard asks, small and fixed: a structured classification answer, a bare
    # translation, and a structured prose answer. JSON mode on the two structured ones, because
    # that is how the pipeline asks them.
    fixtures = [
        ("classify", True,
         "You classify a news article. Answer with one JSON object and nothing else: "
         "{\"relevant\": true, \"category\": \"politics\"}. "
         "Article: \"The senate passed a budget deal late Tuesday.\""),
        ("translate", False,
         "Translate the following English news line into Hebrew. Output ONLY the translation: "
         "\"The plan was cancelled after the vote.\""),
        ("prose", True,
         "Write one sentence summarising this development: \"Two sides agreed to a ceasefire.\" "
         "Answer with a JSON object and nothing else: {\"summary\": \"...\"}."),
    ]
    print(f"calibrating {model} at {url}")
    print(f"  {'ask':9} {'secs':>6} {'tok/s':>7} {'json':>5}  first chars")
    clean = 0
    for name, want_json, prompt in fixtures:
        body = {"model": model, "messages": [{"role": "user", "content": prompt}],
                "max_tokens": 300, "temperature": 0.0}
        if want_json:
            body["response_format"] = {"type": "json_object"}
        req = urllib.request.Request(
            url + "/v1/chat/completions", data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "papertrail pt calibrate"})
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                resp = json.loads(r.read().decode("utf-8"))
            dt = time.time() - t0
            content = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            ct = (resp.get("usage") or {}).get("completion_tokens")
            tps = f"{ct / dt:.1f}" if ct and dt > 0 else "—"
            if want_json:
                try:
                    json.loads(content)
                    mark = "ok"; clean += 1
                except Exception:                               # noqa: BLE001
                    mark = "BAD"
            else:
                mark = "ok" if content.strip() else "EMPTY"
                clean += 1 if content.strip() else 0
            print(f"  {name:9} {dt:6.1f} {tps:>7} {mark:>5}  {content[:36]!r}")
        except Exception as e:                                 # noqa: BLE001
            print(f"  {name:9} {time.time() - t0:6.1f} {'—':>7} {'ERR':>5}  {e}")
    print(f"\n  {clean}/{len(fixtures)} fixture asks answered cleanly. This measures the endpoint "
          "against a fixed fixture, not your real workload — it tells you the GPU is answering and "
          "its JSON holds, not whether a threshold is right.")
    return 0


def main():
    ap = argparse.ArgumentParser(prog="pt", description=__doc__.splitlines()[2],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    # --json belongs to the subcommand a person types, not before it: `pt sites --json`.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="machine-readable output")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("sites", help="what this checkout holds", parents=[common])
    p = sub.add_parser("doctor", help="can this machine run that site", parents=[common])
    p.add_argument("--site")
    p = sub.add_parser("check", help="the offline battery")
    p.add_argument("rest", nargs="*")
    p = sub.add_parser("wizard", help="one guided flow: a subject, its sources, a new site",
                       parents=[common])
    p.add_argument("--slug", help="the site id (default: derived from the name it is given)")
    p.add_argument("--answers", help="JSON file of answers, so the flow can run with no terminal")
    p.add_argument("--interactive", action="store_true",
                   help="ask every question even when stdin is not a terminal")
    p.add_argument("--yes", action="store_true",
                   help="never ask: answer from the answers file and the defaults, and stop rather "
                        "than guess a required answer")
    p.add_argument("--llama-url", help="the AI endpoint to write into the new site's .env")
    p.add_argument("--template", help="which frontend to copy (default: this checkout's app/)")
    p.add_argument("--no-web", action="store_true", help="do not search the web for sources")
    p.add_argument("--search-url",
                   help="a metasearch endpoint that answers JSON, with {query} in it — e.g. "
                        "https://searx.example/search?q={query}&format=json; PT_SEARCH_URL in .env is "
                        "the same thing without the flag")
    p.add_argument("--no-search-feeds", action="store_true",
                   help="do not add the aggregator query feeds built from the subject's words")
    p.add_argument("--no-probe", action="store_true", help="do not fetch the candidates first")
    p.add_argument("--no-ai", action="store_true", help="write a placeholder categories.json")
    p.add_argument("--skip-run", action="store_true", help="scaffold without doing the first run")
    p.add_argument("--force", action="store_true",
                   help="overwrite config files in an existing site directory")
    p = sub.add_parser("new", help="create a site, after checking its feeds answer", parents=[common])
    p.add_argument("slug")
    p.add_argument("--name", help="what the site is called in front of readers")
    p.add_argument("--tagline")
    p.add_argument("--description")
    p.add_argument("--languages", help="published languages, comma separated (default: en)")
    p.add_argument("--default-language")
    p.add_argument("--base-url", help="where the site will be served from, absolute")
    p.add_argument("--feeds", help="JSON file of candidate feeds, as rss-feeds.json rows")
    p.add_argument("--no-probe", action="store_true",
                   help="scaffold without fetching the feeds first (it will be stated loudly)")
    p.add_argument("--template", help="which frontend to copy (default: this checkout's app/)")
    p.add_argument("--force", action="store_true",
                   help="overwrite configuration files in an existing site directory")
    p.add_argument("--categories", help="a categories.json to install instead of the placeholder")
    p.add_argument("--llama-url", help="the AI endpoint to write into the new site's .env")
    p = sub.add_parser("build", help="assemble a site's deploy tree without deploying it")
    p.add_argument("--site")
    p.add_argument("--out")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("serve", help="local preview of a built tree")
    p.add_argument("--site")
    p.add_argument("--port", type=int, default=8766)
    p.add_argument("--out", help="which build tree to serve (default: the one pt build uses)")
    p = sub.add_parser("run", help="the pipeline, for one site")
    p.add_argument("--site")
    p.add_argument("--fast", action="store_true")
    p.add_argument("--daily", action="store_true")
    p.add_argument("--skip-upload", action="store_true")
    p.add_argument("--fetch-only", action="store_true",
                   help="the keyword prior only: no model needed, so a new site can be tried on a "
                        "machine without an AI endpoint")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("settings", help="what this site is, and which of its numbers have moved",
                       parents=[common])
    p.add_argument("--site")
    p.add_argument("--verbose", action="store_true",
                   help="with --json, keep the engine's own sentences as well as the report")
    p = sub.add_parser("translations",
                       help="what the translation cache remembers, and which of those decisions to forget",
                       parents=[common])
    p.add_argument("--site")
    p.add_argument("--term", metavar="WORD",
                   help="the cached decisions whose source or answer contains this word, in the language "
                        "the reader was shown it in")
    p.add_argument("--lang", metavar="CODE", help="one published language only")
    p.add_argument("--stale-config", action="store_true",
                   help="the decisions made under a translation ask this site no longer has")
    p.add_argument("--unlabelled", action="store_true",
                   help="the decisions written before cached decisions carried a label, so the rules that "
                        "made them are unknown")
    p.add_argument("--drop", action="store_true",
                   help="remove what matched; without it nothing is removed")
    p = sub.add_parser("publish", help="what a publish would write")
    p.add_argument("--site")
    p.add_argument("--dry-run", action="store_true", default=True)
    sub.add_parser("calibrate", help="benchmark the configured endpoint with a fixed fixture battery",
                   parents=[common])
    args = ap.parse_args()
    return {"sites": cmd_sites, "doctor": cmd_doctor, "check": cmd_check, "new": cmd_new,
            "wizard": cmd_wizard,
            "build": cmd_build, "serve": cmd_serve, "run": cmd_run, "settings": cmd_settings,
            "translations": cmd_translations, "publish": cmd_publish,
            "calibrate": cmd_calibrate}[args.cmd](args)
if __name__ == "__main__":
    sys.exit(main())
