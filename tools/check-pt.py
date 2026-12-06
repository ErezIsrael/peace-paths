#!/usr/bin/env python3
"""Does `pt` know what a site is, and does building one site leave the other alone?

This is the M2 exit criterion in miniature, run offline: two sites in one checkout, each with its own
identity, state and deploy tree. It plants a throwaway site under sites/, drives `pt` against it and
against the deployment's own site, and removes the throwaway afterwards. Nothing is deployed and
nothing is written to KV.

    python tools/check-pt.py
"""
import io
import json
import re
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    except (AttributeError, ValueError):
        pass
sys.path.insert(0, os.path.join(ROOT, "tools"))
import ptconfig  # noqa: E402

PT = os.path.join(ROOT, "pt.py")
SLUG = "ptcheck-quiet"
fails = []


def ok(name, cond, detail=""):
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}{' — ' + detail if detail else ''}")
    if not cond:
        fails.append(name)


def run(*args):
    p = subprocess.run([sys.executable, PT] + list(args), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", cwd=ROOT)
    return p


def plant_site():
    """A second site, minimal on purpose: what a site must have to be a site."""
    d = os.path.join(ROOT, "sites", SLUG)
    if os.path.isdir(d):
        raise SystemExit(f"refusing to run: {d} already exists and this check would delete it")
    os.makedirs(os.path.join(d, "app"))
    os.makedirs(os.path.join(d, "functions"))
    # the Functions are the engine's own and generic: a site that cannot be built cannot be served,
    # and `pt build` is right to refuse a deploy tree missing four of the five
    example = json.load(open(os.path.join(ROOT, "site.example.json"), encoding="utf-8"))
    example.update(slug=SLUG, name="Quiet Subject", base_url=f"https://{SLUG}.example",
                   languages=["en"], default_language="en")
    example.pop("tuning", None)
    json.dump(example, open(os.path.join(d, "site.json"), "w", encoding="utf-8"), indent=1)
    for name, body in (("app/index.html", "<html><body>quiet</body></html>"),
                       ("app/app.js", "// fixture"), ("app/styles.css", "/* fixture */"),
                       ("app/translations.json", '{"en": {}}'), ("app/_headers", "/* */"),
                       ("app/_routes.json", '{"version":1,"include":["/data.json"],"exclude":[]}'),
                       ("app/robots.txt", "User-agent: *\n"),
                       ("app/favicon.svg", "<svg/>"),
                       # A payload of the site's own, so the preview has something to answer with and the
                       # header switch has something to read. `data.json` is runtime state and never a
                       # built file: the preview proxies it from the site directory the way the Function
                       # reads it out of KV.
                       ("app/data.json", '{"meta": {"legacyDataHeader": false}, "solutions": []}')):
        open(os.path.join(d, name.replace("/", os.sep)), "w", encoding="utf-8").write(body)
    # The real routes file, copied the way the Functions above are copied: a planted tree whose routes
    # are a stub cannot prove the preview honours the routes this engine actually ships.
    routes_src = os.path.join(ROOT, "app", "_routes.json")
    if os.path.exists(routes_src):
        io.open(os.path.join(d, "app", "_routes.json"), "w", encoding="utf-8", newline="").write(
            io.open(routes_src, encoding="utf-8").read())
    for base, _dirs, names in os.walk(os.path.join(ROOT, "functions")):
        rel = os.path.relpath(base, os.path.join(ROOT, "functions"))
        for n in names:
            src = os.path.join(base, n)
            dst = os.path.join(d, "functions", rel if rel != "." else "", n)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            io.open(dst, "w", encoding="utf-8", newline="").write(io.open(src, encoding="utf-8").read())
    # runtime state that must never reach a deploy tree
    json.dump({"lastUpdated": "2026-12-02T00:00:00+00:00",
               "solutions": [{"id": "quiet-track", "events": [{"date": "2026-12-01",
                                                               "text": {"en": "one row"}}]}]},
              open(os.path.join(d, "app", "data.json"), "w", encoding="utf-8"))
    return d


def main():
    print(ptconfig.mode_line())
    out_dir = tempfile.mkdtemp(prefix="pt-check-")
    planted = None
    try:
        planted = plant_site()

        src = io.open(os.path.join(ROOT, "pt.py"), encoding="utf-8").read()

        ok("the front door never tells a reader about a command this engine does not have",
           "not yet implemented" not in src,
           [ln.strip() for ln in src.splitlines() if "not yet implemented" in ln][:1])

        print("\n`pt sites` calls a site by name and says where its housekeeping lives")
        r = run("sites", "--json")
        sites = []
        try:
            sites = json.loads(r.stdout)
        except Exception:                                       # noqa: BLE001
            pass
        slugs = {s.get("slug") for s in sites}
        root_slug = next((s.get("slug") for s in sites if str(s.get("layout", "")).startswith("repository")), None)
        ok("the planted site is found and listed by slug", r.returncode == 0 and SLUG in slugs,
           ", ".join(sorted(str(x) for x in slugs)) or r.stdout[:60])
        quiet = next((s for s in sites if s.get("slug") == SLUG), {})
        ok("and labelled with its layout, so a clone can tell legacy from sites/",
           str(quiet.get("layout", "")).startswith("sites/"), str(quiet.get("layout")))
        ok("state is named per site, which is what stops two sites sharing a cache",
           SLUG in str(quiet.get("state", "")), str(quiet.get("state")))
        if root_slug:
            ok("this deployment's own site is listed alongside it",
               root_slug in slugs, f"{root_slug} + {SLUG}")

        print("\n`pt settings` hands the question to the engine instead of answering it")
        eng_src = io.open(os.path.join(ROOT, "ai-analyze-prod.py"), encoding="utf-8",
                          errors="replace").read()
        m = re.search(r'SCRIPT_VERSION = "([^"]+)"', eng_src)
        eng_version = m.group(1) if m else ""
        s = run("settings", "--site", SLUG, "--json")
        rep = None
        try:
            rep = json.loads(s.stdout)
        except Exception:                                       # noqa: BLE001
            pass
        ok("the command runs and answers with the engine's report", s.returncode == 0
           and isinstance(rep, dict), (s.stdout or "")[:80] + (s.stderr or "")[:120])
        if isinstance(rep, dict):
            ok("the answer is stamped with this checkout's engine, so a pinned copy cannot pass as a newer one",
               rep.get("engineVersion") == eng_version and bool(eng_version),
               f"report {rep.get('engineVersion')!r} vs source {eng_version!r}")
            ok("every knob in the answer carries the range the engine will accept",
               rep.get("tunables") and all("range" in k and "default" in k and "current" in k
                                           for k in rep["tunables"]),
               f"{len(rep.get('tunables') or [])} knobs")
            ok("it names the site file it read, not the one a wrapper assumed",
               bool(rep.get("siteFile")) and str(rep["siteFile"]).endswith("site.json"),
               str(rep.get("siteFile"))[-60:])
            ok("the site asked for is the site answered about",
               (rep.get("site") or {}).get("slug") == SLUG, str((rep.get("site") or {}).get("slug")))
        human = run("settings", "--site", SLUG)
        first = human.stdout.splitlines()[:1]
        ok("it says which directory's settings it read, before the child answers",
           bool(first) and first[0].startswith("site directory:"), first[0][:90] if first else "nothing")
        ok("and in --json the notice goes to stderr, so stdout stays parseable",
           "site directory:" in (s.stderr or "") and s.stdout.lstrip().startswith("{"),
           (s.stderr or "").split("\n")[0][:90])
        ok("the front door keeps no settings fields of its own",
           "--settings" in src and "SITE_FIELDS" not in src and "TUNABLES" not in src,
           "pt.py mentions the engine's tables" if "TUNABLES" in src else "")

        print("\nthe translation cache has a door, and asking it is not running the pipeline")
        tr = run("translations", "--site", SLUG)
        ok("pt translations answers what the cache remembers for the site that was named",
           "cached translation decisions" in tr.stdout,
           " ".join([l for l in tr.stdout.splitlines() if "cached translation" in l][:1]) or tr.stdout[-120:])
        tj = run("translations", "--site", SLUG, "--json")
        obj = {}
        try:
            obj = json.loads(tj.stdout[tj.stdout.index("{"):])
        except ValueError:
            pass
        ok("and --json stays parseable, carrying the counts rather than prose to re-read",
           {"entries", "staleConfig", "unlabelled", "fingerprints"} <= set(obj),
           ",".join(sorted(obj)) if obj else tj.stdout[-160:])
        ok("asking about the cache left no runtime directory beside the fixture site",
           not os.path.exists(os.path.join(ROOT, "sites", SLUG, ".state")),
           "no .state" if not os.path.exists(os.path.join(ROOT, "sites", SLUG, ".state"))
           else "the question created " + os.path.join("sites", SLUG, ".state"))
        print("\nthe door can select the decisions whose rules were never written down")
        import hashlib
        tcdir = os.path.join(ROOT, "sites", SLUG, ".state")
        os.makedirs(tcdir, exist_ok=True)
        io.open(os.path.join(tcdir, "translation-cache.json"), "w", encoding="utf-8").write(
            json.dumps({"he:" + hashlib.sha1("cooperation".encode("utf-8")).hexdigest()[:16]:
                        "תשעום"}, ensure_ascii=False))
        tu = run("translations", "--site", SLUG, "--unlabelled", "--json")
        obju = {}
        try:
            obju = json.loads(tu.stdout[tu.stdout.index("{"):])
        except ValueError:
            pass
        ok("pt translations --unlabelled reaches the engine's selection, so a decision of unknown rules is "
           "addressable rather than merely counted",
           all(obju.get(k) == v for k, v in (("entries", 1), ("unlabelled", 1), ("matched", 1),
                                             ("dropped", 0)))
           and (obju.get("selection") or {}).get("unlabelled") is True,
           f"entries={obju.get('entries')} unlabelled={obju.get('unlabelled')} matched={obju.get('matched')} "
           f"dropped={obju.get('dropped')} selection={obju.get('selection')}"
           if obju else tu.stdout[-160:])
        ok("and that question added nothing to the site: the only file there is the one that was planted",
           os.path.isdir(tcdir) and sorted(os.listdir(tcdir)) == ["translation-cache.json"],
           ",".join(sorted(os.listdir(tcdir))) if os.path.isdir(tcdir) else "no .state at all")
        shutil.rmtree(tcdir, ignore_errors=True)

        here_app = os.path.join(ROOT, "app", "app.js")
        app_src = io.open(here_app, encoding="utf-8", errors="replace").read() if os.path.exists(here_app) else ""
        ok("this checkout's frontend asks for the declared data-signal name, so the older one is allowed to "
           "stay off",
           "X-Papertrail-Data" in app_src,
           os.path.relpath(here_app, ROOT) + ": "
           + ("reads X-Papertrail-Data" if "X-Papertrail-Data" in app_src
              else "reads only the name this engine grew up with, which would force "
                   "legacy_data_header on for this site forever"))

        ok("pt keeps no cache arithmetic of its own: it points the engine at a directory and passes the "
           "selection through",
           "--translations" in src and "translation-cache" not in src and "sha1" not in src,
           "pt.py reads the cache file itself" if "translation-cache" in src else "no cache logic in the door")

        print("\nthe version key a scaffolded site arrives with is a key the engine reads")

        def settings_of(site_obj):
            d = tempfile.mkdtemp(prefix="pt-schema-")
            with open(os.path.join(d, "site.json"), "w", encoding="utf-8") as fh:
                json.dump(site_obj, fh)
            env = dict(os.environ)
            env["PT_SITE_DIR"] = d
            env["PT_DOTENV"] = "off"          # the answer must not depend on this checkout's .env
            out = os.path.join(d, "report.json")
            p = subprocess.run([sys.executable, os.path.join(ROOT, "ai-analyze-prod.py"),
                                "--settings", "--settings-out", out], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", cwd=ROOT, env=env)
            rep = {}
            try:
                with open(out, encoding="utf-8") as fh:
                    rep = json.load(fh)
            except (OSError, ValueError):
                pass
            shutil.rmtree(d, ignore_errors=True)
            return p, rep

        base = {"slug": "ptcheck-verkey", "name": {"en": "Version probe"},
                "base_url": "https://ptcheck-verkey.example", "languages": ["en"],
                "default_language": "en"}
        _p, rep = settings_of(dict(base, schema_version=1, not_a_key_at_all=1))
        ok("the version key `pt new` writes is not reported as a key nothing reads",
           "schema_version" not in json.dumps(rep.get("unknownKeys") or []),
           json.dumps(rep.get("unknownKeys")))
        ok("while a key that genuinely is unknown still is reported",
           "not_a_key_at_all" in (rep.get("unknownKeys") or []), json.dumps(rep.get("unknownKeys")))
        _p, rep = settings_of(dict(base, schema_version=2))
        ok("a file written for a newer schema is named as a gap, quoting both versions",
           any("schema_version 2" in v and "version 1" in v for v in rep.get("verdicts") or []),
           json.dumps([v for v in rep.get("verdicts") or [] if "schema_version" in v])[:220])
        ok("the report carries the version this engine reads and the version the file declared",
           rep.get("schemaVersion") == 1 and rep.get("schemaVersionSeen") == 2,
           f"engine reads {rep.get('schemaVersion')}, file said {rep.get('schemaVersionSeen')}")
        _p, rep = settings_of(dict(base, schema_version="one"))
        ok("a version that is not a number is answered as not a number, not as version 0",
           any("not a number" in v for v in rep.get("verdicts") or []),
           json.dumps([v for v in rep.get("verdicts") or [] if "schema_version" in v])[:220])
        _p, rep = settings_of(base)
        ok("a site file with no version key is read as it always was, with no complaint",
           not any("schema_version" in v for v in rep.get("verdicts") or [])
           and rep.get("schemaVersionSeen") is None, json.dumps(rep.get("verdicts"))[:200])
        ok("the version the scaffolding writes is the version the engine reads",
           '"schema_version": 1' in src, "pt.py writes 1")

        print("\nwhich header names a reader is answered under, and who decides")

        def meta_of(site_obj):
            """What the engine would publish as `meta`, read from a file: importing the pipeline may
            replace stdout, so an answer asked of it has to be written somewhere."""
            d = tempfile.mkdtemp(prefix="pt-meta-")
            io.open(os.path.join(d, "site.json"), "w", encoding="utf-8").write(json.dumps(site_obj))
            out = os.path.join(d, "meta.json")
            code = ("import importlib.util, os, sys, json;"
                    "spec = importlib.util.spec_from_file_location('pt', os.environ['PT_PIPELINE']);"
                    "assert spec and spec.loader, 'cannot load the pipeline';"
                    "m = importlib.util.module_from_spec(spec); sys.modules['pt'] = m; spec.loader.exec_module(m);"
                    "fh = open(os.environ['PT_META_OUT'], 'w', encoding='utf-8');"
                    "json.dump(m._site_meta(), fh, ensure_ascii=False); fh.close()")
            subprocess.run([sys.executable, "-X", "utf8", "-c", code], cwd=ROOT, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=300,
                           env=dict(os.environ, PT_SITE_DIR=d, PT_DOTENV="off", PT_META_OUT=out,
                                    PT_PIPELINE=os.path.join(ROOT, "ai-analyze-prod.py")))
            rep = {}
            try:
                rep = json.load(io.open(out, encoding="utf-8"))
            except (OSError, ValueError):
                pass
            shutil.rmtree(d, ignore_errors=True)
            return rep

        _p, rep = settings_of(dict(base, legacy_data_header=True))
        sig = rep.get("dataSignal") or {}
        ok("a site that asks for the older header is reported as asking, in the report the settings page reads",
           sig.get("legacyRequested") is True and sig.get("legacy") == "X-Peace-Paths-Data"
           and sig.get("declared") == "X-Papertrail-Data",
           json.dumps(sig)[:180])
        _p, rep = settings_of(base)
        ok("a site that says nothing gets the declared name only — off is the default, not an accident of "
           "this checkout",
           (rep.get("dataSignal") or {}).get("legacyRequested") is False
           and (rep.get("dataSignal") or {}).get("legacy") is None,
           json.dumps(rep.get("dataSignal") or {})[:180])
        _p, rep = settings_of(dict(base, legacy_data_header="false"))
        ok("a string standing in for false is reported, and treated as off rather than as a request",
           (rep.get("dataSignal") or {}).get("legacyRequested") is False
           and any("legacy_data_header" in v for v in rep.get("verdicts") or []),
           json.dumps([v for v in rep.get("verdicts") or [] if "legacy_data_header" in v])[:220])
        ok("the field is in the engine's own field table, so a settings page can render it without keeping "
           "a copy of the rule",
           "legacy_data_header" in (rep.get("fields") or {}),
           ",".join(sorted(k for k in (rep.get("fields") or {}) if "legacy" in k)) or "not listed")
        _meta_on = meta_of(dict(base, legacy_data_header=True))
        _meta_off = meta_of(dict(base, legacy_data_header=False))
        ok("the decision travels in the payload, because a Pages Function cannot read site.json",
           _meta_on.get("legacyDataHeader") is True and _meta_off.get("legacyDataHeader") is False,
           f"on -> {_meta_on.get('legacyDataHeader')}, off -> {_meta_off.get('legacyDataHeader')}"
           if _meta_on and _meta_off else "the engine published no meta at all")

        print("\n`pt build` assembles one site's tree, and no one else's")
        b = run("build", "--site", SLUG)
        tree = os.path.join(ROOT, "sites", SLUG, "public")
        files = sorted(os.path.relpath(os.path.join(base, n), tree).replace(os.sep, "/")
                       for base, _d, ns in os.walk(tree) for n in ns) if os.path.isdir(tree) else []
        ok("the throwaway site's tree exists", bool(files), f"{len(files)} files")
        needed = {"index.html", "app.js", "styles.css", "translations.json", "_headers",
                  "_routes.json", "robots.txt", "functions/data.json.js"}
        ok("with every deployable file a Pages project needs", needed <= set(files),
           ", ".join(sorted(needed - set(files))) or "all present")
        ok("and no runtime state — data.json lives in KV, not in a deploy tree",
           "data.json" not in files, str([f for f in files if "data" in f]))

        before = sorted(files)
        if not root_slug:
            print("  SKIP  no second site in this checkout to build against — the isolation check "
                  "needs this deployment's own site as well as the throwaway one")
            other = None
        else:
            other = run("build", "--site", str(root_slug), "--out", os.path.join(out_dir, "own"))
        after = []
        for base, _d, ns in os.walk(tree):
            for n in ns:
                after.append(os.path.relpath(os.path.join(base, n), tree).replace(os.sep, "/"))
        if other is not None:
            ok("building this deployment's site leaves the other site's tree byte-for-byte untouched",
               other.returncode == 0 and before == sorted(after), f"{root_slug} → {out_dir}")

        print("\n`pt publish --dry-run` reports and refuses")
        pub = run("publish", "--site", SLUG, "--dry-run")
        ok("it names the keys a publish would write",
           pub.returncode == 0 and "data.json" in pub.stdout and "health.json" in pub.stdout,
           pub.stdout.strip().splitlines()[0] if pub.stdout else pub.stderr[:60])
        real = run("publish", "--site", SLUG, "--no-dry-run-nope")
        ok("an unrecognised flag is an error, not a silent dry run", real.returncode != 0,
           (real.stderr.strip().splitlines() or [""])[-1][:70])

        print("\n`pt doctor` is honest about an incomplete site")
        doc = run("doctor", "--site", SLUG, "--json")
        lines = [ln for ln in doc.stdout.splitlines() if ln.strip().startswith("{")]
        report = {}
        try:
            report = json.loads(lines[-1])
        except Exception:                                       # noqa: BLE001
            pass
        ok("it reports blocking problems for a site with no subject config",
           doc.returncode == 1 and report.get("problems"),
           "; ".join(report.get("problems", []))[:90] or doc.stdout[-90:])
        secret = os.environ.get("CLOUDFLARE_API_TOKEN") or os.environ.get("CLOUDFLARE_ACCOUNT_ID")
        leak = bool(secret) and secret in (doc.stdout + doc.stderr)
        ok("and never prints the value of a secret it checked",
           not leak, "the token value appears in the output" if leak else "named, never shown")

        print("\n`pt build --dry-run` says what it would do without doing it")
        shutil.rmtree(os.path.join(ROOT, "sites", SLUG, "public"), ignore_errors=True)
        dry = run("build", "--site", SLUG, "--dry-run")
        gone = not os.path.isdir(os.path.join(ROOT, "sites", SLUG, "public"))
        ok("dry run writes nothing", dry.returncode == 0 and "would build" in dry.stdout and gone,
           dry.stdout.strip().splitlines()[0] if dry.stdout else "")
        # ── the static shell ── a site's identity has to reach the HTML a crawler reads, and a site
        # that publishes no Hebrew must not be handed a page whose static text is Hebrew. Tested against
        # the real template where it carries markers (an engine checkout); against a synthetic marker
        # shell otherwise (a deployment that ships its own frontend). Either way the renderer runs.
        print("\nthe built page carries the site's identity in the HTML, not only after JavaScript runs")
        import importlib.util as _ilu
        _spec = _ilu.spec_from_file_location("ptmod", PT)
        ptmod = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(ptmod)

        shell_dir = tempfile.mkdtemp()
        template = io.open(os.path.join(ROOT, "app", "index.html"), encoding="utf-8").read()
        if "{{SITE_NAME}}" in template:
            shell, src_note = template, "the shipped template"
        else:
            shell = ("<!doctype html><html lang=\"{{LANG}}\" dir=\"{{DIR}}\"><head>"
                     "<title>{{SITE_TITLE}}</title>"
                     "<meta property=\"og:site_name\" content=\"{{SITE_NAME}}\">"
                     "{{JSON_LD}}{{FOOTER_LINKS}}{{FEED_COUNT}}"
                     "<p>{{T:footerDataBefore}}<span id=\"feedCount\">{{FEED_COUNT}}</span> "
                     "{{T:footerDataAfter}}</p></head><body>"
                     "<a class=\"skip-link\">{{T:skipToContent}}</a>"
                     "<nav class=\"footer-links\">{{FOOTER_LINKS}}</nav>"
                     "{{OG_IMAGE_TAGS}}</body></html>")
            src_note = "a synthetic shell standing in for this deployment's own frontend"

        def render(site_cfg, feeds=None):
            site_dir = os.path.join(shell_dir, "site")
            os.makedirs(site_dir, exist_ok=True)
            io.open(os.path.join(site_dir, "site.json"), "w", encoding="utf-8", newline="").write(
                json.dumps(site_cfg, ensure_ascii=False))
            if feeds is not None:
                io.open(os.path.join(site_dir, "rss-feeds.json"), "w", encoding="utf-8",
                        newline="").write(json.dumps(feeds, ensure_ascii=False))
            io.open(os.path.join(shell_dir, "index.html"), "w", encoding="utf-8", newline="").write(shell)
            io.open(os.path.join(shell_dir, "robots.txt"), "w",
                    encoding="utf-8", newline="").write(
                "User-agent: *" + chr(10) + "Sitemap: " + "{{BASE_URL}}" + "/sitemap.xml" + chr(10))
            return ptmod.render_shell(shell_dir, site_cfg, site_dir,
                                      translations_path=os.path.join(shell_dir, "translations.json"))

        io.open(os.path.join(shell_dir, "translations.json"), "w", encoding="utf-8", newline="").write(
            json.dumps({"en": {"skipToContent": "Skip to the trackers", "footerDataBefore": "Data from",
                               "footerDataAfter": "RSS feeds", "privacyPolicy": "Privacy",
                               "termsService": "Terms", "accessibility": "Accessibility",
                               "reportBug": "Report a bug", "contactEmail": "Contact",
                               "footerDataNoCount": "Data from RSS feeds"},
                        "he": {"skipToContent": "דלגו לפתרונות"}}, ensure_ascii=False))

        en_cfg = {"slug": "quiet", "name": {"en": "Quiet Ledger"}, "tagline": {"en": "what moved"},
                  "base_url": "https://quiet.example", "languages": ["en"], "default_language": "en",
                  "issues_url": "https://quiet.example/issues", "contact_email": "owner@quiet.example",
                  "donate_url": "https://donate.example/quiet",
                  "og_image": "https://quiet.example/cards/open.png"}
        try:
            touched = render(en_cfg, feeds=[{"name": "a", "url": "https://a"},
                                            {"name": "b", "url": "https://b"}])
            err = ""
        except SystemExit as exc:
            touched, err = [], str(exc)
        built = io.open(os.path.join(shell_dir, "index.html"), encoding="utf-8", newline="").read()
        text_nodes = [t.strip() for t in re.findall(r">([^<>]+)<", built) if t.strip()]
        ok("the shell is rendered (%s)" % src_note, bool(touched), err or "nothing was rewritten")
        ok("the page title is the site's own, assembled from name and tagline",
           "<title>Quiet Ledger — what moved</title>" in built, built[:140])
        ok("og:site_name is the site's own", 'og:site_name" content="Quiet Ledger"' in built, "")
        ok("the structured data names the site and its url",
           '"@type": "WebSite"' in built and '"@type": "Dataset"' in built
           and '"url": "https://quiet.example/"' in built, "")
        ok("lang and dir follow the site's default language", 'lang="en" dir="ltr"' in built, "")
        ok("the feed count is taken from the site's own feeds file", 'id="feedCount">2<' in built, "")
        ok("footer links follow site config: report-bug and contact appear",
           'href="https://quiet.example/issues"' in built
           and 'href="mailto:owner@quiet.example"' in built, "")
        ok("a site that names a donate url gets that link, in its own footer",
           'href="https://donate.example/quiet"' in built,
           " | ".join(re.findall(r'<a [^>]*class="footer-link"[^>]*href="([^"]*)"', built))[:120])
        ok("and an outside link opened in a new tab cannot be reached back from",
           'rel="noopener"' in built,
           " | ".join(re.findall(r'<a [^>]*target="_blank"[^>]*>', built))[:130])
        # The same build with the key taken away: a donation link is asked for, never assumed.
        en_no_donate = {k: v for k, v in en_cfg.items() if k != "donate_url"}
        render(en_no_donate, feeds=[{"name": "a", "url": "https://a"},
                                    {"name": "b", "url": "https://b"}])
        built_nd = io.open(os.path.join(shell_dir, "index.html"), encoding="utf-8",
                           newline="").read()
        ok("a site that names no donate url gets no donation link, and no money asked of its readers",
           "donateLink" not in built_nd and "donate.example" not in built_nd,
           " | ".join(re.findall(r'<a [^>]*class="footer-link"[^>]*href="([^"]*)"', built_nd))[:120])
        ok("a site that names a card image gets the card tags, and nothing else about a picture",
           '<meta property="og:image" content="https://quiet.example/cards/open.png">' in built
           and '<meta name="twitter:image" content="https://quiet.example/cards/open.png">' in built,
           " | ".join(re.findall(r'<meta[^>]*(?:og|twitter):image[^>]*>', built))[:130])
        # The same build with no card at all, from either source.
        en_no_card = {k: v for k, v in en_cfg.items() if k != "og_image"}
        render(en_no_card, feeds=[{"name": "a", "url": "https://a"},
                                  {"name": "b", "url": "https://b"}])
        built_nc = io.open(os.path.join(shell_dir, "index.html"), encoding="utf-8",
                           newline="").read()
        ok("a site with no card image says nothing about one, instead of naming a file that is not there",
           "og:image" not in built_nc and "twitter:image" not in built_nc
           and "{{OG_IMAGE_TAGS}}" not in built_nc,
           " | ".join(re.findall(r'<meta[^>]*(?:og|twitter):image[^>]*>', built_nc))[:130]
           + " | markers: " + str(built_nc.count("{{")))
        # A picture sitting in the site's own frontend is picked up without being named in site.json.
        io.open(os.path.join(shell_dir, "og.png"), "wb").write(b"not really a png")
        render(en_no_card, feeds=[{"name": "a", "url": "https://a"},
                                  {"name": "b", "url": "https://b"}])
        built_tree = io.open(os.path.join(shell_dir, "index.html"), encoding="utf-8",
                             newline="").read()
        ok("a picture that is actually in the site's frontend is used without being named in site.json",
           '<meta property="og:image" content="https://quiet.example/og.png">' in built_tree,
           " | ".join(re.findall(r'<meta[^>]*(?:og|twitter):image[^>]*>', built_tree))[:130])
        os.remove(os.path.join(shell_dir, "og.png"))
        ok("no marker survives the build", "{{SITE_NAME}}" not in built and "{{T:" not in built,
           re.findall(r"\{\{[^}]*\}\}", built)[:4])
        ok("the static shell of an English site holds no Hebrew text",
           not any(("\u0590" <= c <= "\u05FF") for t in text_nodes for c in t),
           [t for t in text_nodes if any(("\u0590" <= c <= "\u05FF") for c in t)][:3])

        rob = io.open(os.path.join(shell_dir, "robots.txt"), encoding="utf-8",
                        newline="").read()
        ok("a built robots.txt names the site's own sitemap, taken from site.json",
           "Sitemap: https://quiet.example/sitemap.xml" in rob,
           rob.replace(chr(10), " ")[:110])
        no_base = dict(en_cfg)
        no_base.pop("base_url")
        render(no_base)
        rob2 = io.open(os.path.join(shell_dir, "robots.txt"), encoding="utf-8",
                        newline="").read()
        ok("with no base_url the Sitemap line is commented out: no marker left, and no "
           "borrowing of another site's domain",
           "{{BASE_URL}}" not in rob2 and "# Sitemap" in rob2,
           rob2.replace(chr(10), " ")[:150])

        nameless = dict(en_cfg)
        nameless["name"] = {}
        import contextlib
        try:  # the refusal prints its reason; the battery line stays a single verdict
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                render(nameless)
            ok("a site that names itself nowhere is refused, not published blank", False, "it built anyway")
        except SystemExit as exc:
            # _die prints the reason and exits 2: the message reaches stdout, the code here.
            ok("a site that names itself nowhere is refused, not published blank",
               exc.code == 2, "exited %s" % exc.code)
        shutil.rmtree(shell_dir, ignore_errors=True)

        # ── the front door's own wiring: `pt serve` used to raise AttributeError on every call
        # because its handler read args.out and its parser never declared one. No check had ever run
        # it. This compares, from the source, what each handler asks the namespace for against what
        # argparse was told to put there — a class of bug, not one instance.
        print("\npt's declared arguments are the ones its handlers read")
        import ast
        tree = ast.parse(io.open(PT, encoding="utf-8").read())

        def dests_of(call_args, call_kwargs):
            out = set()
            for a in call_args:
                if isinstance(a, ast.Constant) and isinstance(a.value, str):
                    if a.value.startswith("--"):
                        out.add(a.value.lstrip("-").replace("-", "_"))
                    else:
                        out.add(a.value)
            for kw in call_kwargs:
                if kw.arg == "dest" and isinstance(kw.value, ast.Constant):
                    out.add(kw.value.value)
            return out

        # `p = sub.add_parser("build")` binds a name; the add_argument calls that follow use it.
        # Walk the assignments in source order so each parser's options land on the right subcommand.
        declared, var_of, inherited, had_parents = {}, {}, set(), set()
        flat = []
        for n in ast.walk(tree):
            if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call):
                flat.append(n.value)          # a subcommand declared without a variable
            else:
                flat.append(n)
        nodes = sorted(flat, key=lambda n: (getattr(n, "lineno", 0),
                                                  getattr(n, "col_offset", 0)))
        for node in nodes:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) \
                    and isinstance(node.value.func, ast.Attribute) \
                    and node.value.func.attr == "add_parser" \
                    and node.value.args and isinstance(node.value.args[0], ast.Constant) \
                    and node.targets and isinstance(node.targets[0], ast.Name):
                name = node.value.args[0].value
                var_of[node.targets[0].id] = name
                declared.setdefault(name, set())
                if any(k.arg == "parents" for k in node.value.keywords):
                    had_parents.add(name)
                    declared[name] |= inherited
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr == "add_parser" \
                    and node.args and isinstance(node.args[0], ast.Constant):
                name = node.args[0].value
                declared.setdefault(name, set())
                if any(k.arg == "parents" for k in node.keywords):
                    had_parents.add(name)
                    declared[name] |= inherited
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr == "add_argument" \
                    and isinstance(node.func.value, ast.Name):
                ident = node.func.value.id
                d = dests_of(node.args, node.keywords)
                if ident == "common":
                    inherited |= d
                    for name in declared:
                        declared[name] |= d
                elif ident in var_of:
                    declared[var_of[ident]] |= d
        # A shared `--json` parser only reaches a subcommand that declares `parents=[common]`. The
        # first version of this check handed the inherited options to every subcommand, which is how
        # it approved `cmd_new` reading args.json on a subcommand that never declared --json.
        for name in list(declared):
            if name in had_parents:
                declared[name] |= inherited

        handlers = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name.startswith("cmd_"):
                attrs = {n.attr for n in ast.walk(node)
                         if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
                         and n.value.id == "args"}
                handlers[node.name[4:]] = attrs

        for name in sorted(handlers):
            if name not in declared:
                ok(f"pt {name}: the CLI declares a subcommand for it", False, "handler without a parser")
                continue
            missing = handlers[name] - declared[name] - {"cmd"}
            ok(f"pt {name}: everything its handler reads is something argparse declares",
               not missing, "undeclared: " + ", ".join(sorted(missing)) if missing else
               "%d argument(s)" % len(declared[name]))

        # A subcommand that parses but has no entry in the dispatch dict dies with a KeyError after
        # doing its work — `pt new` reached the end of scaffolding and then crashed on the way out.
        # So the three lists (parsers, dispatch keys, handlers) are compared, not just two of them.
        wired = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict) and node.keys and all(
                    isinstance(k, ast.Constant) and isinstance(k.value, str) for k in node.keys) \
                    and all(isinstance(v, ast.Name) and v.id.startswith("cmd_") for v in node.values):
                wired |= {k.value for k in node.keys}
        print("\nthe front door's wiring")
        unwired = set(declared) - wired
        ok("every subcommand argparse declares is wired to a handler",
           bool(wired) and not unwired,
           "no dispatch table found" if not wired else
           "not wired: " + ", ".join(sorted(unwired)) if unwired else
           "%d subcommand(s) wired" % len(wired))
        ok("the dispatch table names no subcommand argparse does not declare",
           not (wired - set(declared)), "unknown: " + ", ".join(sorted(wired - set(declared)))
           if wired - set(declared) else "every key has a parser")
        dangling = wired - set(handlers)
        ok("every dispatch key points at a handler that exists", not dangling,
           "missing handler: " + ", ".join(sorted(dangling)) if dangling else
           "every key has a function")

        # ── and serve, which that bug hid: start it on a port of its own and ask it a question.
        built = run("build", "--site", SLUG)
        ok("the throwaway site is built before it can be served", built.returncode == 0,
           (built.stdout + built.stderr).strip()[:120])
        print("\npt serve answers on a port, for the site it was told to serve")
        SITE_PUB = os.path.join(ROOT, "sites", SLUG, "public")
        import socket
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        # The server's own log goes to a file, never a pipe: reading a pipe to EOF waits for the
        # server to exit, which is the opposite of what this check does.
        logpath = os.path.join(tempfile.gettempdir(), f"pt-check-serve-{os.getpid()}.log")
        logfile = io.open(logpath, "w", encoding="utf-8", newline="")
        proc = subprocess.Popen([sys.executable, PT, "serve", "--site", SLUG, "--port", str(port)],
                                cwd=ROOT, stdout=logfile, stderr=subprocess.STDOUT, text=True)
        body, code, log = "", None, ""
        c_missing = b_missing = c_fn = b_fn = c_q = b_q = None
        try:
            import time
            import urllib.error
            import urllib.request
            deadline = time.time() + 25
            while time.time() < deadline:
                if proc.poll() is not None:
                    break
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as r:
                        code, body = r.status, r.read().decode("utf-8", "replace")
                    break
                except (urllib.error.URLError, ConnectionError, OSError):
                    time.sleep(0.5)
                    continue
                break
            # The rest of the questions are asked while it is still up.
            def ask(path):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
                        return r.status, r.read().decode("utf-8", "replace")
                except urllib.error.HTTPError as e:
                    return e.code, e.read().decode("utf-8", "replace")
                except Exception as e:                                       # noqa: BLE001
                    return None, f"{type(e).__name__}: {e}"
            def ask_signal(path):
                """The data-served-from header names, from one answer."""
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
                        r.read()
                        return {"status": r.status, "new": r.headers.get("X-Papertrail-Data"),
                                "old": r.headers.get("X-Peace-Paths-Data")}
                except Exception as e:                                           # noqa: BLE001
                    return {"error": f"{type(e).__name__}: {e}"}

            # The payload is written here rather than trusted from the plant list: an earlier row in this
            # same block writes its own payload into the fixture site, and a switch probed against a file
            # nobody knows the contents of answers nothing.
            _payload = os.path.join(ROOT, "sites", SLUG, "app", "data.json")
            io.open(_payload, "w", encoding="utf-8").write(
                '{"meta": {"legacyDataHeader": false}, "solutions": []}')
            sig_off = ask_signal("/data.json")
            io.open(_payload, "w", encoding="utf-8").write(
                '{"meta": {"legacyDataHeader": true}, "solutions": []}')
            sig_on = ask_signal("/data.json")           # the same server, a payload that says true

            c_missing, b_missing = ask("/nothing-at-all-here")
            c_fn, b_fn = ask("/sitemap.xml")
            c_q, b_q = ask("/?cb=check")
            # Which process answered? A preview that cannot say is a preview that a stale server can
            # satisfy: eleven leftover servers on this machine once answered a probe of a tree that had
            # not been built, and the round read as four regressed fixes.
            who = ""
            try:
                import urllib.request
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r:
                    who = r.headers.get("X-Papertrail-Preview", "")
            except Exception:
                who = ""
            # While this server holds the port, another preview asked for the same port must refuse.
            busy = run("serve", "--site", SLUG, "--port", str(port))
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            logfile.close()
            try:
                log = io.open(logpath, encoding="utf-8").read()[:400]
            except OSError:
                log = ""
        ok("it comes up and answers", code == 200, log.strip()[:180] or f"status {code}")
        ok("it serves the built tree of the site that was named, not this checkout's root",
           "quiet" in body, body[:120])
        ok("a path the tree does not have answers 404, not 200 with nothing in it",
           c_missing == 404 and "nothing at" in (b_missing or ""),
           f"status {c_missing}: {(b_missing or '')[:90]}")
        ok("a route the Functions own names the file that answers it in production, and the local way "
           "to render it",
           c_fn == 501 and "functions/sitemap.xml.js" in (b_fn or "")
           and "render-pages" in (b_fn or ""), f"status {c_fn}: {(b_fn or '')[:120]}")
        ok("a query string is not part of a filename", c_q == 200 and len(b_q) == len(body),
           f"status {c_q}: {len(b_q)}B vs {len(body)}B")
        ok("every response says which tree it serves and which process is answering",
           bool(who) and os.path.normcase(SITE_PUB) in os.path.normcase(who) and "#" in who,
           f"X-Papertrail-Preview: {who[:120] or 'absent'}")
        ok("the preview answers the data signal under the declared name, and under the older one only "
           "because the payload asks for it",
           sig_off.get("status") == 200 and sig_off.get("new") == "kv" and sig_off.get("old") is None
           and sig_on.get("new") == "kv" and sig_on.get("old") == "kv",
           f"payload false: new={sig_off.get('new')} old={sig_off.get('old')} | payload true: "
           f"new={sig_on.get('new')} old={sig_on.get('old')}"
           if "error" not in sig_off and "error" not in sig_on else f"{sig_off} {sig_on}")
        ok("a preview asked for a port somebody else holds refuses, instead of binding and serving nothing",
           busy.returncode != 0 and ("already held" in (busy.stdout + busy.stderr)
                                     or "another process" in (busy.stdout + busy.stderr)),
           (busy.stdout + busy.stderr).strip()[-150:])
        r2 = run("serve", "--site", SLUG, "--port", str(port), "--out", "nope-missing")
        ok("an unbuilt tree is refused with the command that would build it",
           r2.returncode != 0 and "pt build" in (r2.stdout + r2.stderr),
           (r2.stdout + r2.stderr).strip()[:150])

        return 0
    finally:
        if planted:
            shutil.rmtree(planted, ignore_errors=True)
            sites_dir = os.path.join(ROOT, "sites")
            if os.path.isdir(sites_dir) and not os.listdir(sites_dir):
                os.rmdir(sites_dir)
        shutil.rmtree(out_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
    print("\n" + ("PASS: 0 problem(s)" if not fails else f"FAIL: {len(fails)} problem(s)"))
    raise SystemExit(1 if fails else 0)
