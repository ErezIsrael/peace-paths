#!/usr/bin/env python3
"""Does the shared corpus actually prevent amnesia?

The corpus exists because RSS returns about a week of items, so a run that failed to fetch something
lost it forever (audit 34: 276 rows of a site's history deleted by one nightly run). Five things are
asserted, against fixture feeds served from localhost — no model, no Cloudflare, no real publisher.
The letters name the sections, not the order they run in:

  A. a feed that answers is stored; a second ask for it is a `304`, not a re-download; a `304` is not
     recorded as a feed failure; and when the feed then dies, its earlier items come back;
  E. twelve fetch threads on one sqlite3 connection lose nothing — the failure the first real
     deployment run produced, which the engine's own counters did not show;
  B. two sites reading the same wire store it once — while each keeps its own payload and seen-store;
  C. a feed that dies mid-week does not empty the page it filled yesterday;
  D. `PT_CORPUS=off` still runs, and an unusable corpus path is reported, never fatal;
  F. a body stamp and an exchange stamp are different facts: a feed answered `304` for ever keeps a
     green `failing: []` while its content ages, so the ages of bodies are reported by name, and a
     corpus written by the older schema (no body column) is migrated and not misread as stale.

    python tools/check-corpus.py
"""
import importlib.util
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    except (AttributeError, ValueError):
        pass

fails = []
# Per process, not per machine. Two batteries on one machine ran this check at the same time and the
# first line of the other run was rmtree(TMP): both then failed rows about a corpus neither had written.
TMP = tempfile.mkdtemp(prefix="pt-corpus-check-")
CORPUS = os.path.join(TMP, "corpus", "articles.sqlite")
SLUGS = ("corpus-a", "corpus-b")
STATE = {"dead": False, "asks": 0, "etag": '"w1"', "items": 0}


def ok(name, cond, detail=""):
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}{' — ' + detail if detail else ''}")
    if not cond:
        fails.append(name)


def tail(text, n=2, limit=120):
    return " ".join((text or "").strip().splitlines()[-n:])[:limit]


def lines_with(text, needle):
    return [l.strip() for l in (text or "").splitlines() if needle in l.lower()]


class Feed(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, body=b"", ctype="application/rss+xml", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/kill":
            STATE["dead"] = True
            return self._send(200, b"ok", "text/plain")
        if path == "/revive":
            STATE["dead"] = False
            return self._send(200, b"ok", "text/plain")
        if path.startswith("/feed"):
            STATE["asks"] += 1
            if STATE["dead"]:
                return self._send(500, b"gone", "text/plain")
            # /feed and /feed/<ns> are different feeds: different items, different validator.
            # Section E needs many feeds at once; one payload served fourteen times would
            # exercise the connection and not the store.
            ns = path[len("/feed"):].strip("/")
            tag = f"{ns}/" if ns else ""
            label = f" [{ns}]" if ns else ""
            etag = STATE["etag"] + (":" + ns if ns else "")
            if self.headers.get("If-None-Match", "") == etag:
                return self._send(304, b"", extra={"ETag": etag})
            count = int(self.path.split("days=")[1][:2]) if "days=" in self.path else 3
            items = []
            for i in range(count):
                items.append(
                    f"<item><title>Corridor step {i}{label} — customs and freight</title>"
                    f"<link>http://wire.example/{tag}step{i}</link>"
                    f"<pubDate>{time.strftime('%a, %d %b %Y %H:%M:%S GMT', time.gmtime(time.time() - 3600 * (i + 1)))}</pubDate>"
                    f"<description>The corridor customs and freight agreement, stage {i}.</description>"
                    f"<source>Wire Service</source></item>")
            STATE["items"] = count
            body = ("<?xml version='1.0' encoding='UTF-8'?><rss version='2.0'><channel>"
                    "<title>Wire Service</title>" + "".join(items) + "</channel></rss>").encode()
            return self._send(200, body, extra={"ETag": etag})
        self.send_error(404)


def load_pipeline(corpus_path):
    """Import the engine with its corpus pointed at a scratch file."""
    os.environ["PT_CORPUS"] = corpus_path
    spec = importlib.util.spec_from_file_location("pt_pipeline",
                                                  os.path.join(ROOT, "ai-analyze-prod.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_pt(*argv, env=None, timeout=300):
    e = dict(os.environ)
    if env:
        e.update(env)
    return subprocess.run([sys.executable, os.path.join(ROOT, "pt.py")] + list(argv),
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          cwd=ROOT, timeout=timeout, env=e)


def make_site(slug, feed_url):
    d = os.path.join(ROOT, "sites", slug)
    os.makedirs(d, exist_ok=True)
    json.dump({"schema_version": 1, "slug": slug, "name": {"en": slug.replace("-", " ").title()},
               "tagline": {"en": "a corpus fixture"},
               "description": {"en": "check-corpus scratch site"},
               "base_url": f"https://{slug}.example", "languages": ["en"],
               "default_language": "en"},
              io.open(os.path.join(d, "site.json"), "w", encoding="utf-8"), indent=1)
    json.dump([{"id": "trade-corridor", "name": {"en": "The trade corridor"},
                "description": {"en": "Customs, rail and freight agreements along the corridor."},
                "keywords": ["corridor", "customs", "freight", "rail"],
                "phases": ["talks", "agreement", "implementation"]}],
              io.open(os.path.join(d, "categories.json"), "w", encoding="utf-8"), indent=1)
    json.dump([["Wire Service", feed_url, "", "Wire Service"]],
              io.open(os.path.join(d, "rss-feeds.json"), "w", encoding="utf-8"), indent=1)
    return d


def payload_rows(path):
    if not os.path.exists(path):
        return -1, None
    d = json.load(io.open(path, encoding="utf-8"))
    return sum(len(s.get("events", [])) for s in d.get("solutions", [])), d.get("meta", {}).get("slug")


def corpus_rows(path):
    if not os.path.exists(path):
        return -1
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
    except sqlite3.Error:
        return -1
    finally:
        conn.close()


def wipe():
    if os.path.isdir(TMP):
        shutil.rmtree(TMP, ignore_errors=True)
    for slug in SLUGS:
        d = os.path.join(ROOT, "sites", slug)
        if os.path.isdir(d):
            for base, _dirs, names in os.walk(d):
                for n in names:
                    try:
                        os.chmod(os.path.join(base, n), 0o600)
                    except OSError:
                        pass
            shutil.rmtree(d, ignore_errors=True)


def main():
    wipe()
    os.makedirs(TMP, exist_ok=True)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Feed)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    feed_url = base + "/feed"
    try:
        # ── A. the contract, in-process, using the engine's own fetcher ──
        print("\na fetched feed is remembered; asking again is a question, not a download")
        mod = load_pipeline(os.path.join(TMP, "corpus-a", "articles.sqlite"))
        conn = mod._corpus_open()
        ok("the corpus opened where PT_CORPUS pointed",
           conn is not None and os.path.exists(mod.CORPUS_FILE),
           os.path.relpath(mod.CORPUS_FILE, TMP) if mod.CORPUS_FILE else "no path")
        first = mod.fetch_rss(feed_url, "Wire Service", 8, "Wire Service", conn)
        ok("the first ask parsed items", len(first) == STATE["items"], f"{len(first)} item(s)")
        stored = corpus_rows(mod.CORPUS_FILE)
        ok("each item was stored once", stored == len(first), f"{stored} row(s) in the corpus")
        validators = conn.execute("SELECT etag, last_status, fails FROM feeds WHERE url = ?",
                                  (feed_url,)).fetchone()
        ok("the feed's validator was kept, and a feed that just answered is not marked failing",
           bool(validators) and validators[0] == STATE["etag"] and validators[1] == 200
           and validators[2] == 0,
           f"etag={validators[0]!r} status={validators[1]} fails={validators[2]}" if validators
           else "no feed row")
        asks = STATE["asks"]
        second = mod.fetch_rss(feed_url, "Wire Service", 8, "Wire Service", conn)
        ok("the second ask was conditional and came back Not Modified",
           second == [] and mod._CORPUS_STATS["notModified"] == 1 and STATE["asks"] - asks == 1,
           f"{STATE['asks'] - asks} request(s), notModified={mod._CORPUS_STATS['notModified']}")
        ok("a 304 is not recorded as a feed failure", mod._FEED_ERRORS == [],
           json.dumps(mod._FEED_ERRORS)[:100])
        ok("and the corpus did not grow on a Not Modified",
           corpus_rows(mod.CORPUS_FILE) == stored, f"still {stored} row(s)")

        urllib.request.urlopen(base + "/kill", timeout=5)
        dead = mod.fetch_rss(feed_url, "Wire Service", 8, "Wire Service", conn)
        state = conn.execute("SELECT fails, last_status FROM feeds WHERE url = ?",
                             (feed_url,)).fetchone()
        ok("a dead feed is recorded as a failure, and counted against the feed",
           dead == [] and len(mod._FEED_ERRORS) == 1 and state == (1, 500),
           f"fails={state[0] if state else None} status={state[1] if state else None}; "
           + json.dumps(mod._FEED_ERRORS[:1])[:90])
        back = mod._corpus_recover(conn, [("Wire Service", feed_url, "Wire Service")], [],
                                   time.time() - 86400 * 3)
        heads = sorted(str(a.get("title"))[:34] for a in back)
        ok("the dead feed's earlier items come back from the corpus",
           len(back) == stored and all("Corridor step" in h for h in heads),
           f"{len(back)} item(s): " + "; ".join(heads[:2]))
        ok("recovered items carry the publisher, not the aggregator",
           {a.get("source") for a in back} == {"Wire Service"},
           ", ".join(sorted({str(a.get("source")) for a in back})))
        ok("recovery does not hand the same item back twice in one run",
           mod._corpus_recover(conn, [("Wire Service", feed_url, "Wire Service")], back,
                               time.time() - 86400 * 3) == [], "no duplicates")
        conn.close()

        # ── E. twelve fetch threads, one connection ──
        print("\nmany feeds at once: the corpus must not lose rows to SQLite's threading rules")
        # The production loop fetches through a ThreadPoolExecutor of twelve. A sqlite3 connection is
        # not safe to *use* from several threads at once, and check_same_thread=False removes the
        # objection, not the hazard: the first real deployment run (72 feeds) answered with 501 store
        # calls, 433 rows, and "articles table: bad parameter or other API misuse" in health.json.
        # So this drives the real function — fetch_all_feeds — at fourteen distinct fixture feeds,
        # and then counts the rows through a connection of the checker's own. A corpus that counts
        # its own calls is how 433 rows out of 501 calls looked green.
        many = os.path.join(TMP, "feeds-many.json")
        urllib.request.urlopen(base + "/revive", timeout=5)          # section A left it dead on purpose
        json.dump([[f"Wire {i:02d}", f"{base}/feed/{i:02d}", "", "Wire Service"]
                   for i in range(1, 15)], io.open(many, "w", encoding="utf-8"), indent=1)
        mod2 = load_pipeline(os.path.join(TMP, "corpus-e", "articles.sqlite"))
        mod2.RSS_FEEDS_FILE = many
        asked = STATE["asks"]
        got = mod2.fetch_all_feeds(age_hours=24 * 30, skip_seen=True)
        want = 14 * 3
        ok("the real fetch loop ran on fourteen fixture feeds on 127.0.0.1, not the deployment's 72",
           len(got) == want and STATE["asks"] - asked >= 14,
           f"{len(got)} item(s) from {STATE['asks'] - asked} request(s)")
        err = mod2._CORPUS_STATS["error"]
        ok("and no write to the corpus failed under twelve threads", err == "", err or "no error reported")
        health = mod2._corpus_health()
        ok("the health block reports no corpus problem either", "error" not in health,
           json.dumps({k: health.get(k) for k in ("stored", "duplicates", "articles", "feeds")}))
        on_disk = corpus_rows(mod2.CORPUS_FILE)
        ok("every item every thread saw is actually in the file", on_disk == want,
           f"{on_disk} of {want} row(s); the engine counted stored={mod2._CORPUS_STATS['stored']} "
           f"duplicates={mod2._CORPUS_STATS['duplicates']}")
        ok("and the counts it publishes are the counts on disk, not the counters it kept",
           health.get("articles") == on_disk and health.get("feeds") == 14,
           f"health articles={health.get('articles')} feeds={health.get('feeds')}, disk={on_disk}")
        again = mod2.fetch_all_feeds(age_hours=24 * 30, skip_seen=True)
        ok("a second round of the same fourteen feeds asks a question instead of downloading",
           mod2._CORPUS_STATS["notModified"] >= 14 and corpus_rows(mod2.CORPUS_FILE) == on_disk,
           f"notModified={mod2._CORPUS_STATS['notModified']}, {len(again)} item(s) re-parsed")
        # Those fourteen feeds go through a local HTTP server, so how much they overlap is up to the
        # machine. This part does not depend on timing luck: twelve threads each storing one feed's
        # worth of items into one connection, which is the shape the deployment's fetch pool has.
        hconn = mod2._corpus_open()
        hconn.execute("DELETE FROM articles")
        hconn.commit()
        hbefore = mod2._CORPUS_STATS["stored"]
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())

        def hammer(i):
            rows = [{"title": f"Hammer {i} step {j}", "link": f"http://hammer.example/{i}/{j}",
                     "date": stamp, "source": "Hammer"} for j in range(12)]
            mod2._corpus_store(hconn, f"http://hammer.example/feed{i}", f"Hammer {i}", "Hammer", rows)

        with ThreadPoolExecutor(max_workers=12) as pool:
            list(pool.map(hammer, range(12)))
        hammered = corpus_rows(mod2.CORPUS_FILE)
        ok("twelve threads storing at once leave exactly the rows they were given",
           hammered == 12 * 12, f"{hammered} of {12 * 12} row(s)")
        ok("and the store reported no failure while doing it",
           mod2._CORPUS_STATS["error"] == "", mod2._CORPUS_STATS["error"] or "no error reported")
        ok("the counters agree with the file, so the health block is not flattering itself",
           mod2._corpus_health().get("articles") == hammered
           and mod2._CORPUS_STATS["stored"] - hbefore == 12 * 12,
           f"health {mod2._corpus_health().get('articles')} rows, counted "
           f"{mod2._CORPUS_STATS['stored'] - hbefore} new, file {hammered}")

        # ── B. two sites, one wire, one copy ──
        print("\ntwo sites on one corpus store the wire once, and keep separate memories")
        urllib.request.urlopen(base + "/revive", timeout=5)
        dir_a = make_site(SLUGS[0], feed_url)
        dir_b = make_site(SLUGS[1], feed_url)
        env = {"PT_CORPUS": CORPUS}
        ra = run_pt("run", "--site", SLUGS[0], "--daily", "--skip-upload", "--fetch-only", env=env)
        ok("site A ran against the corpus", ra.returncode == 0, tail(ra.stdout + ra.stderr))
        pay_a = os.path.join(dir_a, "app", "data.json")
        rows_a, slug_a = payload_rows(pay_a)
        ok("site A published rows from the live feed", rows_a > 0, f"{rows_a} row(s)")
        stored_a = corpus_rows(CORPUS)
        ok("the corpus recorded them", stored_a > 0, f"{stored_a} row(s)")
        rb = run_pt("run", "--site", SLUGS[1], "--daily", "--skip-upload", "--fetch-only", env=env)
        ok("site B ran on the same corpus", rb.returncode == 0, tail(rb.stdout + rb.stderr))
        stored_b = corpus_rows(CORPUS)
        ok("the same wire is stored once for two sites, not twice", stored_b == stored_a,
           f"after A: {stored_a}, after B: {stored_b}")
        pay_b = os.path.join(dir_b, "app", "data.json")
        rows_b, slug_b = payload_rows(pay_b)
        ok("a brand-new site in a checkout with a corpus starts with items it never fetched",
           rows_b > 0 and stored_b == stored_a,
           f"site B published {rows_b} row(s) after a 304 of a feed site A had already fetched")
        ok("yet each site published its own payload under its own name",
           rows_a > 0 and rows_b > 0 and slug_a == SLUGS[0] and slug_b == SLUGS[1],
           f"{slug_a}: {rows_a} row(s), {slug_b}: {rows_b} row(s)")
        # A keyword-prior run marks nothing in the seen-store on purpose (fallbacks and refusals
        # are left unmarked so a later run retries them), so the assertion here is about isolation:
        # separate state directories, and neither site reaching into the checkout's own state.
        root_seen = os.path.join(ROOT, ".state", "seen.json")
        stamp = (os.path.getmtime(root_seen), os.path.getsize(root_seen))             if os.path.exists(root_seen) else None
        sa = os.path.join(dir_a, ".state")
        sb = os.path.join(dir_b, ".state")
        now_stamp = (os.path.getmtime(root_seen), os.path.getsize(root_seen))             if os.path.exists(root_seen) else None
        ok("and each keeps its own state directory, not the checkout's",
           os.path.isdir(sa) and os.path.isdir(sb) and sa != sb and stamp == now_stamp,
           f"root seen.json {'unchanged' if stamp == now_stamp else 'CHANGED by a site run'}")

        # ── C. the wire dies; the page must not forget yesterday ──
        print("\na feed that dies mid-week does not empty the page it filled yesterday")
        urllib.request.urlopen(base + "/kill", timeout=5)
        rows_before, _ = payload_rows(pay_a)
        rc = run_pt("run", "--site", SLUGS[0], "--daily", "--skip-upload", "--fetch-only", env=env)
        out = rc.stdout + rc.stderr
        ok("the run against a dead feed still succeeds", rc.returncode == 0, tail(out))
        rec = lines_with(out, "corpus:")
        ok("and it says out loud where the items came from", bool(rec),
           rec[0][:120] if rec else "no corpus line in the output")
        rows_after, _ = payload_rows(pay_a)
        ok("the page still carries the day it can no longer fetch",
           rows_after >= max(1, rows_before), f"{rows_before} row(s) before, {rows_after} after")

        # ── D. the switches ──
        print("\nthe corpus can be switched off, and an unusable corpus is a warning, not a crash")
        off = run_pt("run", "--site", SLUGS[1], "--daily", "--skip-upload", "--fetch-only",
                     env={"PT_CORPUS": "off"})
        out_off = off.stdout + off.stderr
        ok("PT_CORPUS=off still runs the site", off.returncode == 0, tail(out_off))
        ok("and with no corpus a dead feed recovers nothing",
           "recovered" not in out_off.lower(),
           "no recovery line" if "recovered" not in out_off.lower()
           else lines_with(out_off, "recovered")[0][:110])
        broken = run_pt("run", "--site", SLUGS[1], "--daily", "--skip-upload", "--fetch-only",
                        env={"PT_CORPUS": os.path.join(TMP, "corpus")})
        out_bad = broken.stdout + broken.stderr
        ok("a corpus path that cannot be opened does not stop the run", broken.returncode == 0,
           tail(out_bad))
        warn = lines_with(out_bad, "unavailable")
        ok("and the reason is printed where an operator will read it",
           bool(warn) and os.path.join(TMP, "corpus") in out_bad,
           warn[0][:120] if warn else "no warning printed")

        # ── F. the exchange and the content are two different facts ──
        # Measured by the operator of a real site on 2026-12-07 (ask A8): five of its 72 feeds answer
        # 403/406 to every fetch identity the pipeline can send, and the corpus holds their validators,
        # so every later run is answered `304` and health printed `failing: []` over a body last read
        # weeks ago. Everything below is a fixture on 127.0.0.1: a feed that answers once and is then
        # answered 304 for ever, and a clock that is moved by writing dates, never by waiting.
        print("\na feed that only answers `304` is named for the age of its body, not the health of the exchange")
        mod6 = load_pipeline(os.path.join(TMP, "corpus-f", "articles.sqlite"))
        urllib.request.urlopen(base + "/revive", timeout=5)
        fc = mod6._corpus_open()
        f_url = base + "/feed/age"
        json.dump([["Guardian-ish", f_url, "", "Guardian-ish"]],
                  io.open(os.path.join(TMP, "feeds-f.json"), "w", encoding="utf-8"), indent=1)
        mod6.RSS_FEEDS_FILE = os.path.join(TMP, "feeds-f.json")
        got6 = mod6.fetch_rss(f_url, "Guardian-ish", 8, "Guardian-ish", fc)

        def stamps(conn):
            return conn.execute("SELECT last_fetch, last_body, last_status FROM feeds WHERE url = ?",
                                (f_url,)).fetchone()

        s1 = stamps(fc)
        ok("an answer with a body stamps the exchange *and* the body",
           bool(got6) and s1 and s1[0] and s1[1] and s1[2] == 200,
           f"fetch={s1[0]!r} body={s1[1]!r} status={s1[2] if s1 else None}")
        mod6.fetch_rss(f_url, "Guardian-ish", 8, "Guardian-ish", fc)
        # Both stamps are second-granular, and the two asks land in the same second: so the exchange
        # stamp is pushed back by hand, and the question asked of the engine is whether a `304` pulls
        # it forward while leaving the body stamp alone.
        fc.execute("UPDATE feeds SET last_fetch = ? WHERE url = ?",
                   ((datetime.now(timezone.utc) - timedelta(seconds=900)).isoformat()[:19], f_url))
        fc.commit()
        s2 = stamps(fc)
        mod6.fetch_rss(f_url, "Guardian-ish", 8, "Guardian-ish", fc)
        s3 = stamps(fc)
        ok("a `304` moves the exchange stamp and leaves the body stamp where it was",
           s3 and s3[0] > s2[0] and s3[1] == s1[1],
           f"fetch {s2[0]} → {s3[0]}; body {s1[1]} → {s3[1]}")
        ok("and while the body is fresh, nothing is called overdue",
           mod6._corpus_body_ages().get("stale") == [],
           json.dumps(mod6._corpus_body_ages().get("stale"))[:120])

        def backdate(conn, days, column="last_body"):
            iso = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()[:19]
            conn.execute(f"UPDATE feeds SET {column} = ? WHERE url = ?", (iso, f_url))
            conn.commit()
            return iso

        backdate(fc, 26)
        ages = mod6._corpus_body_ages()
        named = [r for r in ages.get("stale") or [] if r["url"] == f_url]
        ok("a body 26 days old is named, with its age and where the date came from",
           len(named) == 1 and 25 <= named[0]["days"] <= 26 and named[0]["from"] == "body",
           json.dumps(named[:1]))
        ok("and the exchange being current does not rescue it",
           ages.get("fresh", 0) == 0 and ages.get("staleDays") == mod6.FEED_BODY_STALE_DAYS,
           json.dumps({k: ages.get(k) for k in ("fresh", "staleDays")}))
        ok("the health block carries it, so it is reportable and not only printed",
           any(r.get("url") == f_url for r in (mod6._corpus_health().get("bodyStale") or [])),
           json.dumps(mod6._corpus_health().get("bodyStale"))[:160])

        # A corpus written by the previous schema has no body column at all. It must not be read as a
        # warehouse of overdue feeds: the age falls back to the last item that feed stored.
        old_db = os.path.join(TMP, "corpus-old", "articles.sqlite")
        os.makedirs(os.path.dirname(old_db), exist_ok=True)
        oc = sqlite3.connect(old_db)
        oc.executescript("""
            CREATE TABLE feeds (url TEXT PRIMARY KEY, name TEXT, publisher TEXT, etag TEXT,
                                last_modified TEXT, last_fetch TEXT, last_status INTEGER,
                                entries INTEGER, fails INTEGER DEFAULT 0);
            CREATE TABLE articles (key TEXT PRIMARY KEY, feed_url TEXT, feed TEXT, publisher TEXT,
                                   url TEXT, title TEXT, snippet TEXT, published TEXT,
                                   pub_ts INTEGER, fetched_at TEXT);
            """)
        long_ago = (datetime.now(timezone.utc) - timedelta(days=4)).isoformat()[:19]
        oc.execute("INSERT INTO feeds (url, name, last_fetch, last_status, entries) "
                   "VALUES (?, 'Old Row', ?, 200, 3)", (f_url, long_ago))
        oc.execute("INSERT INTO articles (key, feed_url, feed, url, title, pub_ts, fetched_at) "
                   "VALUES ('k1', ?, 'Old Row', 'http://wire.example/1', 'Old item', ?, ?)",
                   (f_url, int(time.time()) - 4 * 86400, long_ago))
        oc.commit()
        oc.close()
        mod7 = load_pipeline(old_db)
        mod7.RSS_FEEDS_FILE = os.path.join(TMP, "feeds-f.json")
        oc2 = mod7._corpus_open()
        has_col = [r[1] for r in oc2.execute("PRAGMA table_info(feeds)").fetchall()]
        ok("an old corpus gains the body column without being rewritten",
           "last_body" in has_col and oc2.execute("SELECT last_body FROM feeds").fetchone()[0] is None,
           f"columns: {has_col}")
        ages7 = mod7._corpus_body_ages()
        ok("a row with no body stamp is measured by the items it stored, not called overdue at once",
           ages7.get("stale") == [], json.dumps(ages7.get("stale"))[:120])
        oc2.execute("UPDATE articles SET fetched_at = ?", ((datetime.now(timezone.utc)
                                                            - timedelta(days=31)).isoformat()[:19],))
        oc2.commit()
        ages8 = mod7._corpus_body_ages()
        named8 = (ages8.get("stale") or [])[0] if ages8.get("stale") else {}
        ok("and when those items are themselves months old it is named, and says the date is inferred",
           named8.get("from") == "item" and named8.get("days", 0) >= 30,
           json.dumps(named8))
        json.dump([["Guardian-ish", f_url, "", "Guardian-ish"],
                   ["Never Asked", base + "/feed/never-asked", "", "Never Asked"]],
                  io.open(os.path.join(TMP, "feeds-f2.json"), "w", encoding="utf-8"), indent=1)
        mod7.RSS_FEEDS_FILE = os.path.join(TMP, "feeds-f2.json")
        ages9 = mod7._corpus_body_ages()
        ok("a feed with no corpus row at all is unknown, never counted fresh",
           any(r.get("url") == base + "/feed/never-asked" for r in (ages9.get("unknown") or []))
           and not any(r.get("url") == base + "/feed/never-asked" for r in (ages9.get("stale") or [])),
           json.dumps(ages9.get("unknown"))[:160])
        fc.close()
        oc2.close()
    finally:
        srv.shutdown()
        wipe()
    print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} problem(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
