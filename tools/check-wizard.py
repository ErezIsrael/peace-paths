#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Does `pt wizard` carry a stranger from a subject to a working site?

`pt new` has a lifecycle check already. The *wizard* is the door a newcomer actually walks through,
and it does things `pt new` never does: it looks for feeds advertised by publisher pages, measures
every candidate, recommends which ones to keep, marks a source that answers but is off-subject, and
asks the model to name the trackers from the headlines it just fetched. Those steps are the ones most
likely to be wrong, and none of them are visible from the `pt new` check.

Nothing here reaches the internet or a language model:

  * the sources are fixture feeds and fixture publisher pages served on 127.0.0.1;
  * the model is a stub that answers the one ask the wizard makes with three proposals — one real,
    one whose words appear in no fetched headline, one with no id — so this check proves the evidence
    gate and the shape gate, not only the happy path.

Run: python tools/check-wizard.py
"""
import io
import json
import os
import shutil
import tempfile
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="backslashreplace")
    except Exception:                                            # noqa: BLE001
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBLEMS = []


def check(label, ok, detail=""):
    print(f"  [{'OK  ' if ok else 'FAIL'}] {label}" + (f" — {detail}" if detail else ""))
    if not ok:
        PROBLEMS.append(label)
    return ok


def die(label, detail):
    check(label, False, detail)
    print("\nABORT: 1 problem(s)")
    sys.exit(1)


# ── a clone: what git tracks is what a newcomer gets ────────────────────────────────────────────
CLONE_FALLBACK = ["ai-analyze-prod.py", "pt.py", "app", "functions", "tools", "tests",
                  "assets/fonts", "site.example.json", "categories.example.json",
                  "vocabulary.example.json", "source-profiles.example.json", "rss-feeds.example.json",
                  "prompts.example.json", "stakeholders.example.json", "taxonomy.example.json",
                  "wrangler.example.toml", ".env.example", ".gitignore", "_routes.json", "README.md"]


def clone_engine(dest):
    try:
        tracked = subprocess.run(["git", "-C", ROOT, "ls-files"], capture_output=True,
                                 text=True, encoding="utf-8", errors="replace",
                                 timeout=120).stdout.split("\n")
        files = [f.strip().replace("/", os.sep) for f in tracked if f.strip()]
        how = "git ls-files (what a clone gets)"
    except Exception as exc:                                     # noqa: BLE001
        files, how = [], f"git unavailable ({exc}); using the hand-written list"
    if not files:
        files, how = [], "the hand-written list"
    os.makedirs(dest, exist_ok=True)
    copied = 0
    for rel in (files or CLONE_FALLBACK):
        if any(part in (".state", ".locks", "staging", "public", ".git") for part in rel.split(os.sep)):
            continue
        if os.path.basename(rel) in ("data.json", "seen.json", "translation-cache.json"):
            continue
        src = os.path.join(ROOT, rel)
        if os.path.isfile(src):
            dst = os.path.join(dest, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(src, dst)
            copied += 1
    for ex in glob_examples(ROOT):
        dst = os.path.join(dest, ex)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(os.path.join(ROOT, ex), dst)
        copied += 1
    print(f"  staged {copied} file(s) into {dest} — listed from {how}")
    return dest


def glob_examples(src):
    out = []
    for name in sorted(os.listdir(src)):
        if name.endswith(".example.json") or name in (".env.example", ".gitignore"):
            out.append(name)
    return out


# ── the fixture world ───────────────────────────────────────────────────────────────────────────
CORRIDOR_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Corridor Wire</title><link>http://127.0.0.1/</link>
<description>corridor freight</description>
<item><title>Customs officers opened the second checkpoint at the crossing</title>
<link>http://127.0.0.1/a1</link><guid>a1</guid><pubDate>Wed, 02 Dec 2026 06:00:00 +0000</pubDate>
<description>Two more lanes for freight at the corridor crossing.</description>
<source url="http://regional.example">Regional Desk</source></item>
<item><title>Freight trains resume on the northern corridor after track repairs</title>
<link>http://127.0.0.1/a2</link><guid>a2</guid><pubDate>Tue, 01 Dec 2026 06:00:00 +0000</pubDate>
<description>Operators say the corridor is back to a daily freight timetable.</description>
<source url="http://rail.example">Rail Bulletin</source></item>
<item><title>The transport ministry published a ten-year corridor plan</title>
<link>http://127.0.0.1/a3</link><guid>a3</guid><pubDate>Mon, 30 Nov 2026 06:00:00 +0000</pubDate>
<description>The plan names three corridor upgrades and a customs single window.</description>
<source url="http://wire.example">Wire Service</source></item>
</channel></rss>"""

BLOG_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Corridor Blog</title><link>http://127.0.0.1/blog</link>
<description>blog</description>
<item><title>A customs single window would cut corridor waits by a day</title>
<link>http://127.0.0.1/b1</link><guid>b1</guid><pubDate>Tue, 01 Dec 2026 09:00:00 +0000</pubDate>
<description>The corridor freight operators association asked for one window.</description></item>
<item><title>Corridor freight volumes hit a record in November</title>
<link>http://127.0.0.1/b2</link><guid>b2</guid><pubDate>Mon, 30 Nov 2026 09:00:00 +0000</pubDate>
<description>A corridor record, the operators said.</description></item>
</channel></rss>"""

WEATHER_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Weather Wire</title><link>http://127.0.0.1/w</link>
<description>weather</description>
<item><title>Weather forecast: sunny and dry across the region this week</title>
<link>http://127.0.0.1/w1</link><guid>w1</guid><pubDate>Tue, 01 Dec 2026 05:00:00 +0000</pubDate>
<description>Highs in the twenties, light wind.</description></item>
</channel></rss>"""

PAGE_ADVERTISING_A_FEED = """<!doctype html><html><head><title>Regional Desk</title>
<link rel="alternate" type="application/rss+xml" title="Regional Desk — corridor coverage"
      href="/rss.xml"></head>
<body><p>a publisher page, advertising one feed in the head</p></body></html>"""

PAGE_WITH_A_LINK_TO_A_FEED = """<!doctype html><html><head><title>Corridor Blog</title></head>
<body><p>Our coverage in plain RSS: <a href="/transport/rss">subscribe by RSS</a></p></body></html>"""

# A source that carries the subject perfectly well, in a language the operator did not type the
# subject in. A word-overlap measure calls that 0% and would throw the source away; the wizard has to
# say that the measure is blind here rather than pretend the number is a judgement.
HEBREW_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>קו המטענים</title><link>http://127.0.0.1/he</link>
<description>correidor coverage in Hebrew</description>
<item><title>רכבת מטענים חדשה בצפון לאחר תיקוני מסילה</title>
<link>http://127.0.0.1/h1</link><guid>h1</guid><pubDate>Wed, 02 Dec 2026 07:00:00 +0000</pubDate>
<description>מסלול מטענים חדש נפתק בצפון.</description></item>
<item><title>רשות המסים פתחה מסלול מכס חדש במעבר הגבול</title>
<link>http://127.0.0.1/h2</link><guid>h2</guid><pubDate>Tue, 01 Dec 2026 07:00:00 +0000</pubDate>
<description>מסלול מכס חדש במעבר.</description></item>
<item><title>משרד התחבורה פרסם תוכנית אסטרטגית להעברת סחורות</title>
<link>http://127.0.0.1/h3</link><guid>h3</guid><pubDate>Mon, 30 Nov 2026 07:00:00 +0000</pubDate>
<description>תוכנית להעברת סחורות בעשור הקרוב.</description></item>
</channel></rss>"""

PAGE_WITH_NOTHING = """<!doctype html><html><head><title>Quiet Publisher</title></head>
<body><p>no advertised feed and no conventional path here</p></body></html>"""

# Answers, on-subject, and useless: everything in it is months old, so a run that reads the last
# week would fetch it and publish nothing. This is the trap a relevance-ranked query feed walks into,
# and the probe is what sees it coming.
STALE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Last Year's Corridor Wire</title><link>http://127.0.0.1/s</link>
<description>old corridor news</description>
<item><title>Customs closed the checkpoint at the corridor crossing for a week</title>
<link>http://127.0.0.1/s1</link><guid>s1</guid><pubDate>Tue, 02 Jun 2026 06:00:00 +0000</pubDate>
<description>The corridor crossing was shut.</description></item>
<item><title>A freight train collision stopped corridor traffic</title>
<link>http://127.0.0.1/s2</link><guid>s2</guid><pubDate>Mon, 01 Jun 2026 06:00:00 +0000</pubDate>
<description>Corridor freight halted for two days.</description></item>
</channel></rss>"""

# The three answers the stub model gives: one tracker the evidence supports, one it does not, and
# one with no id. The last two must be dropped by the engine, loudly, in front of the operator.
STUB_ANSWER = {
    "why": "the corridor story in this sample is about crossings, customs and freight",
    "categories": [
        {"id": "checkpoint-openings", "name": "Checkpoint openings",
         "description": "crossings announced, built and opened along the corridor",
         "icon": "\U0001f6a7", "keywords": ["customs", "checkpoint", "crossing"],
         "phases": ["announced", "under construction", "operational"]},
        {"id": "deep-water-harbor", "name": "Deep water harbor",
         "keywords": ["harbor", "berth", "terminal"],
         "phases": ["proposed", "built"]},
        {"name": "a proposal with no id at all", "keywords": ["customs", "freight", "corridor"],
         "phases": ["a", "b"]},
    ],
}

# Every fixture feed carries its pubDates as a calendar date, and the pipeline drops items older than the
# run's window. Written for 2026-12-02, these bodies stopped being "recent" a week later and the wizard started
# reporting one row where it should report the corridor rows it kept by keyword. So the dates are shifted
# whole: the newest item stays as fresh, and the stale feed stays as stale, no matter when this is run.
from datetime import datetime, timedelta, timezone as _tz
from email.utils import format_datetime, parsedate_to_datetime

_EPOCH = datetime(2026, 12, 2, 6, 0, tzinfo=_tz.utc)
_SHIFT = datetime.now(_tz.utc).replace(microsecond=0) - _EPOCH


def redate(body):
    try:
        import re as _re
    except ImportError:                                              # pragma: no cover
        return body

    def move(m):
        try:
            d = parsedate_to_datetime(m.group(1))
        except (TypeError, ValueError):
            return m.group(0)
        if d.tzinfo is None:
            d = d.replace(tzinfo=_tz.utc)
        return "<pubDate>" + format_datetime(d + _SHIFT, usegmt=True) + "</pubDate>"

    return _re.sub(r"<pubDate>([^<]*)</pubDate>", move, body, flags=_re.I)


PATHS = {"/": PAGE_ADVERTISING_A_FEED,
         "/press": PAGE_WITH_A_LINK_TO_A_FEED,
         "/quiet": PAGE_WITH_NOTHING,
         "/rss.xml": redate(CORRIDOR_RSS),
         "/hebrew/rss": redate(HEBREW_RSS),
         "/transport/rss": redate(BLOG_RSS),
         "/stale/rss": redate(STALE_RSS),
         "/weather/rss": redate(WEATHER_RSS)}

ASKED = {"chat": 0}
REQUESTS = {}                                   # every path the fixture server was actually asked for


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        return

    def _send(self, body, ctype):
        raw = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _search_results(self):
        """A metasearch answer in the shape a self-hosted SearXNG answers with: {"results": [{"url"}]}.

        The mix is not decorative. It is the mix a real search for "Red Sea port railway news" produced
        on the operator's own SearXNG: two pages from one real publisher, an encyclopedia entry, a
        WhatsApp link, and two PDFs — alongside a feed-shaped URL and a direct link to a feed. What the
        wizard does with this answer is the whole difference between a site with six trackers' worth of
        sources and a site built on a chat link.
        """
        p = self.server.server_address[1]
        return {"query": "corridor freight", "results": [
            {"title": "Regional Desk — corridor coverage", "url": f"http://127.0.0.1:{p}/"},
            {"title": "A Regional Desk article", "url": f"http://127.0.0.1:{p}/press"},
            {"title": "The corridor blog, in RSS", "url": f"http://127.0.0.1:{p}/hebrew/rss"},
            {"title": "Encyclopedia entry about corridors",
             "url": "https://en.wikipedia.org/wiki/Transport_corridor"},
            {"title": "A group discussing the corridor", "url": "https://web.whatsapp.com/corridor"},
            {"title": "An academic study of the corridor", "url": f"http://127.0.0.1:{p}/study.pdf"},
            {"title": "The ministry's full report",
             "url": "https://transport.example.org/reports/eilat_train.pdf"},
        ]}

    def do_GET(self):
        path = self.path.split("?")[0]
        REQUESTS[path] = REQUESTS.get(path, 0) + 1
        if path == "/search":
            return self._send(json.dumps(self._search_results()), "application/json")
        if path == "/study.pdf":
            return self._send("%PDF-1.4 a report nobody should fetch to find a feed", "application/pdf")
        if path == "/v1/models":
            return self._send(json.dumps({"data": [{"id": "stub-model"}]}), "application/json")
        if path in PATHS:
            return self._send(PATHS[path], "application/rss+xml" if "rss" in path else "text/html")
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            req = json.loads(self.rfile.read(n).decode("utf-8"))
        except ValueError:
            req = {}
        ASKED["chat"] += 1
        system = " ".join(str(m.get("content", "")) for m in req.get("messages", [])
                          if m.get("role") == "system")
        answer = STUB_ANSWER if "brand-new news tracker" in system else {"categories": []}
        self._send(json.dumps({"choices": [{"message": {"role": "assistant",
                                                        "content": json.dumps(answer)}}]}),
                   "application/json")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def refused_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    try:
        s.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass                                    # nothing is connected on Windows; closing is enough
    s.close()
    return p


def pt(clone, *argv, env=None, stdin=None):
    # A checker has no keyboard, so every wizard run here is driven with --yes: the answers file and
    # the defaults answer everything, and a required answer that is missing must stop the run rather
    # than be guessed. Section G is the exception: it drives the *asked* path with --interactive.
    if argv and argv[0] == "wizard" and "--yes" not in argv and "--interactive" not in argv:
        argv = argv + ("--yes",)
    e = dict(os.environ, PYTHONIOENCODING="utf-8")
    e.pop("LLAMA_CPP_URL", None)
    e.pop("PT_SITE_DIR", None)
    if env:
        e.update(env)
    p = subprocess.run([sys.executable, os.path.join(clone, "pt.py")] + list(argv),
                       input=stdin, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", cwd=clone, env=e, timeout=900)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def main():
    # Scratch belongs to the process that made it. This path used to be a fixed name, and two
    # batteries on one machine — a deployment and a vendored site, run at the same time — both used
    # it: one deleted the directory while the other was inside it, and the run died with WinError 145
    # "The directory is not empty". The check was fine; it was just not alone.
    base = tempfile.mkdtemp(prefix="pt-wizard-check-")
    clone = clone_engine(os.path.join(base, "engine"))

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    dead = refused_port()
    root = f"http://127.0.0.1:{port}"

    # the deployment's own memory, to prove a wizard never touches it
    keeper = []
    for name in ("seen.json", "translation-cache.json"):
        fp = os.path.join(ROOT, ".state", name)
        keeper.append((fp, os.path.getmtime(fp), os.path.getsize(fp)) if os.path.exists(fp) else (fp, None, None))

    answers_dir = os.path.join(base, "answers")
    os.makedirs(answers_dir, exist_ok=True)

    def answer_file(name, data):
        fp = os.path.join(answers_dir, name + ".json")
        json.dump(data, io.open(fp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        return fp

    print("\nA. a subject, an operator's pages, and no AI endpoint on this machine")
    a = answer_file("a", {
        "subject": "customs and freight along the transport corridor",
        "urls": [f"{root}/", f"{root}/press", f"{root}/weather/rss", f"http://127.0.0.1:{dead}/rss.xml"],
        "queries": ["corridor freight"],
        "keep": "recommended",
        "base_url": "https://wiza.example",
    })
    rc_a, out_a = pt(clone, "wizard", "--slug", "wiza", "--answers", a,
                     "--no-web", "--no-search-feeds")
    sys.stdout.write("".join(f"    | {ln}\n" for ln in out_a.splitlines() if ln.strip()))
    check("`pt wizard` completes with no model on the machine", rc_a == 0, f"exit {rc_a}")

    site = os.path.join(clone, "sites", "wiza")
    check("the site directory the wizard named is the one it built", os.path.isdir(site))
    sjson = json.load(io.open(os.path.join(site, "site.json"), encoding="utf-8"))
    check("the subject line became the site's identity, not a placeholder name",
          str(sjson.get("name", {}).get("en", "")).startswith("Customs"),
          f"name={sjson.get('name')!r}")
    check("the address was written into the site, not left blank",
          sjson.get("base_url") == "https://wiza.example", f"base_url={sjson.get('base_url')!r}")

    feeds = json.load(io.open(os.path.join(site, "rss-feeds.json"), encoding="utf-8"))
    urls = [f[1] for f in feeds]
    check("a feed advertised by a publisher page the operator pasted was discovered and kept",
          any(u.endswith("/rss.xml") for u in urls), str(urls))
    check("a feed reachable only from a link on the page was discovered too",
          any(u.endswith("/transport/rss") for u in urls), str(urls))
    check("the recommendation dropped the source that answered but is off the subject",
          not any(u.endswith("/weather/rss") for u in urls), str(urls))
    check("a source that never answered was not written into the site",
          str(dead) not in " ".join(urls), str(urls))
    check("the off-subject source was still measured and shown, with the reason",
          "keep: general" in out_a and "no answer" in out_a,
          [ln.strip() for ln in out_a.splitlines() if "keep: general" in ln or "no answer" in ln][:2])
    check("and it says what the recommendation means, in numbers, before asking",
          "keep = it answers" in out_a and "15%" in out_a,
          [ln.strip() for ln in out_a.splitlines() if "keep = it answers" in ln][:1])

    cats = json.load(io.open(os.path.join(site, "categories.json"), encoding="utf-8"))
    check("with no endpoint the tracker file is a placeholder, and says so",
          len(cats) == 1 and cats[0]["id"] == "wiza-subject" and "placeholder" in out_a,
          [c["id"] for c in cats])

    payload = os.path.join(site, "app", "data.json")
    check("the first run wrote the payload inside the site directory", os.path.exists(payload))
    data = json.load(io.open(payload, encoding="utf-8"))
    rows = [e for s in data.get("solutions", []) for e in s.get("events", [])]
    check("a placeholder tracker file with no keywords publishes nothing, as it must",
          len(rows) == 0, f"{len(rows)} row(s)")
    check("and the wizard says why, in words the operator can act on",
          "placeholder with no" in out_a and "categories.json" in out_a,
          [ln.strip() for ln in out_a.splitlines() if "placeholder with no" in ln][:1])

    pub = os.path.join(site, "public", "index.html")
    check("the deploy tree was built", os.path.exists(pub))
    html = io.open(pub, encoding="utf-8").read()
    title = [ln for ln in html.splitlines() if "<title>" in ln][0].strip()
    check("the built page names this site, not the one the template came from",
          "Customs" in title and "Peace Paths" not in title, title[:90])
    robots = io.open(os.path.join(site, "public", "robots.txt"), encoding="utf-8").read()
    check("the built robots.txt advertises this site's sitemap",
          "https://wiza.example/sitemap.xml" in robots,
          [ln for ln in robots.splitlines() if ln.startswith("Sitemap")])
    check("the first thing the operator is told to read is in the site",
          os.path.exists(os.path.join(site, "START-HERE.md")))

    print("\nB. the same flow with a model endpoint: the trackers come from the fetched headlines")
    b = answer_file("b", {
        "subject": "customs and freight along the transport corridor",
        "urls": [f"{root}/rss.xml", f"{root}/transport/rss"],
        "queries": ["corridor freight"],
        "keep": "all",
        "base_url": "https://wizb.example",
    })
    rc_b, out_b = pt(clone, "wizard", "--slug", "wizb", "--answers", b,
                     "--no-web", "--no-search-feeds", "--skip-run",
                     "--llama-url", f"http://127.0.0.1:{port}")
    sys.stdout.write("".join(f"    | {ln}\n" for ln in out_b.splitlines() if ln.strip()))
    check("`pt wizard` completes with an endpoint", rc_b == 0, f"exit {rc_b}")
    check("the ask was actually made", ASKED["chat"] >= 1, f"{ASKED['chat']} chat call(s)")
    site_b = os.path.join(clone, "sites", "wizb")
    cats_b = json.load(io.open(os.path.join(site_b, "categories.json"), encoding="utf-8"))
    ids = [c["id"] for c in cats_b]
    check("the tracker the fetched headlines support was installed",
          ids == ["checkpoint-openings"], str(ids))
    check("a tracker whose keywords appear in no fetched headline was refused, in front of the operator",
          "no keyword appears in a single fetched headline" in out_b,
          [ln.strip() for ln in out_b.splitlines() if "dropped" in ln][:3])
    check("a proposal with no usable id was refused too",
          any("path segment" in ln for ln in out_b.splitlines()),
          [ln.strip() for ln in out_b.splitlines() if "dropped" in ln][:3])
    env_b = io.open(os.path.join(site_b, ".env"), encoding="utf-8").read()
    check("the endpoint the operator gave on the command line is in the site's .env",
          f"LLAMA_CPP_URL=http://127.0.0.1:{port}" in env_b,
          [ln for ln in env_b.splitlines() if ln.startswith("LLAMA_CPP_URL")])
    check("and the Cloudflare secrets are still empty, because publishing is not this command's job",
          "CLOUDFLARE_API_TOKEN=" in env_b and "CLOUDFLARE_KV_NAMESPACE_ID=" in env_b and
          "two sites in one namespace" in env_b,
          [ln for ln in env_b.splitlines() if ln.startswith("CLOUDFLARE")][:2])

    # The claim worth proving: a tracker the model proposed from fetched headlines is a tracker the
    # keyword prior can actually use. The run is done without the model, so the rows that survive
    # were kept by the keywords the proposal wrote — no model verdict anywhere in them.
    rc_b2, out_b2 = pt(clone, "run", "--site", "wizb", "--daily", "--skip-upload", "--fetch-only")
    if rc_b2:
        sys.stdout.write("".join(f"    | {ln}\n" for ln in out_b2.splitlines() if ln.strip()))
    payload_b = os.path.join(site_b, "app", "data.json")
    check("the site the wizard built runs, with no model in the run at all",
          rc_b2 == 0 and os.path.exists(payload_b), f"exit {rc_b2}")
    data_b = json.load(io.open(payload_b, encoding="utf-8"))
    rows_b = [e for s in data_b.get("solutions", []) for e in s.get("events", [])]
    check("the proposed tracker's own keywords kept the corridor rows",
          len(rows_b) >= 2, f"{len(rows_b)} row(s), trackers={[s['id'] for s in data_b.get('solutions', [])]}")
    check("they are filed under the proposed tracker, not a placeholder",
          [s["id"] for s in data_b.get("solutions", [])] == ["checkpoint-openings"],
          [s["id"] for s in data_b.get("solutions", [])])
    sources_b = sorted({str(e.get("source")) for e in rows_b})
    check("a row names the source the operator picked, and an article's feed is kept separate from it",
          sources_b and all("127.0.0.1" in s for s in sources_b), sources_b)
    check("the fixture feeds declare no publisher, so the fallback is the feed's own label",
          len(sources_b) <= 2, sources_b)

    print("\nC. and D: what it refuses, and what it refuses to guess")
    c = answer_file("c", {"subject": "the corridor", "urls": [f"http://127.0.0.1:{dead}/rss.xml"],
                          "queries": ["corridor"], "keep": "all", "base_url": "https://wizc.example"})
    rc_c, out_c = pt(clone, "wizard", "--slug", "wizc", "--answers", c,
                     "--no-web", "--no-search-feeds")
    check("a subject whose sources never answer is refused rather than scaffolded",
          rc_c != 0 and "not one candidate" in out_c, f"exit {rc_c}")
    check("and nothing was left behind where the site would have been",
          not os.path.exists(os.path.join(clone, "sites", "wizc")),
          os.listdir(os.path.join(clone, "sites")) if os.path.isdir(os.path.join(clone, "sites")) else "")
    d = answer_file("d", {"urls": [f"{root}/rss.xml"], "queries": ["x"], "keep": "all"})
    rc_d, out_d = pt(clone, "wizard", "--slug", "wizd", "--answers", d,
                     "--no-web", "--no-search-feeds")
    check("it asks for the subject instead of inventing one, and says how to answer it",
          rc_d != 0 and '"subject"' in out_d, f"exit {rc_d}")
    e_ans = answer_file("e", {"subject": "corridor freight and customs", "urls": [f"{root}/rss.xml"],
                              "queries": ["corridor"], "keep": "all", "base_url": "https://wize.example"})
    rc_e, out_e = pt(clone, "wizard", "--slug", "wize", "--answers", e_ans,
                     "--no-web", "--no-search-feeds", "--skip-run", "--no-probe")
    if rc_e:
        sys.stdout.write("".join(f"    | {ln}\n" for ln in out_e.splitlines() if ln.strip())[-3000:])
    check("--no-probe is honoured, and says out loud that nothing was fetched",
          "none of these were fetched" in out_e and "blind" in out_e,
          [ln.strip() for ln in out_e.splitlines() if "no-probe" in ln][:1])
    check("it is an override, so it does scaffold — the operator asked for that, loudly",
          rc_e == 0 and os.path.isdir(os.path.join(clone, "sites", "wize")), f"exit {rc_e}")
    if os.path.isdir(os.path.join(clone, "sites", "wize")):
        shutil.rmtree(os.path.join(clone, "sites", "wize"))

    for fp, mtime, size in keeper:
        if mtime is None:
            continue
        now = (os.path.getmtime(fp), os.path.getsize(fp))
        check(f"the wizard did not touch this checkout's own {os.path.basename(fp)}",
              now == (mtime, size), f"{os.path.basename(fp)}: was {size} bytes")

    print("\nE. the pages the operator named that advertise nothing")
    f = answer_file("f", {"subject": "corridor freight and customs",
                          "urls": [f"{root}/quiet", f"{root}/rss.xml"],
                          "queries": ["corridor"], "keep": "recommended",
                          "languages": ["he", "en"],
                          "base_url": "https://wizf.example"})
    rc_f, out_f = pt(clone, "wizard", "--slug", "wizf", "--answers", f,
                     "--no-web", "--no-search-feeds", "--skip-run")
    check("a page that advertises nothing is reported as a dead end, and the run goes on with the "
          "feed the operator gave directly",
          rc_f == 0 and "advertised" in out_f and "rss.xml" in out_f, f"exit {rc_f}")
    check("the discovered feed still made it into the site",
          any(u.endswith("/rss.xml") for u in
              [x[1] for x in json.load(io.open(os.path.join(clone, "sites", "wizf", "rss-feeds.json"),
                                               encoding="utf-8"))]),
          "rss-feeds.json")
    sf = json.load(io.open(os.path.join(clone, "sites", "wizf", "site.json"), encoding="utf-8"))
    check("a site published in another language gets its name written in that language's slot, not only English",
          set(sf.get("name", {})) >= {"en", "he"}, f"name={sf.get('name')!r} languages={sf.get('languages')}")
    start_here = io.open(os.path.join(clone, "sites", "wizf", "START-HERE.md"), encoding="utf-8").read()
    check("and the note says out loud that a copied string is not a translation",
          "not a translation" in start_here,
          [ln for ln in start_here.splitlines() if "not a translation" in ln][:1])

    print("\nH. when only general sources can feed a run, that is said and chosen, not hidden")
    h = answer_file("h", {"subject": "municipal bond auctions in Finland",
                          "urls": [f"{root}/rss.xml", f"{root}/weather/rss"],
                          "queries": ["municipal bonds"], "keep": "recommended",
                          "base_url": "https://wizh.example"})
    rc_h, out_h = pt(clone, "wizard", "--slug", "wizh", "--answers", h,
                     "--no-web", "--no-search-feeds", "--skip-run")
    check("it does not quietly scaffold a site on sources it just called off the subject",
          "carries your subject in its own headlines" in out_h and "general source(s)" in out_h,
          [ln.strip() for ln in out_h.splitlines() if "general source(s)" in ln][:2])
    feeds_h = json.load(io.open(os.path.join(clone, "sites", "wizh", "rss-feeds.json"),
                                encoding="utf-8"))
    check("and the general sources it fell back to are the ones written, with the fallback named",
          len(feeds_h) == 2 and "fallback" in out_h.replace("first choice", "fallback"),
          feeds_h)

    print("\nI. a source that answers with last year's news is refused as a recommendation")
    i_ans = answer_file("i", {"subject": "corridor freight and customs",
                              "urls": [f"{root}/stale/rss", f"{root}/rss.xml"],
                              "queries": ["corridor freight"], "keep": "recommended",
                              "base_url": "https://wizi.example"})
    rc_i, out_i = pt(clone, "wizard", "--slug", "wizi", "--answers", i_ans,
                     "--no-web", "--no-search-feeds", "--skip-run")
    check("the stale source is measured, shown and marked",
          "stale" in out_i, [ln.strip() for ln in out_i.splitlines() if "stale" in ln][:2])
    feeds_i = json.load(io.open(os.path.join(clone, "sites", "wizi", "rss-feeds.json"), encoding="utf-8"))
    check("and it is not chosen, because a site that reads it would publish nothing",
          all(not u.endswith("/stale/rss") for u in [x[1] for x in feeds_i]), feeds_i)

    print("\nJ. a source that carries the subject in another language: the measure says what it can see")
    j = answer_file("j", {"subject": "customs and freight along the transport corridor",
                          "urls": [f"{root}/hebrew/rss"], "queries": ["corridor freight"],
                          "keep": "recommended", "base_url": "https://wizj.example"})
    rc_j, out_j = pt(clone, "wizard", "--slug", "wizj", "--answers", j,
                     "--no-web", "--no-search-feeds", "--skip-run")
    check("it is not thrown away for publishing in a language the subject was not typed in",
          rc_j == 0 and any(u.endswith("/hebrew/rss") for u in
                            [x[1] for x in json.load(io.open(
                                os.path.join(clone, "sites", "wizj", "rss-feeds.json"),
                                encoding="utf-8"))]), f"exit {rc_j}")
    check("and the wizard says out loud that its own measure cannot see it",
          "blindness, not a verdict" in out_j and "the language its press writes in" in out_j,
          [ln.strip() for ln in out_j.splitlines() if "blindness" in ln][:1])
    check("and it warns that the site cannot read its own sources, before scaffolding",
          "publish in Hebrew, and this" in out_j
          and "translates out of English into your" in out_j,
          [ln.strip() for ln in out_j.splitlines() if "publish in Hebrew" in ln][:1])

    print("\nG. the questions, asked and answered the way a person at a keyboard answers them")
    g = answer_file("g", {"urls": [f"{root}/rss.xml", f"{root}/press"], "queries": ["corridor"]})
    rc_g, out_g = pt(clone, "wizard", "--slug", "wizg", "--answers", g, "--no-web",
                     "--no-search-feeds", "--interactive", "--skip-run",
                     stdin="the freight corridor through the border crossing\n"
                           "Border Corridor Watch\n\n\nhttps://wizg.example\n2\n")
    check("the asked path completes when a person answers in order",
          rc_g == 0, f"exit {rc_g}")
    check("the subject and the name were heard from the keyboard, not invented",
          "the subject in one line" in out_g and "Border Corridor Watch" in out_g,
          [ln.strip() for ln in out_g.splitlines() if "Border Corridor Watch" in ln][:2])
    sg = json.load(io.open(os.path.join(clone, "sites", "wizg", "site.json"), encoding="utf-8"))
    check("and they are what the site was built with",
          sg["name"]["en"] == "Border Corridor Watch" and "border crossing" in sg["description"]["en"],
          f"name={sg['name']['en']!r}")
    feeds_g = json.load(io.open(os.path.join(clone, "sites", "wizg", "rss-feeds.json"), encoding="utf-8"))
    check("a source chosen by number is the one that was written, exactly",
          len(feeds_g) == 1 and feeds_g[0][1].endswith("/transport/rss"), feeds_g)

    print("\nK. the wizard searches for sources, and says what it searched with")
    k = answer_file("k", {"subject": "corridor freight and customs", "urls": [],
                          "queries": ["corridor freight"], "keep": "all",
                          "base_url": "https://wizk.example", "search_feeds": False})
    rc_k, out_k = pt(clone, "wizard", "--slug", "wizk", "--answers", k,
                     "--search-url", f"{root}/search?q={{query}}&format=json",
                     "--no-search-feeds", "--skip-run")
    check("the searched sources got the site to a payload-worthy set of feeds", rc_k == 0,
          [ln.strip() for ln in out_k.splitlines() if "⚠" in ln][:4])
    check("the endpoint the operator pointed at is named, and named as the thing that ran",
          "search endpoint:" in out_k and "(--search-url)" in out_k
          and "searching with: PT_SEARCH_URL" in out_k,
          [ln.strip() for ln in out_k.splitlines() if "search" in ln.lower()][:3])
    check("a wrapper on PATH does not quietly replace a configured endpoint",
          "searching with: websearch" not in out_k,
          [ln.strip() for ln in out_k.splitlines() if "searching with" in ln][:2])
    check("one page per site, because a search hit is a sample of a site and discovery starts downstairs",
          "advertised by 1 page(s)" in out_k,
          [ln.strip() for ln in out_k.splitlines() if "advertised by" in ln][:1])
    check("the classes it threw away are counted out loud, with the reason as a class",
          "why they were dropped" in out_k and "encyclopedia" in out_k and "sharing link" in out_k
          and f"document, not a page{chr(215)}2" in out_k,
          [ln.strip() for ln in out_k.splitlines() if "dropped" in ln][:3])
    feeds_k = json.load(io.open(os.path.join(clone, "sites", "wizk", "rss-feeds.json"),
                                encoding="utf-8"))
    urls_k = [x[1] for x in feeds_k]
    check("the publisher found by search reached the site through its advertised feed",
          any(u.endswith("/rss.xml") for u in urls_k), urls_k)
    check("a search hit that is already a feed is used as one, not re-discovered",
          any(u.endswith("/hebrew/rss") for u in urls_k), urls_k)
    check("a PDF is never fetched on the way to finding a feed",
          REQUESTS.get("/study.pdf", 0) == 0, f"requests for /study.pdf: {REQUESTS.get('/study.pdf', 0)}")
    check("and the noise never reaches the site's source list",
          not any("example.org" in u or "whatsapp" in u or "wikipedia" in u for u in urls_k), urls_k)

    print("\nL. a machine with no search at all is told so, and the wizard keeps working")
    l_ans = answer_file("l", {"subject": "corridor freight and customs",
                              "urls": [f"{root}/rss.xml"], "queries": ["corridor freight"],
                              "keep": "all", "base_url": "https://wizl.example"})
    rc_l, out_l = pt(clone, "wizard", "--slug", "wizl", "--answers", l_ans, "--no-search-feeds",
                     "--skip-run", env={"PATH": ""})
    check("it says there is no search, and says what it looked for",
          "no web search on this machine" in out_l and "PT_SEARCH_URL" in out_l
          and "websearch" in out_l,
          [ln.strip() for ln in out_l.splitlines() if "no web search" in ln][:1])
    check("and the run is not stopped by it: the named publisher still becomes the site's source",
          rc_l == 0 and any(u.endswith("/rss.xml") for u in
                            [x[1] for x in json.load(io.open(
                                os.path.join(clone, "sites", "wizl", "rss-feeds.json"),
                                encoding="utf-8"))]), f"exit {rc_l}")

    srv.shutdown()
    shutil.rmtree(base, ignore_errors=True)
    print(f"\n{'PASS: 0 problem(s)' if not PROBLEMS else 'FAIL: %d problem(s)' % len(PROBLEMS)}")
    return 1 if PROBLEMS else 0


if __name__ == "__main__":
    sys.exit(main())
