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

import shutil

import subprocess

import sys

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

def load_env(quiet=False):

    """.env is the visible source of deployment config; it wins over a stale shell variable."""

    path = os.path.join(ROOT, ".env")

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

        _die("no site.json anywhere in this checkout. `pt new <slug>` (not yet implemented) or "

             "copy site.example.json to site.json")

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

    return {"state": os.path.join(STATE_DIR, slug), "lock": os.path.join(LOCKS_DIR, f"{slug}.lock")}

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

        for k in ("dir", "languages", "baseUrl", "state", "lock", "data.json", "lastUpdated"):

            if r.get(k) is not None:

                print(f"    {k:12} {r[k]}")

    return 0

def _last_updated(path):

    if not os.path.exists(path):

        return None

    try:

        return json.load(open(path, encoding="utf-8")).get("lastUpdated")

    except Exception:                                        # noqa: BLE001

        return "unreadable"

def cmd_doctor(args):

    site = resolve_site(args)

    cfg = site_config(site)

    load_env()

    problems, notes = [], []

    print(f"site {cfg['_slug']} — {site['layout']}  ({os.path.relpath(site['dir'], ROOT)})")

    print("\nconfig files")

    for name in CONFIG_FILES:

        real = os.path.join(site["dir"], name)

        example = os.path.join(site["dir"], name.replace(".json", ".example.json"))

        if os.path.exists(real):

            print(f"  ✓ {name}")

        elif os.path.exists(example):

            notes.append(f"{name} is only the shipped example — copy and edit it to track your own subject")

            print(f"  … {name}: example only ({os.path.relpath(example, ROOT)})")

        else:

            problems.append(f"{name} is missing and no example is present")

            print(f"  ✗ {name}: missing")

    print("\nenvironment (values are never printed)")

    for name in ENV_NAMES:

        v = os.environ.get(name)

        print(f"  {'✓' if v else '·'} {name}{' = set' if v else ' not set'}")

    if not os.path.exists(os.path.join(ROOT, ".env")):

        notes.append("no .env in this checkout — the pipeline reads config from it")

    if not os.environ.get("LLAMA_CPP_URL"):

        problems.append("LLAMA_CPP_URL is not set, so there is no AI endpoint to run against")

    if not os.environ.get("CLOUDFLARE_KV_NAMESPACE_ID"):

        notes.append("CLOUDFLARE_KV_NAMESPACE_ID unset — the pipeline will write data.json locally and refuse to publish")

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
        "{{ISSUES_URL}}": issues or (base + "/404" if base else "#"),
    }

    def tkey_marker(html):
        import re as _re
        return _re.sub(r"\{\{T:([A-Za-z0-9_]+)\}\}", lambda m: tkey(m.group(1)), html)

    touched = []
    for fname in ("index.html", "404.html"):
        path = os.path.join(out_dir, fname)
        if not os.path.exists(path):
            continue
        html = io.open(path, encoding="utf-8").read()
        if "{{" not in html:
            continue                       # the site brings its own shell; nothing to render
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
    return touched

def cmd_build(args):

    site = resolve_site(args)

    cfg = site_config(site)

    src = os.path.join(site["dir"], "app")

    fns = os.path.join(site["dir"], "functions")

    if not os.path.isdir(src):

        _die(f"{src}: a site's frontend directory is missing")

    out = build_dir(site, cfg, args.out)

    runtime = {"data.json", "solutions.json", ".wrangler"}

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

    # The local server reads PP_* today. PT_* is the name the protocol is moving to (PLAN.md,

    # "Renames that are protocol, not prose"), so both are set for one release and the server

    # gains the PT_ spelling when it is next touched.

    env = dict(os.environ,

               PT_SERVE_DIR=out, PP_SERVE_DIR=out,

               PT_DATA_FILE=payload, PP_DATA_FILE=payload,

               PT_PORT=str(args.port), PP_PORT=str(args.port))

    return subprocess.call([sys.executable, os.path.join(ROOT, "test", "dev-serve.py")], env=env)

def cmd_run(args):

    site = resolve_site(args)

    cfg = site_config(site)

    if site["layout"].startswith("sites/"):

        _die(f"the pipeline still expects one site per process; {cfg['_slug']} lives in "

             f"{os.path.relpath(site['dir'], ROOT)} and running it from there is M2 work. "

             "Until then: pt run --site <root slug>")

    mode = "--daily" if args.daily else "--fast"

    argv = [sys.executable, os.path.join(ROOT, "ai-analyze-prod.py"), mode]

    if args.skip_upload:

        argv.append("--skip-upload")

    if args.dry_run:

        print("would run: " + " ".join(argv))

        return 0

    return subprocess.call(argv)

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

    keys = ["data.json", "data.json.prev (the previous payload is snapshotted first)", "health.json"]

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

    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("publish", help="what a publish would write")

    p.add_argument("--site")

    p.add_argument("--dry-run", action="store_true", default=True)

    args = ap.parse_args()

    return {"sites": cmd_sites, "doctor": cmd_doctor, "check": cmd_check, "build": cmd_build,

            "serve": cmd_serve, "run": cmd_run, "publish": cmd_publish}[args.cmd](args)

if __name__ == "__main__":

    sys.exit(main())

