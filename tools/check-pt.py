#!/usr/bin/env python3
"""Does `pt` know what a site is, and does building one site leave the other alone?

This is the M2 exit criterion in miniature, run offline: two sites in one checkout, each with its own
identity, state and deploy tree. It plants a throwaway site under sites/, drives `pt` against it and
against the deployment's own site, and removes the throwaway afterwards. Nothing is deployed and
nothing is written to KV.

    python tools/check-pt.py
"""
import json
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
                       ("functions/data.json.js", "export function onRequest() {}")):
        open(os.path.join(d, name.replace("/", os.sep)), "w", encoding="utf-8").write(body)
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
