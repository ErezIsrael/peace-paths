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

        if os.path.exists(real):

            print(f"  ✓ {name}")

        elif os.path.exists(example):

            # Which files a run cannot start without is measured, not assumed: the pipeline dies
            # without categories.json and rss-feeds.json, so an example sitting in their place is a
            # mock subject or a mock source list, and that is a blocking problem, not a note. The
            # other files only change what the site says about sources, terms and wording.

            if name in ("categories.json", "rss-feeds.json"):

                problems.append(f"{name} is only the shipped example \u2014 a run would follow "

                                f"someone else's subject from someone else's sources; copy "

                                f"{os.path.relpath(example, ROOT)} and write your own")

                print(f"  ✗ {name}: only the shipped example ({os.path.relpath(example, ROOT)})")

            else:

                notes.append(f"{name} is only the shipped example \u2014 copy and edit it to track "

                             "your own subject")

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

    def rewrite_identity(html):
        """Fill the identity of a shell that carries no markers at all.

        A marker-free page is another site's finished front end — that is what a deployment
        repository keeps in `app/`. Its crawler-visible identity still has to say who *this* site is,
        or a built page hands every search engine and every link preview the site the template came
        from. So the fields that carry identity are rewritten from site.json: the title, the social
        card, the description, the canonical URL and the structured data. What this cannot fix is
        everything else — the footer links, the UI strings, the logo — which is why the command that
        copies such a template says so out loud.
        """
        changed = []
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
        # Structured data is regenerated rather than patched: a hand-written block names its own
        # site, and a promise about a site the page is not is worse than no block at all.
        new_html, n = re.subn(r'(?is)<script\s+type="application/ld\+json".*?</script>',
                              jsonld_block, html)
        if n:
            html = new_html
            changed.append(f"structured data x{n}")
        return html, changed

    touched, notes = [], []
    for fname in ("index.html", "404.html"):
        path = os.path.join(out_dir, fname)
        if not os.path.exists(path):
            continue
        html = io.open(path, encoding="utf-8").read()
        if "{{" not in html:
            # the site brings its own shell; its identity fields are still this site's business
            html, changed = rewrite_identity(html)
            if changed:
                io.open(path, "w", encoding="utf-8", newline="").write(html)
                touched.append(fname)
                notes.append(f"{fname}: identity fields taken from site.json "
                             f"({', '.join(changed)})")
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
            if rewrote:
                io.open(robots, "w", encoding="utf-8", newline="").write(
                    "\n".join(lines) + ("\n" if text.endswith("\n") else ""))
                touched.append("robots.txt")
                notes.append("robots.txt: the Sitemap line now names this site, not whoever wrote "
                             "the template")
    for note in notes:
        print("       " + note)
    return touched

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

    probe_report = None

    if not args.no_probe:

        report_path = os.path.join(ROOT, ".state", f"probe-{slug}.json")

        os.makedirs(os.path.dirname(report_path), exist_ok=True)

        argv = [sys.executable, os.path.join(ROOT, "ai-analyze-prod.py"),

                "--probe-feeds", os.path.abspath(args.feeds), "--probe-json", report_path]

        rc = subprocess.call(argv)

        try:

            probe_report = json.load(open(report_path, encoding="utf-8"))

        except Exception:                                         # noqa: BLE001

            probe_report = None

        if rc == 3:

            _die("none of these feeds gave a single item, so there is nothing to build a site on. "

                 "Fix the sources, or pass --force if you are sure they are reachable from the "

                 "machine that will run this site (this probe ran from here).")

        elif rc == 2:

            _die("the probe could not read the feeds file — the site was not created")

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

        "name": {"en": args.name.strip()},

        "tagline": {"en": (args.tagline or "").strip()},

        "description": {"en": (args.description or args.tagline or "").strip()},

        "base_url": (args.base_url or "").strip(),

        "languages": langs,

        "default_language": args.default_language or langs[0],

    })

    dump("rss-feeds.json", feeds)

    starter = [{"id": slug + "-subject", "name": {"en": args.name.strip()},

                "description": {"en": (args.description or args.tagline or "").strip()},

                "keywords": [], "phases": ["proposals", "agreement", "implementation"]}]

    dump("categories.json", starter)

    tmpl_app = os.path.abspath(args.template or os.path.join(ROOT, "app"))

    tmpl_fn = os.path.join(ROOT, "functions")

    if not os.path.isdir(tmpl_app):

        _die(f"--template {tmpl_app}: no frontend to copy")

    shutil.copytree(tmpl_app, os.path.join(target, "app"), dirs_exist_ok=True,

                    ignore=shutil.ignore_patterns("data.json", "solutions.json", ".wrangler"))

    if os.path.isdir(tmpl_fn):

        shutil.copytree(tmpl_fn, os.path.join(target, "functions"), dirs_exist_ok=True)

    else:

        print(f"\u26a0 {tmpl_fn} is missing — a site without Functions serves no data.json")

    env_path = os.path.join(target, ".env")

    if not os.path.exists(env_path):

        shared = {}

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

    start_here = "\n".join([

        f"# what to do before {slug} means anything", "",

        "**categories.json** is the site's editorial spine: one placeholder tracker is there because",

        "the pipeline needs a file, not because that is your subject. Name the processes you intend",

        "to follow, give each `keywords` (they are a prior for the classifier, not a filter), and set",

        "`frame` to `facet` for a tracker that reports a state rather than a process with stages.",

        "",

        "**prompts.json** (optional) is where a site's terms live. Without it the pipeline runs on",

        "generic prompts and warns, and the translator has no ban list for your subject's words —",

        "measured once: a translation ask with no term list produced the very calques the site would",

        "have to correct afterwards.",

        "",

        "**vocabulary.json** (optional) is the exclusion and alias list: terms that mark an article as",

        "off-topic, and outlets whose several names mean one publisher.",

        "",

        "**your history starts today.** The probe above reported how far back these feeds reach, and",

        "no feed reaches further. Run a daily pass now: it is the only backfill this site will get.",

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

    print("   edit START-HERE.md before running it: categories.json is a placeholder until you "

          "write your subject.")

    print("\nnext:")

    print(f"  1. python pt.py run --site {slug} --daily --skip-upload    # the only backfill you get")

    print(f"  2. python pt.py build --site {slug} && python pt.py serve --site {slug} --port 8770")

    print("  3. publish: create a KV namespace for this site, put its id in sites/"

          f"{slug}/.env, and bind it to the Pages project as `site_data`;")

    print(f"     the Pages project is git-integrated with output directory sites/{slug}/public "

          "(a git-integrated project can never become Direct Upload).")

    if args.json:

        print(json.dumps({"slug": slug, "dir": os.path.relpath(target, ROOT), "written": written,

                          "languages": langs, "feeds": len(feeds),

                          "probe": probe_report}, ensure_ascii=False, indent=1))

    return 0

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

    if args.dry_run:

        print("would run: " + " ".join(argv))

        return 0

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

    p = sub.add_parser("publish", help="what a publish would write")

    p.add_argument("--site")

    p.add_argument("--dry-run", action="store_true", default=True)

    args = ap.parse_args()

    return {"sites": cmd_sites, "doctor": cmd_doctor, "check": cmd_check, "new": cmd_new,

            "build": cmd_build, "serve": cmd_serve, "run": cmd_run, "publish": cmd_publish}[args.cmd](args)

if __name__ == "__main__":

    sys.exit(main())

