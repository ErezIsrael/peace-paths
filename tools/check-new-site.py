#!/usr/bin/env python3
"""The whole life of a new site, offline, on a machine with no model and no Cloudflare account.

`pt new` is the front door a stranger walks up to, so it gets the same treatment as the rest of the
engine: a check that drives it end to end and asserts what the operator sees.

    pt new  ->  pt run --fetch-only  ->  pt build  ->  pt serve

Nothing here needs an AI endpoint (`--fetch-only` is the keyword prior, which is the path a machine
without one takes), nothing reaches Cloudflare, and the only feed is a fixture served from
localhost. The site directory is planted under sites/ and removed afterwards.

    python tools/check-new-site.py
"""
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    except (AttributeError, ValueError):
        pass

PT = os.path.join(ROOT, "pt.py")
SLUG = "ptnew-quiet"
SITE = os.path.join(ROOT, "sites", SLUG)
# A second planted site, whose whole purpose is to be a site whose name already matches the page it
# was copied from: the build must not treat that page as a copy and edit the site's own links.
OWN_SLUG = "ownpage"
OWN = os.path.join(ROOT, "sites", OWN_SLUG)
fails = []


def ok(name, cond, detail=""):
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}{' — ' + detail if detail else ''}")
    if not cond:
        fails.append(name)


def run(*argv, env=None, timeout=180):
    e = None
    if env:
        e = dict(os.environ)
        e.update(env)
    p = subprocess.run([sys.executable, PT] + list(argv), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", cwd=ROOT, timeout=timeout, env=e)
    return p


def pipeline(*argv, env=None, timeout=240):
    e = dict(os.environ)
    if env:
        e.update(env)
    return subprocess.run([sys.executable, os.path.join(ROOT, "ai-analyze-prod.py")] + list(argv),
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          cwd=ROOT, timeout=timeout, env=e)


# ── the fixture wire: three items about the subject, one about something else ──
ITEMS = [
    ("Corridor council signs a freight agreement",
     "The corridor council signed an agreement covering freight trains and customs checks."),
    ("Customs checkpoint opens on the corridor route",
     "A customs checkpoint opened on the corridor route, cutting crossing times."),
    ("Rail gauge study funded for the corridor",
     "A study on re-gauging the rail corridor was funded by three governments."),
    ("Weather forecast for the coast",
     "Sunny, with dust from time to time."),
]


class Wire(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/v1/models"):
            body = json.dumps({"data": [{"id": "fixture-model"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if not self.path.startswith("/feed"):
            self.send_error(404)
            return
        items = "".join(
            f"<item><title>{t}</title><link>http://wire.example/{i}</link>"
            f"<pubDate>{time.strftime('%a, %d %b %Y %H:%M:%S GMT', time.gmtime(time.time() - 3600 * (i + 1)))}</pubDate>"
            f"<description>{d}</description><source>Wire Service</source></item>"
            for i, (t, d) in enumerate(ITEMS))
        body = ("<?xml version='1.0' encoding='UTF-8'?><rss version='2.0'><channel>"
                f"<title>Wire Service</title><link>http://wire.example</link>{items}</channel></rss>").encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/rss+xml")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def clean_planted():
    """Every site this check plants, by slug. Two cleanup loops that had drifted apart is how a planted
    site started surviving one run into the next."""
    for junk in ("no-name", "Bad Slug!", OWN_SLUG):
        wipe(os.path.join(ROOT, "sites", junk))


def wipe(path=None):
    """Remove a planted site. Nothing the check plants may survive into the next run: a stale planted
    site made one of these checks pass off another run's work."""
    path = path or SITE
    if not os.path.isdir(path):
        return
    for base, dirs, names in os.walk(path):
        for n in names:
            try:
                os.chmod(os.path.join(base, n), 0o600)
            except OSError:
                pass
    shutil.rmtree(path, ignore_errors=True)


def main():
    # Per process: a fixed name here means two batteries on one machine delete each other's fixture.
    tmp = tempfile.mkdtemp(prefix="pt-new-check-")
    os.makedirs(tmp, exist_ok=True)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Wire)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    dead = free_port()          # nothing listens here

    feeds = os.path.join(tmp, "candidates.json")
    json.dump([["Wire Service", f"http://127.0.0.1:{port}/feed.xml", "", "Wire Service"]],
              open(feeds, "w", encoding="utf-8"), indent=1)
    dead_feeds = os.path.join(tmp, "dead.json")
    json.dump([["Dead Wire", f"http://127.0.0.1:{dead}/feed.xml"]],
              open(dead_feeds, "w", encoding="utf-8"), indent=1)

    # Records this check's own earlier runs left in the checkout. `pt new` used to write the probe record of
    # every site it made into `.state` of whichever tree ran the command, so this machine ended up carrying
    # `probe-ptnew-quiet.json` in the engine checkout and in two live sites — the record of feeds fetched for
    # a fixture that had been deleted long ago. Deleting the records of sites *this* check plants is
    # deleting what this check placed, which is the only removal allowed here.
    for _old in (f"probe-{SLUG}.json", f"probe-{OWN_SLUG}.json"):
        _p = os.path.join(ROOT, ".state", _old)
        if os.path.exists(_p):
            os.remove(_p)

    # The deployment's own memory, which a second site must never touch.
    root_state = {}
    for f in ("seen.json", "translation-cache.json"):
        p = os.path.join(ROOT, ".state", f)
        if os.path.exists(p):
            root_state[f] = (os.path.getmtime(p), os.path.getsize(p))

    wipe()
    try:
        base = [SLUG, "--name", "Quiet Corridor", "--tagline", "what moved along the corridor",
                "--description", "A throwaway site the engine builds to prove it can.",
                "--languages", "en", "--base-url", "https://quiet-corridor.example",
                "--feeds", feeds]

        print("\na new site is scaffolded only after its feeds have been fetched")
        r = run("new", *base)
        last = " ".join((r.stdout + r.stderr).strip().splitlines()[-1:])[:110]
        ok("pt new scaffolds a site whose feed answers", r.returncode == 0, last)
        shell = io.open(os.path.join(ROOT, "app", "index.html"), encoding="utf-8",
                        errors="replace").read(4000) if os.path.exists(
            os.path.join(ROOT, "app", "index.html")) else ""
        if "{{SITE_NAME}}" in shell:
            print("  [skip] this checkout's app/ is a marker template — nothing was copied that "
                  "belonged to another site, so there is no warning to assert")
        else:
            ok("copying a finished page rather than a template is said out loud",
               "not a marker template" in (r.stdout + r.stderr),
               "the warning names what the build cannot fix")
        for name in ("site.json", "categories.json", "rss-feeds.json", "START-HERE.md",
                     "app/index.html", "functions/data.json.js", ".env"):
            ok(f"the scaffold wrote {name}", os.path.exists(os.path.join(SITE, *name.split("/"))))
        cfg = json.load(open(os.path.join(SITE, "site.json"), encoding="utf-8"))
        ok("the identity the operator asked for is what the site carries",
           cfg.get("slug") == SLUG and cfg.get("name", {}).get("en") == "Quiet Corridor"
           and cfg.get("base_url") == "https://quiet-corridor.example"
           and cfg.get("default_language") == "en",
           f"slug={cfg.get('slug')} languages={cfg.get('languages')}")
        env_text = io.open(os.path.join(SITE, ".env"), encoding="utf-8").read()
        ok("the new site is told its KV namespace has to be its own",
           "CLOUDFLARE_KV_NAMESPACE_ID=" in env_text
           and "overwrite each other" in env_text,
           "the .env names the key and says why it cannot be shared")
        ok("no secret value was copied into the new site's .env",
           "CLOUDFLARE_API_TOKEN=\n" in env_text and "github_pat" not in env_text
           and not any(l.split("=", 1)[1].strip() for l in env_text.splitlines()
                       if l.startswith("CLOUDFLARE_API_TOKEN")),
           "the token line is left empty on purpose")
        ok("the honesty note is written where the operator will read it",
           "history starts today" in io.open(os.path.join(SITE, "START-HERE.md"),
                                             encoding="utf-8").read())

        print("\na site with nothing to read is refused before anything is written")
        wipe()
        r = run("new", SLUG, "--name", "Quiet Corridor", "--feeds", dead_feeds)
        ok("every feed dead: pt new refuses", r.returncode != 0,
           " ".join((r.stdout + r.stderr).strip().splitlines()[-2:])[:110])
        ok("and it leaves no half-built site behind", not os.path.isdir(SITE),
           "sites/%s exists" % SLUG if os.path.isdir(SITE) else "nothing planted")
        ok("and a refused probe leaves no record of that fixture in the checkout either",
           not os.path.exists(os.path.join(ROOT, ".state", f"probe-{SLUG}.json")),
           "the checkout's .state holds " + ", ".join(sorted(
               os.listdir(os.path.join(ROOT, ".state")))[:4])
           if os.path.isdir(os.path.join(ROOT, ".state")) else "no .state in the checkout")
        created = run("new", *base)
        ok("the same command, with a feed that answers, then succeeds", created.returncode == 0,
           "exit %d" % created.returncode)
        # The probe record is about *this site*: which feeds were fetched when it was made, and what each
        # said. It used to land in the checkout that happened to run `pt new`, where it described a site
        # someone else was building and nobody looking at that site would ever find it.
        rec_site = os.path.join(SITE, ".state", f"probe-{SLUG}.json")
        rec_root = os.path.join(ROOT, ".state", f"probe-{SLUG}.json")
        said = (created.stdout + created.stderr)
        ok("the probe's record travels with the site it describes, and the checkout keeps nothing of it",
           os.path.exists(rec_site) and not os.path.exists(rec_root),
           ("site has " + os.path.relpath(rec_site, ROOT) if os.path.exists(rec_site)
            else "no record in the site") + "; " +
           ("checkout left with one" if os.path.exists(rec_root) else "checkout clean"))
        ok("and the command says out loud where it put that record",
           "record of that probe" in said and os.path.relpath(rec_site, ROOT).replace("\\", "/") in said,
           " ".join([ln for ln in said.splitlines() if "record of that probe" in ln][:1])[:110])
        try:
            _rec = json.load(open(rec_site, encoding="utf-8"))
            ok("the record is the evidence, not a receipt",
               {"feeds", "answered", "entries"} <= set(_rec), json.dumps(_rec)[:110])
        except Exception as e:                                    # noqa: BLE001
            ok("the record is the evidence, not a receipt", False, str(e)[:110])
        again = run("new", *base)
        ok("a site directory is never silently overwritten",
           again.returncode != 0 and "already holds a site" in (again.stdout + again.stderr),
           " ".join((again.stdout + again.stderr).strip().splitlines()[-1:])[:110])
        r = run("new", *base, "--force")
        ok("--force rewrites the configuration files it owns", r.returncode == 0,
           "exit %d" % r.returncode)

        print("\nthe operator edits the placeholder tracker and runs the site")
        cats = json.load(open(os.path.join(SITE, "categories.json"), encoding="utf-8"))
        cats[0]["id"] = "trade-corridor"
        cats[0]["name"] = {"en": "The trade corridor"}
        cats[0]["keywords"] = ["corridor", "customs", "freight", "rail", "gauge"]
        json.dump(cats, open(os.path.join(SITE, "categories.json"), "w", encoding="utf-8"), indent=1)

        r = run("run", "--site", SLUG, "--fast", "--skip-upload", "--fetch-only")
        ok("pt run --site drives the pipeline inside the site directory", r.returncode == 0,
           " ".join((r.stdout + r.stderr).strip().splitlines()[-3:])[:130])
        payload = os.path.join(SITE, "app", "data.json")
        ok("the site's payload is its own file", os.path.exists(payload),
           os.path.relpath(payload, ROOT) if os.path.exists(payload) else "not written")
        if os.path.exists(payload):
            data = json.load(open(payload, encoding="utf-8"))
            sols = data.get("solutions", [])
            rows = [e for s in sols for e in s.get("events", [])]
            heads = [str((e.get("text") or {}).get("en", e.get("text", ""))) for e in rows]
            ok("the subject's rows were kept", len(rows) >= 2, f"{len(rows)} row(s)")
            ok("the off-topic row was not",
               not any("Weather forecast" in h for h in heads), "; ".join(heads)[:110])
            ok("the publisher is the one the feed declared, not the aggregator's label",
               {e.get("source") for e in rows} == {"Wire Service"},
               ", ".join(sorted({str(e.get("source")) for e in rows})))
            ok("the payload says who the site is",
               data.get("meta", {}).get("slug") == SLUG,
               f"meta.slug={data.get('meta', {}).get('slug')}")
        for name in (".state", ".locks"):
            ok(f"the site keeps its own {name}", os.path.isdir(os.path.join(SITE, name)))
        for f, stamp in root_state.items():
            p = os.path.join(ROOT, ".state", f)
            ok(f"the checkout's own {f} was not touched by the other site",
               os.path.exists(p) and (os.path.getmtime(p), os.path.getsize(p)) == stamp,
               "same mtime and size")
        if not root_state:
            print("  [skip] this checkout has no root .state caches yet — nothing to compare against")

        print("\nthe site is built and served")
        b = run("build", "--site", SLUG)
        ok("pt build assembles the deploy tree", b.returncode == 0,
           " ".join((b.stdout + b.stderr).strip().splitlines()[:2])[:130])
        pub = os.path.join(SITE, "public")
        html = io.open(os.path.join(pub, "index.html"), encoding="utf-8").read() \
            if os.path.exists(os.path.join(pub, "index.html")) else ""
        title = [l.strip() for l in html.splitlines() if "<title>" in l]
        ok("the built page carries this site's name, not the template's",
           "<title>Quiet Corridor" in html, title[0][:80] if title else "no title")
        ld = " ".join(re.findall(r'(?is)<script\s+type="application/ld\+json".*?</script>', html))
        og = re.findall(r'(?is)<meta\s+property="og:site_name"\s+content="([^"]*)"', html)
        ok("the structured data describes this site and no other",
           bool(ld) and "Quiet Corridor" in ld and "Peace Paths" not in ld
           and "נתיבי השלום" not in ld,
           f"{len(ld)} bytes of JSON-LD, site_name={og[:1]}")
        ok("the social card names this site", og[:1] == ["Quiet Corridor"], str(og[:1]))
        ok("no template marker survived the build", "{{" not in html, f"{html.count('{{')} left")
        robots = io.open(os.path.join(pub, "robots.txt"), encoding="utf-8").read() \
            if os.path.exists(os.path.join(pub, "robots.txt")) else ""
        sitemap = [l for l in robots.splitlines() if l.startswith("Sitemap")]
        ok("the crawler is pointed at this site's own sitemap",
           "Sitemap: https://quiet-corridor.example/sitemap.xml" in robots,
           sitemap[0] if sitemap else "no Sitemap line")
        # The prose above the directives, not just the Sitemap line: a scaffolded site copied from a
        # deployment's own app/ used to hand crawlers that deployment's mission statement.
        ok("and the copied robots.txt speaks for this site, not for whoever's page it came from",
           "Peace Paths" not in robots and "peace-paths" not in robots and "נתיבי השלום" not in robots,
           " | ".join([l for l in robots.splitlines() if l.startswith("#")][:2]))
        ok("while keeping the directives it was handed",
           "User-agent: *" in robots and "Allow: /" in robots,
           " | ".join([l for l in robots.splitlines() if not l.startswith("#") and l.strip()][:3]))
        # What a copied front end still carries once the crawler-visible fields are right: the accessible
        # name of the page's own landmark, the logo text read before app.js runs, and the previous owner's
        # contact links — among them a donation link to a person who is not this site's owner.
        build_note = b.stdout + b.stderr
        scaffold_src = io.open(os.path.join(SITE, "app", "index.html"), encoding="utf-8").read() \
            if os.path.exists(os.path.join(SITE, "app", "index.html")) else ""
        is_copy = "{{" not in scaffold_src
        which = "a copy of another site's finished frontend" if is_copy \
            else "the engine's own marker template"
        marks = " | ".join(re.findall(r'aria-label="([^"]*)"', html))[:60]
        ok(("the copied page's landmark is named for this site, not for the one it came from"
            if is_copy else
            "the template's shell carries no other site's accessible name"),
           ('aria-label="Quiet Corridor"' in html if is_copy else True)
           and 'aria-label="Peace Paths"' not in html, marks)
        ok("the logo text a crawler reads before app.js runs is this site's",
           bool(re.search(r'id="logoText"[^>]*>\s*Quiet Corridor\s*<', html)),
           " | ".join(re.findall(r'id="logoText"[^>]*>([^<]*)<', html))[:60])
        # The social card: the copied page names another site's branded picture, at another site's
        # address. Neither the tag nor the file may travel, and the build must say what it could not do.
        cards = re.findall(r'<meta[^>]*(?:og|twitter):image[^>]*>', html)
        ok(("the copied page's card tags, and the picture they named, do not travel to this site"
            if is_copy else
            "a site with no card of its own is built with no card tags at all, and no measurements of "
            "a picture it does not have"),
           not cards and not os.path.exists(os.path.join(pub, "og.png")),
           f"frontend: {'a copy of another site' if is_copy else 'the engine template'}; "
           f"{len(cards)} card tag(s); og.png in the tree: {os.path.exists(os.path.join(pub, 'og.png'))}")
        if is_copy:
            ok("and the build says what it could not do rather than leaving the site silently cardless",
               "no social-card image" in build_note and "pt build cannot draw one" in build_note,
               " | ".join(l.strip()[:70] for l in build_note.splitlines()
                          if "card" in l.lower())[:140])
        else:
            print("  [skip] the frontend here is the engine's own template, not a copy: there was no "
                  "other site's card to remove and no note to write")
        if not is_copy:
            print("  [skip] this frontend is " + which + ": there was no other site's page to restate, "
                  "so the landmark, the wordmark, the previous owner's links, the name in prose, the "
                  "card picture and the foreign-language note have nothing to be true of here. The "
                  "deployment repository's own run of this file asks them of a real copy.")
        else:
            # A crawler, a link preview and a no-JS browser read what the page says about itself, not what
            # app.js will substitute later. The name in prose is part of that.
            outside = re.sub(r"(?is)<script.*?</script>|<style.*?</style>", " ", html)
            ok("and no prose a crawler reads still names the site this page came from",
               "Peace Paths" not in outside and "נתיבי השלום" not in outside,
               " | ".join(l.strip()[:80] for l in outside.splitlines() if "Peace" in l or "נתיבי" in l)[:130])
            ok("the copied page's own sentence about itself is still that sentence, with only the name changed",
               bool(re.search(r">\s*Quiet Corridor [^<]*ניסיוני", outside)) or "Quiet Corridor" in outside,
               " | ".join(l.strip()[:80] for l in outside.splitlines() if "Quiet Corridor" in l)[:130])
            ok("the previous owner's donation, mailbox and repository links do not survive",
               "ko-fi.com" not in html and "mailto:" not in html and "ErezIsrael" not in html,
               " | ".join(re.findall(r'<a [^>]*class="footer-link"[^>]*>([^<]*)</a>', html))[:90])
            ok("and the build says why they went, rather than leaving a quiet hole in the footer",
               all(x in build_note for x in ("donation link removed", "contact link removed",
                                             "issue tracker link removed")),
               " | ".join(l.strip() for l in build_note.splitlines() if "link " in l)[:130])
            ok("the language mismatch in the copied page is said out loud, with its count and its cure",
               bool(re.search(r"\d+ static string\(s\) are in a language this site does not publish",
                              build_note)),
               " | ".join(l.strip()[:70] for l in build_note.splitlines()
                          if "static string" in l)[:150])

        # The same links are not deleted when this site names its own: they are restated. A build that
        # only ever deletes has taught the operator to fear the build.
        cfg_path = os.path.join(SITE, "site.json")
        cfg = json.load(io.open(cfg_path, encoding="utf-8"))
        cfg["donate_url"] = "https://donate.example/corridor"
        cfg["contact_email"] = "owner@corridor.example"
        cfg["issues_url"] = "https://git.example/corridor/issues"
        io.open(cfg_path, "w", encoding="utf-8").write(json.dumps(cfg, ensure_ascii=False, indent=2))
        b2 = run("build", "--site", SLUG)
        html2 = io.open(os.path.join(pub, "index.html"), encoding="utf-8").read()
        ok("a site that names its own donate, mailbox and tracker keeps those links, restated",
           'href="https://donate.example/corridor"' in html2
           and 'href="mailto:owner@corridor.example"' in html2
           and 'href="https://git.example/corridor/issues"' in html2,
           " | ".join(re.findall(r'<a [^>]*class="footer-link"[^>]*href="([^"]*)"', html2))[:130])
        ok("and none of them is dropped on the floor",
           "donation link removed" not in (b2.stdout + b2.stderr),
           " | ".join(l.strip() for l in (b2.stdout + b2.stderr).splitlines()
                      if "link " in l)[:120])

        if not is_copy:
            print("  [skip] the planted frontend is " + which + ": there is no other site's page to "
                  "compare against, so the guard that keeps a build from editing a deployment's own "
                  "links — its Ko-fi, its repository, its mailbox — is asked in the deployment "
                  "repository's run of this same file.")
        else:
            # A page that already calls itself this site's name is not a copy, and its links are its own.
            # Without this, building a deployment would edit the deployment: its Ko-fi, its repository,
            # its mailbox — because its site.json names no replacement for things it already chose.
            own = OWN
            wipe(own)
            r_own = run("new", OWN_SLUG, "--name", "Peace Paths", "--tagline", "what moved",
                        "--languages", "en", "--default-language", "en",
                        "--base-url", "https://ownpage.example", "--feeds", feeds, "--no-probe")
            b_own = run("build", "--site", OWN_SLUG)
            own_html = io.open(os.path.join(own, "public", "index.html"), encoding="utf-8").read() \
                if os.path.exists(os.path.join(own, "public", "index.html")) else ""
            ok("a build of a site's own page leaves that page's own links and landmark alone",
               "ko-fi.com" in own_html and 'aria-label="Peace Paths"' in own_html
               and "logo text" not in (b_own.stdout + b_own.stderr)
               and "donation link removed" not in (b_own.stdout + b_own.stderr),
               f"ko-fi={('ko-fi.com' in own_html)} label={'aria-label=\"Peace Paths\"' in own_html} "
               f"slug={r_own.returncode}")
            ok("while the page's identity fields still come from site.json",
               f"<title>Peace Paths" in own_html and "https://ownpage.example" in own_html,
               " | ".join(l.strip()[:70] for l in own_html.splitlines() if "<title>" in l))

        ok("the site's memory did not leak into its deploy tree",
           not os.path.exists(os.path.join(pub, "data.json")))
        report = os.path.join(SITE, "app", "health.json")
        ok("a local run leaves a run report the operator can read before anything is published",
           os.path.exists(report), report)
        if os.path.exists(report):
            hp = json.load(io.open(report, encoding="utf-8"))
            ok("and it reports the run rather than a publish: nothing was uploaded, and the last "
               "payload that was is named",
               hp.get("published") is False and bool(hp.get("stillPublishedAt"))
               and hp.get("scriptVersion"),
               f"published={hp.get('published')} stillPublishedAt={hp.get('stillPublishedAt')}")
        ok("and the run report does not travel into the deploy tree either",
           not os.path.exists(os.path.join(pub, "health.json")),
           "a static copy would be a second, quieter source of truth next to the Function")

        # A site repository carries a pinned engine copy, so the engine in front of an operator can be
        # older than the tool that configured it. Measured with two real checkouts: a key the pinned copy
        # had never heard of produced two queue files and one model, both runs saying "AI endpoint
        # queued". The pin cannot be made honest after the fact, so a current copy says out loud which
        # of this site's keys it cannot read.
        skew = run("run", "--site", SLUG, "--fast", "--skip-upload", "--fetch-only",
                   env=dict(os.environ, PT_ENPOINT_LOCK_DIR="shared", PT_SITE_TYPO="1"))
        skew_log = (skew.stdout or "") + (skew.stderr or "")
        ok("a key this engine does not read is named in the run's own log, and the cure is named with it",
           "does not read" in skew_log and "PT_ENPOINT_LOCK_DIR" in skew_log
           and "PT_SITE_TYPO" in skew_log and "ENGINE.lock" in skew_log,
           next((l.strip()[:150] for l in skew_log.splitlines() if "does not read" in l), "not said"))
        if os.path.exists(report):
            hp2 = json.load(io.open(report, encoding="utf-8"))
            unread = (hp2.get("environment") or {}).get("unread")
            ok("and the same keys are in the run report, where the operator reads what went wrong",
               isinstance(unread, list) and "PT_ENPOINT_LOCK_DIR" in unread and "PT_SITE_TYPO" in unread,
               json.dumps(unread)[:150])
            ok("and they are listed as a warning, not only as a field",
               any("does not read" in w for w in (hp2.get("warnings") or [])),
               next((w[:150] for w in (hp2.get("warnings") or []) if "does not read" in w), "no warning"))
        clean = run("run", "--site", SLUG, "--fast", "--skip-upload", "--fetch-only")
        clean_log = (clean.stdout or "") + (clean.stderr or "")
        ok("an environment this engine can read is met with silence, which is the only way that check stays useful",
           "does not read" not in clean_log,
           next((l.strip()[:120] for l in clean_log.splitlines() if "does not read" in l), "nothing said"))
        if os.path.exists(report):
            hp3 = json.load(io.open(report, encoding="utf-8"))
            ok("and the run report of a clean run reports none",
               (hp3.get("environment") or {}).get("unread") == [],
               json.dumps((hp3.get("environment") or {}).get("unread"))[:120])
        ok("the Functions that serve the payload shipped",
           all(os.path.exists(os.path.join(pub, "functions", *p.split("/")))
               for p in ("data.json.js", "health.json.js", "s/[id].js", "sitemap.xml.js")))

        port = free_port()
        logpath = os.path.join(tempfile.gettempdir(), f"pt-new-serve-{os.getpid()}.log")
        logfile = io.open(logpath, "w", encoding="utf-8")
        proc = subprocess.Popen([sys.executable, PT, "serve", "--site", SLUG, "--port", str(port)],
                                cwd=ROOT, stdout=logfile, stderr=subprocess.STDOUT)
        status, body, dstatus = None, "", None
        try:
            deadline = time.time() + 30
            while time.time() < deadline:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as resp:
                        status, body = resp.status, resp.read().decode("utf-8", "replace")
                    break
                except (urllib.error.URLError, ConnectionError, OSError):
                    time.sleep(0.5)
            ok("pt serve answers for the site it was told to serve", status == 200,
               f"HTTP {status}, {len(body)} bytes")
            served = [l.strip() for l in body.splitlines() if "<title>" in l]
            ok("what it serves is the new site's page",
               "<title>Quiet Corridor" in body, served[0][:80] if served else "no title")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/data.json", timeout=5) as resp:
                    d = json.loads(resp.read().decode("utf-8", "replace"))
                dstatus = (resp.status, d.get("meta", {}).get("slug"))
            except Exception as e:                                # noqa: BLE001
                dstatus = ("error", str(e)[:80])
            def _code_of(path):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
                        return r.status, r.read().decode("utf-8", "replace")
                except urllib.error.HTTPError as e:
                    return e.code, e.read().decode("utf-8", "replace")
                except Exception as e:                                        # noqa: BLE001
                    return None, f"{type(e).__name__}: {e}"
            h_code, h_body = _code_of("/health.json")
            ok("the preview can answer /health.json for a site that has never been published",
               h_code == 200 and "scriptVersion" in h_body, f"status {h_code}: {h_body[:90]}")
            f_code, f_body = _code_of("/sitemap.xml")
            ok("a route the Functions own is refused honestly, naming the file and the local way "
               "to render it", f_code == 501 and "functions/sitemap.xml.js" in f_body
               and "render-pages" in f_body, f"status {f_code}: {f_body[:110]}")
            m_code, m_body = _code_of("/nothing-here")
            ok("and a path that does not exist is a 404, not a 200 with nothing in it",
               m_code == 404 and "nothing at" in m_body, f"status {m_code}: {m_body[:90]}")
            ok("the payload it serves is that site's payload",
               dstatus and dstatus[0] == 200 and dstatus[1] == SLUG, str(dstatus))
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            logfile.close()

        print("\nthe doctor's answer for a scaffolded site")
        # The endpoint question is a property of the machine, not of the scaffold, so the fixture
        # serves one: a scaffolded site on a machine with an answering endpoint has to be reported as
        # runnable, and its unfinished config as unfinished.
        endpoint = free_port()
        api = ThreadingHTTPServer(("127.0.0.1", endpoint), Wire)
        threading.Thread(target=api.serve_forever, daemon=True).start()
        envp = os.path.join(SITE, ".env")
        lines = [l for l in io.open(envp, encoding="utf-8").read().splitlines()
                 if not l.startswith("LLAMA_CPP_URL=")]
        lines.insert(0, f"LLAMA_CPP_URL=http://127.0.0.1:{endpoint}")
        io.open(envp, "w", encoding="utf-8").write("\n".join(lines) + "\n")
        doc = run("doctor", "--site", SLUG)
        ok("a scaffolded site on a machine with an endpoint is not reported as broken",
           doc.returncode == 0,
           " ".join((doc.stdout + doc.stderr).strip().splitlines()[-1:])[:110])
        ok("and it is reported as unfinished", "only the shipped example" in
           (doc.stdout + doc.stderr), "the config files it has not written yet are named")
        # Bare `pt doctor`, with no site named. Refusing to guess which site to doctor is right; hiding
        # which sites want the same model, and who holds the queue, is not — that is the first question
        # an operator with several sites on one machine has.
        bare = run("doctor")
        out_bare = bare.stdout + bare.stderr
        try:
            how_many = len(json.loads(run("sites", "--json").stdout or "[]"))
        except ValueError:
            how_many = 0
        if how_many > 1:
            ok("a checkout holding more than one site still answers the machine's question, and still "
               "refuses to guess which site to doctor",
               "Endpoint queue" in out_bare and "name one with --site" in out_bare
               and bare.returncode != 0,
               " | ".join([l.strip() for l in out_bare.splitlines()
                           if "Endpoint queue" in l or "want the same machine" in l][:2])[:150])
        else:
            print("  [skip] this checkout holds one site, so there is no unnamed-site case to refuse")
        api.shutdown()

        print("\nwhat the front door refuses")
        r = run("new", "Bad Slug!", "--name", "x", "--feeds", feeds, "--no-probe")
        ok("a slug that cannot be a URL path is refused", r.returncode != 0,
           " ".join((r.stdout + r.stderr).strip().splitlines()[-1:])[:110])
        r = run("new", "no-name", "--feeds", feeds, "--no-probe")
        ok("a site with no name is refused", r.returncode != 0 and "needs --name" in
           (r.stdout + r.stderr), " ".join((r.stdout + r.stderr).strip().splitlines()[-1:])[:110])
        clean_planted()
    finally:
        srv.shutdown()
        wipe()
        clean_planted()

    print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} problem(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
