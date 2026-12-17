#!/usr/bin/env python3
"""
papertrail — a news tracker that reads feeds and publishes a page about a subject.

This file is the engine: fetch feeds, classify against a site's own categories, cluster and resolve
developments, write narratives in the site's languages, publish a payload plus per-tracker history.
What a *site* is — subject, feeds, words, languages, thresholds, where it lives — is configuration.
The contract between engine and site is CONTRACT.md; the rules the engine will not trade away are
docs/invariants.md.
==========================================================

Pipeline:
  [Raw RSS Feed] -> [Extract 1200 chars] -> [Single-article LLM inference]
                                                        |
                                          [me_relevant:true]    [me_relevant:false]
                                                |                       |
                                        [classify category]     [silently drop]
                                        + type, signal_level    |
                                        + source_weight         |
                                                |
                                      [Event Clustering]
                                                |
                                      [Solution Narrative]
                                                |
                                      [Shift Detection]
                                                |
                                          [data.json -> KV]

Modes:
  --fast   — Hourly: fetch recent articles, merge into the published app/data.json
  --daily  — Daily: full fetch (7-day window), overwrite app/data.json
  --narrative — Force narrative rewrite (overrides auto-trigger)
  (default) — Same as --daily

Flags:
  --skip-upload — Skip Cloudflare API upload
  --dry-run — Print output JSON to stdout
  --fetch-only — Only fetch RSS, skip AI (keyword fallback)
  --review-taxonomy — Phase 1 only: propose taxonomy
  --research-categories — Research each category
  --apply-research — Apply research results to categories.json

Schedule: --fast every hour; --daily daily at 2 AM

IMPORTANT — WHERE THIS RUNS:
  This script runs on the AI server (<AI_SERVER_IP>), NOT on the developer laptop.
  The laptop is off most of the time; the site updates regardless.
  Server-side systemd timers (user-level) trigger the updates:
    <slug>-fast.timer  → every couple of hours → ~/.config/systemd/user/<slug>-fast.service
    <slug>-daily.timer → once a day            → ~/.config/systemd/user/<slug>-daily.service
  SSH: ssh <user>@<ai-server>
  Status: pt run --status   (or: python3 ai-analyze-prod.py --status)
  Lock file: .locks/ai-update.lock (fast waits for daily, stale detection at 5min)
"""

import atexit
import json
import sys
import os
import re
import html
import time
import math
import hashlib
import signal
import collections
import concurrent.futures
import sqlite3
import threading
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from urllib.request import urlopen, Request
from urllib.error import URLError, HTTPError

try:
    from bs4 import BeautifulSoup
    HAS_BS4 = True
    # Feeds sometimes put plain text (not markup) in <description>; bs4 warns noisily.
    import warnings
    warnings.filterwarnings("ignore", message=r"The input looks more like a filename than markup")
except ImportError:
    HAS_BS4 = False

# Fix Windows console encoding (works for TTY; fallback for pipes)
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        # stdout is a pipe — wrap in UTF-8 encoder
        import io
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

# ─── Load .env ─────────────────────────────────────────────────────
try:
    from dotenv import load_dotenv
    # PT_DOTENV is the escape hatch for a run that must not inherit this checkout's .env. Without it
    # there is none: load_dotenv(override=True) means a shell variable is overwritten by the file, so a
    # test, a second endpoint, or a queue directory chosen for one run cannot be expressed at all. It
    # also decides where the file is, which is how a checker proves what a run actually read.
    #   PT_DOTENV=off              read nothing but the environment
    #   PT_DOTENV=/path/to/.env    read that file instead of this checkout's
    _asked = (os.environ.get("PT_DOTENV") or "").strip()
    _off = _asked.lower() in ("off", "0", "no", "none")
    if _off:
        print("  .env reading switched off (PT_DOTENV=off): this run reads only the environment")
    else:
        # Try script dir first, then project root (parent of dev-environment)
        _script_dir = os.path.dirname(os.path.abspath(__file__))
        # A second site in the same checkout keeps its own .env. The AI endpoint may be shared by
        # every site on this machine; the KV namespace and Pages project are not, so they are read
        # per site. Only the directory is consulted when it exists, so a run that names no site
        # behaves exactly as it always has.
        _env_path = os.path.abspath(os.path.expanduser(_asked)) if _asked else None
        _site_hint = (os.environ.get("PT_SITE_DIR") or "").strip()
        if not _env_path and _site_hint:
            _site_dir = os.path.abspath(os.path.expanduser(_site_hint))
            if os.path.isdir(_site_dir):
                _env_path = os.path.join(_site_dir, ".env")
        if not _env_path and not _asked:
            # The default lookup only: a named file that is missing must not become this checkout's
            # file, because then "I read the .env you pointed at" would be a claim about a file the run
            # never opened.
            _env_path = os.path.join(_script_dir, ".env")
            if not os.path.exists(_env_path):
                _env_path = os.path.join(os.path.dirname(_script_dir), ".env")
        if os.path.exists(_env_path):
            load_dotenv(_env_path, override=True)
            print(f"  .env loaded from {_env_path}")
        elif _asked:
            print(f"  \u26a0 PT_DOTENV names {_asked} and there is no such file \u2014 this run reads only "
                  "the environment. That is not the same run you asked for.")
except ImportError:
    pass

# A Windows console defaults to cp1252 and dies on a Hebrew or Arabic title. The pipeline prints
# article headlines, site names and feed labels from three scripts, so the output stream is set to
# UTF-8 once, here, rather than at each print.
for _stream in (sys.stdout, sys.stderr):
    try:
        # line_buffering, not just the codec. A service run writes to a log file, where stdout is
        # block-buffered: the whole run's progress sat in a 4 KB buffer and appeared only when the
        # process exited, so a live run looked dead and a finished one looked like it had died at the
        # end. Measured while proving the endpoint queue: a run mid-fetch printed nothing for minutes.
        _stream.reconfigure(encoding="utf-8", errors="backslashreplace", line_buffering=True)
    except (AttributeError, ValueError):
        pass

# ─── Version ─────────────────────────────────────────────────────────
SCRIPT_VERSION = "3.17.0-a-feed-a-filter-and-a-fold-that-measures-first"
# The shape of site.json this engine reads. A site file may declare its own; a number other than this
# one is reported as the gap it is — a file written by a newer tool, read by an older pinned copy.
SITE_SCHEMA_VERSION = 1
SITE_SCHEMA_SEEN = None

# ─── Paths ───────────────────────────────────────────────────────────
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def _resolve_site_root():
    """Which directory a site's own files live in.

    Default: the folder the pipeline script sits in — the single-site layout this deployment
    has always used. Setting nothing therefore changes nothing.

    `PT_SITE_DIR=<path>` points one process at another directory (`sites/<slug>/`), which is how
    one engine checkout runs more than one site. Only a site's own things move: its config files,
    state, locks, staging area and local payload. The engine's code and templates stay where they
    are, and the KV keys stay per-deployment — a second site needs its own namespace, named in
    its own .env, or the two sites would overwrite each other's memory.
    """
    raw = (os.environ.get("PT_SITE_DIR") or "").strip()
    if not raw:
        return _SCRIPT_DIR
    cand = os.path.abspath(os.path.expanduser(raw))
    if not os.path.isdir(cand):
        print(f"\u26a0 PT_SITE_DIR={raw} names no directory \u2014 reading the site's files from "
              f"{_SCRIPT_DIR} instead", file=sys.stderr)
        return _SCRIPT_DIR
    return cand


# A site is a directory of config, not a copy of the machinery.
SITE_ROOT = _resolve_site_root()
_PROJECT_ROOT = SITE_ROOT

# ─── Configuration ───────────────────────────────────────────────────

LLAMA_CPP_URL = os.environ.get("LLAMA_CPP_URL", "http://localhost:8080")
LLAMA_API_KEY = os.getenv("LLAMA_API_KEY", "")

CLOUDFLARE_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN", "")
CLOUDFLARE_ACCOUNT = os.getenv("CLOUDFLARE_ACCOUNT_ID", "")
# Whichever KV namespace this deployment writes to. Deployment-specific like the project id,
# so it is not baked into the code — see wrangler.example.toml.
CLOUDFLARE_KV_NAMESPACE_ID = os.getenv("CLOUDFLARE_KV_NAMESPACE_ID", "")
# No model name is baked in: any OpenAI-compatible server works. Set AI_MODEL, or let the
# pipeline ask the server what it serves (see _resolve_model).
AI_MODEL = os.getenv("AI_MODEL", "")

DATA_DIR = os.path.join(SITE_ROOT, "app")
# One local artifact: app/data.json, the same payload KV serves. The pipeline used to write
# app/solutions.json too — an events-only copy of the same data that nothing read, 1 MB printed
# into the web directory on every run.
DATA_JSON_FILE = os.path.join(DATA_DIR, "data.json")
TAXONOMY_FILE = os.path.join(SITE_ROOT, "taxonomy.json")
STAGING_DIR = os.path.join(SITE_ROOT, "staging")
# A report is a question, not a run. `--settings` and `--status` answer questions about a site, and
# both of them used to create staging/, .locks/ and .state/ in whichever directory they were pointed
# at. Empty runtime directories left behind by a read are indistinguishable from a run that never
# finished, and that is the exact directory an operator of a brand-new site is looking at.
_REPORT_ONLY = any(a in ("--settings", "--status", "--translations") for a in sys.argv[1:])
if not _REPORT_ONLY:
    os.makedirs(STAGING_DIR, exist_ok=True)

MAX_ARTICLES_PER_FEED = 8
MAX_AGE_DAYS = 7
# The fast timer fires every 2 h, with jitter, lock waits and a 15 min timeout —
# a 2 h window therefore drops whatever a delayed run missed. 6 h overlaps three
# runs; the seen-article store below keeps the overlap from costing LLM time.
FAST_AGE_HOURS = 6

# ─── Lock file (prevents fast from running while daily is active) ───
# Location: project root, accessible from both systemd and manual runs
_LOCK_DIR = os.path.join(SITE_ROOT, ".locks")
if not _REPORT_ONLY:
    os.makedirs(_LOCK_DIR, exist_ok=True)
LOCK_FILE = os.path.join(_LOCK_DIR, "ai-update.lock")

# Things that must survive between runs but are neither source config nor output
# (translation cache, seen-article store).
_STATE_DIR = os.path.join(SITE_ROOT, ".state")
if not _REPORT_ONLY:
    os.makedirs(_STATE_DIR, exist_ok=True)

SEEN_STORE_FILE = os.path.join(_STATE_DIR, "seen.json")

# ─── The shared corpus ─────────────────────────────────────────────────────────────
# A fetch is worth keeping. RSS answers with roughly a week of items, so anything a run failed to
# fetch is gone for good — audit 34 measured 276 rows of a site's history lost because one run
# published exactly what a 7-day window happened to return. The corpus is one SQLite file per engine
# checkout, shared by every site in it: the raw items as they arrived, plus each feed's validators so
# that the second site to ask the same host gets a `304 Not Modified` instead of another 429.
#
# What is shared is *raw text*. Judgements stay per site: each site keeps its own seen-store, its own
# vocabulary and its own categories, so the same item can be on-topic for one tracker and off-topic
# for another. Nothing in this section decides what an item means.
CORPUS_OVERRIDE = (os.environ.get("PT_CORPUS") or "").strip()
CORPUS_FILE = "" if CORPUS_OVERRIDE.lower() in ("off", "none", "0") else (
    CORPUS_OVERRIDE or os.path.join(_SCRIPT_DIR, "corpus", "articles.sqlite"))
CORPUS_SCHEMA = 2
# How long a stored item may be used to backfill a feed that has stopped answering. Past that the
# item is not memory, it is stale news. Tunable: corpus_retention_days.
CORPUS_RETENTION_DAYS = 30
# How old a feed's last *body* may get before the run says so out loud. A `304 Not Modified` answers
# the exchange, not the question: measured on a real deployment on 2026-12-07 against all 72 of its
# configured feeds, five (a national paper, two wire services, two rights organisations) return
# 403/406 to every identity this pipeline can send — the predecessor's name, the site-derived string,
# a desktop browser string — and the corpus already holds their validators, so every later run is
# answered `304` and `feeds.failing` stays empty over a body last read weeks ago.
# Tunable: feed_body_stale_days.
FEED_BODY_STALE_DAYS = 14
_CORPUS_CONN = None
_CORPUS_STATS = {"opened": False, "error": "", "stored": 0, "duplicates": 0, "notModified": 0,
                 "recovered": 0, "recoveredFeeds": 0, "dropped": 0}
_CORPUS_LOCK = threading.RLock()


class _CorpusDB:
    """One connection, and a lock that makes the twelve fetch threads take turns on it.

    `check_same_thread=False` only stops sqlite3 objecting to the thread; it does not make one
    connection safe to *use* from several at once. Measured on the first real deployment run, with
    72 feeds over 12 threads and one connection: 501 store calls, 433 rows in the table, and
    "articles table: bad parameter or other API misuse" sitting in health.json. The connection is
    therefore never handed out raw: reads go through `query()` and every statement through the lock.
    A corpus that half-works is worse than one that is off, because the gaps are invisible until the
    day something has to be recovered from them.
    """

    def __init__(self, conn, lock):
        self._conn, self._lock = conn, lock

    def execute(self, sql, params=()):
        with self._lock:
            return self._conn.execute(sql, params)

    def query(self, sql, params=()):
        """Read, and hand back materialised rows: the cursor never outlives the lock."""
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def commit(self):
        with self._lock:
            self._conn.commit()

    def close(self):
        with self._lock:
            self._conn.close()

    @property
    def raw(self):
        """The connection underneath, for the schema setup that runs before any thread exists."""
        return self._conn



def _corpus_open():
    """Open (and create if needed) the corpus. None means this run has no memory of fetches.

    A missing or unwritable corpus is reported, never fatal: the run continues and a failed fetch
    stays unrecoverable, which is the pre-corpus behaviour and the honest alternative to pretending.
    """
    global _CORPUS_CONN
    if not CORPUS_FILE:
        return None
    if _CORPUS_CONN is not None:
        return _CORPUS_CONN
    try:
        folder = os.path.dirname(CORPUS_FILE)
        if folder:
            os.makedirs(folder, exist_ok=True)
        conn = sqlite3.connect(CORPUS_FILE, timeout=20, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=20000")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE IF NOT EXISTS feeds (
                url TEXT PRIMARY KEY, name TEXT, publisher TEXT,
                etag TEXT, last_modified TEXT, last_fetch TEXT, last_body TEXT,
                last_status INTEGER, entries INTEGER, fails INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS articles (
                key TEXT PRIMARY KEY, feed_url TEXT, feed TEXT, publisher TEXT,
                url TEXT, title TEXT, snippet TEXT, published TEXT, pub_ts INTEGER,
                fetched_at TEXT);
            CREATE INDEX IF NOT EXISTS idx_articles_feed_ts
                ON articles(feed_url, pub_ts DESC);
            """)
        conn.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('schema', ?)", (str(CORPUS_SCHEMA),))
        # Schema 2 added `last_body`: the last answer that carried a body, as opposed to `last_fetch`,
        # which also moves on a 304. An existing corpus gains the column empty, and the ages below
        # fall back to the last item that feed stored there — so a migration cannot report a feed that
        # has been healthy all along as overdue.
        try:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(feeds)").fetchall()]
            if cols and "last_body" not in cols:
                conn.execute("ALTER TABLE feeds ADD COLUMN last_body TEXT")
        except sqlite3.Error as e:
            _CORPUS_STATS["error"] = f"feeds table, body column: {e}"[:160]
        conn.commit()
        _CORPUS_CONN = _CorpusDB(conn, _CORPUS_LOCK)
        _CORPUS_STATS["opened"] = True
        return _CORPUS_CONN
    except Exception as e:                                       # noqa: BLE001
        _CORPUS_STATS["error"] = f"{type(e).__name__}: {e}"[:180]
        print(f"  \u26a0 the corpus at {CORPUS_FILE} is unavailable ({_CORPUS_STATS['error']}) "
              "\u2014 this run keeps no memory of what it fetched, so a feed that fails today cannot be "
              "recovered tomorrow", file=sys.stderr)
        return None


def _corpus_state(conn, url):
    if conn is None:
        return None
    try:
        found = conn.query("SELECT etag, last_modified, last_status, fails FROM feeds WHERE url = ?",
                           (url,))
        row = found[0] if found else None
    except sqlite3.Error:
        return None
    if not row:
        return None
    return {"etag": row[0] or "", "last_modified": row[1] or "", "last_status": row[2],
            "fails": row[3] or 0}


def _corpus_note(conn, url, name, publisher, status, entries, etag="", last_modified=""):
    """Record one attempt at one feed. The validator is kept only when the host sent one, and the
    body stamp moves only on an answer that actually carried a body — a 304 refreshes `last_fetch`
    and leaves `last_body` where it was, which is the whole difference between those two columns."""
    if conn is None:
        return
    now_iso = datetime.now(timezone.utc).isoformat()[:19]
    code = int(status or 0)
    body_at = now_iso if 200 <= code < 300 else None
    try:
        conn.execute(
            """INSERT INTO feeds (url, name, publisher, etag, last_modified, last_fetch,
                                  last_body, last_status, entries, fails)
               VALUES (?,?,?,?,?,?,?,?,?,0)
               ON CONFLICT(url) DO UPDATE SET
                   name = excluded.name, publisher = excluded.publisher,
                   etag = CASE WHEN excluded.etag <> '' THEN excluded.etag ELSE feeds.etag END,
                   last_modified = CASE WHEN excluded.last_modified <> ''
                                        THEN excluded.last_modified ELSE feeds.last_modified END,
                   last_fetch = excluded.last_fetch, last_status = excluded.last_status,
                   last_body = CASE WHEN excluded.last_body IS NOT NULL
                                    THEN excluded.last_body ELSE feeds.last_body END,
                   entries = excluded.entries,
                   fails = CASE WHEN excluded.last_status >= 400 OR excluded.last_status = 0
                                THEN feeds.fails + 1 ELSE 0 END""",
            (url, name, publisher or "", etag or "", last_modified or "", now_iso, body_at,
             code, int(entries or 0)))
        conn.commit()
    except sqlite3.Error as e:
        _CORPUS_STATS["error"] = f"feeds table: {e}"[:160]


def _corpus_store(conn, url, name, publisher, articles):
    """Store every item a feed just gave, whatever this site intends to do with it."""
    if conn is None or not articles:
        return
    now_iso = datetime.now(timezone.utc).isoformat()[:19]
    stored = dupes = 0
    try:
        for a in articles:
            key = _article_key(a)
            date_str = a.get("date") or ""
            ts = 0
            if date_str:
                try:
                    ts = int(datetime.fromisoformat(date_str).timestamp())
                except ValueError:
                    ts = 0
            cur = conn.execute(
                """INSERT OR IGNORE INTO articles
                   (key, feed_url, feed, publisher, url, title, snippet, published, pub_ts, fetched_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (key, url, name, a.get("source") or publisher or name, a.get("link") or "",
                 a.get("title") or "", (a.get("snippet") or "")[:1200], date_str, ts, now_iso))
            if cur.rowcount:
                stored += 1
            else:
                dupes += 1
        conn.commit()
    except sqlite3.Error as e:
        _CORPUS_STATS["error"] = f"articles table: {e}"[:160]
        return
    _CORPUS_STATS["stored"] += stored
    _CORPUS_STATS["duplicates"] += dupes


def _corpus_prune(conn):
    """Forget items older than the site's declared memory. The archive in app/data.json is the
    site's published history; the corpus is only a safety net for feeds that stop answering."""
    if conn is None:
        return
    horizon = int(datetime.now(timezone.utc).timestamp()) - CORPUS_RETENTION_DAYS * 86400
    try:
        cur = conn.execute("DELETE FROM articles WHERE pub_ts > 0 AND pub_ts < ?", (horizon,))
        conn.commit()
        _CORPUS_STATS["dropped"] += cur.rowcount or 0
    except sqlite3.Error:
        pass


def _corpus_recover(conn, quiet, fetched, max_age):
    """Give a feed that said nothing this cycle the items it said last time.

    `quiet` is the set of feeds that completed with no articles, or never completed at all. The rows
    come back as articles, so they pass the same age, title-hygiene and dedupe filters as a live
    fetch, and the site's own seen-store decides whether they have already been judged.
    """
    if conn is None or not quiet:
        return []
    horizon = int(max_age)
    have = {_article_key(a) for a in fetched}
    out = []
    feeds_back = 0
    for name, url, publisher in quiet:
        try:
            rows = conn.query(
                """SELECT key, url, title, snippet, published, publisher FROM articles
                   WHERE feed_url = ? AND pub_ts >= ? ORDER BY pub_ts DESC LIMIT ?""",
                (url, horizon, MAX_ARTICLES_PER_FEED))
        except sqlite3.Error:
            continue
        took = 0
        for key, link, title, snippet, published, pub in rows:
            if key in have:
                continue
            have.add(key)
            out.append({"title": title, "link": link, "date": published,
                        "source": pub or publisher or name, "feed": name, "source_domain": "",
                        "snippet": snippet})
            took += 1
        if took:
            feeds_back += 1
    if out:
        _CORPUS_STATS["recovered"] += len(out)
        _CORPUS_STATS["recoveredFeeds"] += feeds_back
        print(f"  \u267b corpus: {len(out)} item(s) recovered for {feeds_back} feed(s) that gave "
              "nothing this run")
    return out


def _corpus_counts():
    conn = _CORPUS_CONN
    if conn is None:
        return {}
    try:
        articles = conn.query("SELECT COUNT(*) FROM articles")[0][0]
        feeds = conn.query("SELECT COUNT(*) FROM feeds")[0][0]
        stale = conn.query("SELECT COUNT(*) FROM feeds WHERE last_status >= 400 "
                           "OR last_status = 0")[0][0]
        oldest = conn.query("SELECT MIN(pub_ts) FROM articles WHERE pub_ts > 0")[0][0]
        newest = conn.query("SELECT MAX(pub_ts) FROM articles WHERE pub_ts > 0")[0][0]
    except sqlite3.Error:
        return {}
    def iso(ts):
        return datetime.fromtimestamp(ts, timezone.utc).isoformat()[:10] if ts else None
    return {"articles": articles, "feeds": feeds, "feedsLastBad": stale,
            "oldest": iso(oldest), "newest": iso(newest)}


def _corpus_body_ages(stale_days=None):
    """How long ago each feed this site reads last gave a **body**, and which are overdue.

    `feeds.failing` answers "did the exchange fail". It cannot answer "did content arrive": a feed
    whose validators the corpus holds is answered `304` forever, so a site that the host has blocked
    looks exactly like a site that is quietly current. Measured on a real deployment (2026-12-07, all
    72 configured feeds): five return 403/406 to every identity this pipeline can send — the old
    project name, the site-derived string, a desktop browser string — and every run since has been
    answered `304`, while the report said `failing: []`.

    A corpus row written before the body column existed has no body stamp, so the age falls back to
    the last item that feed actually stored there, and each row says which of the two it came from
    (`from`: `body` or `item`). A feed with neither is not overdue, it is unknown, and is listed as
    that rather than counted fresh.
    """
    conn = _CORPUS_CONN
    if conn is None:
        return {}
    days = int(stale_days if stale_days is not None else FEED_BODY_STALE_DAYS)
    try:
        wanted = [(name, url) for name, url, _ft, _pub in map(_feed_entry, load_rss_feeds())]
    except SystemExit:
        return {}
    if not wanted:
        return {}
    now = datetime.now(timezone.utc)
    stale, unknown, fresh = [], [], 0
    for name, url in wanted:
        try:
            row = conn.query(
                """SELECT f.last_body, f.last_fetch,
                          (SELECT MAX(a.fetched_at) FROM articles a WHERE a.feed_url = f.url)
                   FROM feeds f WHERE f.url = ?""", (url,))
        except sqlite3.Error:
            continue
        if not row:
            unknown.append({"name": name, "url": url, "lastBody": None, "days": None,
                            "from": "never fetched into this corpus"})
            continue
        last_body, last_fetch, last_item = row[0]
        if last_body:
            stamp, whence = last_body, "body"
        elif last_item:
            stamp, whence = last_item, "item"
        elif last_fetch:
            stamp, whence = last_fetch, "attempt"
        else:
            unknown.append({"name": name, "url": url, "lastBody": None, "days": None,
                            "from": "a corpus row with no date in it"})
            continue
        try:
            then = datetime.fromisoformat(str(stamp)[:19])
        except ValueError:
            unknown.append({"name": name, "url": url, "lastBody": str(stamp)[:19], "days": None,
                            "from": "an unreadable date stamp"})
            continue
        if then.tzinfo is None:
            then = then.replace(tzinfo=timezone.utc)
        age = (now - then).days
        if age >= days:
            stale.append({"name": name, "url": url, "lastBody": str(stamp)[:10], "days": age,
                          "from": whence})
        else:
            fresh += 1
    stale.sort(key=lambda r: -(r["days"] or 0))
    return {"staleDays": days, "fresh": fresh, "stale": stale, "unknown": unknown}


def _report_body_ages():
    """Say, in the run, what the feed column cannot: whose body is old."""
    ages = _corpus_body_ages()
    if not ages:
        return
    for r in ages["stale"][:12]:
        print(f"  \u26a0 {r['name']}: no body from this feed for {r['days']} days "
              f"(last read {r['lastBody']}, from its last {r['from']}) \u2014 a `304` answers the "
              "exchange, not the content")
    if len(ages["stale"]) > 12:
        print(f"  \u26a0 {len(ages['stale']) - 12} more feed(s) in the same state; health.json names "
              "all of them")
    if ages["unknown"]:
        print(f"  \u2139 {len(ages['unknown'])} feed(s) have no recorded body in this corpus at all "
              "(never fetched here, or fetched and never answered with one)")
    return ages


def _corpus_health():
    """What the shared corpus did this run, and what it holds.

    `enabled: false` is a statement about this deployment, not a pass: with no corpus, a feed
    that fails today is unrecoverable tomorrow, and no amount of green in the other columns says
    otherwise.
    """
    block = {"enabled": bool(CORPUS_FILE), "retentionDays": CORPUS_RETENTION_DAYS,
             "stored": _CORPUS_STATS["stored"], "duplicates": _CORPUS_STATS["duplicates"],
             "notModified": _CORPUS_STATS["notModified"],
             "recovered": _CORPUS_STATS["recovered"],
             "recoveredFeeds": _CORPUS_STATS["recoveredFeeds"],
             "dropped": _CORPUS_STATS["dropped"]}
    block.update(_corpus_counts())
    ages = _corpus_body_ages()
    if ages:
        # The two questions a feed column cannot separate, kept apart on purpose: the exchange, and
        # the content. `failing` is the first; `bodyStale` is the second.
        block["bodyStaleDays"] = ages["staleDays"]
        block["bodyFresh"] = ages["fresh"]
        block["bodyStale"] = ages["stale"][:20]
        block["bodyStaleTotal"] = len(ages["stale"])
        block["bodyUnknown"] = len(ages["unknown"])
    if _CORPUS_STATS["error"]:
        block["error"] = _CORPUS_STATS["error"]
    return block


def cmd_corpus_status():
    """What the corpus holds, and what each feed last did."""
    print(f"corpus: {CORPUS_FILE or 'disabled (PT_CORPUS=off)'}")
    conn = _corpus_open()
    if conn is None:
        if _CORPUS_STATS["error"]:
            print(f"  \u2717 unusable: {_CORPUS_STATS['error']}")
            return 1
        print("  disabled \u2014 every failed fetch is unrecoverable")
        return 0
    counts = _corpus_counts()
    print("  " + json.dumps(counts, ensure_ascii=False))
    print(f"  retention: {CORPUS_RETENTION_DAYS} days")
    rows = conn.query("""SELECT name, url, last_fetch, last_body, last_status, entries, fails,
                             etag <> '' AS has_etag FROM feeds
                      ORDER BY fails DESC, last_fetch DESC LIMIT 15""")
    if not rows:
        print("  no feed has been fetched into this corpus yet")
        return 0
    print("  feed                          last fetch            last body           status  "
          "items  fails  validator")
    for name, url, last, body, status, entries, fails, has_etag in rows:
        label = (name or url)[:28]
        print(f"  {label:<30} {str(last)[:19]:<22}{str(body)[:19] or '-':<22}{str(status):<8}"
              f"{str(entries):<7}{str(fails):<7}{'etag' if has_etag else '-'}")
    ages = _corpus_body_ages()
    if ages:
        print(f"\n  this site's feeds, by the age of their last body "
              f"(overdue past {ages['staleDays']} days — site.json \u2192 feed_body_stale_days):")
        print(f"    {ages['fresh']} fresh, {len(ages['stale'])} overdue, {len(ages['unknown'])} "
              "with no body recorded")
        for r in ages["stale"]:
            print(f"    \u26a0 {(r['name'] or r['url'])[:34]:<36} {r['days']:>4} days  "
                  f"last {r['lastBody']}  (its last {r['from']})")
        for r in ages["unknown"][:6]:
            print(f"    \u2139 {(r['name'] or r['url'])[:34]:<36}    \u2014  {r['from']}")
        print("    a `304 Not Modified` refreshes the exchange and not the content: an overdue row")
        print("    is a feed this site is reading out of its own memory, not out of the wire.")
    return 0


# ═══════════════════════════════════════════════════════════════════════
# The endpoint queue — one model, more than one site
# ═══════════════════════════════════════════════════════════════════════
# The lock above belongs to a site and stops that site racing itself. It says nothing about a
# neighbour: two sites in one checkout, pointed at one LLAMA_CPP_URL, both fetch (cheap, and the
# corpus makes the second fetch nearly free) and then both start sending batches to one GPU. What
# that costs is not visible from a dashboard: a run whose model pass takes three times as long, and
# which is then killed by the timeout of its own service unit, mid-publish.
#
# So the stages that ask the model a question take a second lock, keyed by the endpoint rather than by
# the site, and kept in the engine checkout rather than in the site directory. Fetching is not covered
# by it: fetch touches no model, and serialising it would make every site wait for the slowest
# publisher. `--fetch-only` makes no model call, so it does not join the queue either.
#
# The key is the host rather than the whole URL, because the contended resource is the machine
# serving the weights: http://host:8080 and http://host:8080/v1 share one queue. A checkout's sites
# share a queue; two separate checkouts on one machine pointing at one endpoint do not, which is what
# the "sites live in one checkout" shape of this engine is for.
# The queue directory. Unset means this checkout's own .locks, which is what a single deployment needs.
# A machine running more than one checkout of the engine — which is what the pinned-copy workflow creates —
# must point them all at one directory, or each checkout queues itself and the endpoint is contended
# anyway, quietly.
ENDPOINT_LOCK_DIR = (os.environ.get("PT_ENDPOINT_LOCK_DIR") or "").strip()
# Where a checkout leaves a breadcrumb saying which endpoint it is asking. Machine-level on purpose: it is
# how one checkout learns that a neighbour checkout exists. It is a hint, not a lock: it never gates a run.
ENDPOINT_HINT_DIR = os.path.expanduser(
    (os.environ.get("PT_ENDPOINT_HINT_DIR") or "~/.papertrail/endpoint-holders").strip())
ENDPOINT_LOCK_OFF = (os.environ.get("PT_ENDPOINT_LOCK") or "").strip().lower() in ("off", "none", "0")
# How long a site waits its turn before it stops rather than crowds in. Tunable:
# endpoint_wait_minutes. Keep it below the timeout of your shortest service unit, or the queue's
# patience is replaced by a kill and nobody is told which happened.
ENDPOINT_WAIT_MINUTES = 8
ENDPOINT_POLL_SECONDS = 15
# A model pass can be slow, so a holder that has been quiet this long is dead rather than busy.
ENDPOINT_STALE_SECONDS = 900
_ENDPOINT_LOCK_PATH = ""            # the queue file we hold; "" when we hold nothing
_ENDPOINT_STATS = {"url": "", "queued": False, "disabled": False, "contended": False,
                   "waitedSeconds": 0, "heldForSeconds": 0, "timedOut": False,
                   "blockedBy": None, "tookOverFrom": None}


def _fmt_secs(seconds):
    seconds = int(max(0, seconds))
    return f"{seconds // 60}m{seconds % 60:02d}s"


def _endpoint_url():
    return str(globals().get("LLAMA_CPP_URL") or "").strip()


# -- configuration this checkout's engine has never heard of ------------------
# A site repository carries a pinned copy of the engine. Its operator configures the site they were
# told to configure, and an older copy answers by ignoring the instruction. PT_ENDPOINT_LOCK_DIR on a
# v0.8.0 copy produced two queue files and one model, each run printing "🔐 AI endpoint queued".
# The pin is correct and the instruction is correct; the silence is the defect, so the engine reads its
# own source for the names it reads and reports the ones it has never heard of.
_ENV_NAME_RE = re.compile(r"\b((?:PT|PP)_[A-Z][A-Z0-9_]{2,})\b")


def _known_env_names():
    """The PT_/PP_ names this engine mentions anywhere in its own file, plus the CLI beside it."""
    names = set()
    for f in (os.path.abspath(__file__), os.path.join(_SCRIPT_DIR, "pt.py")):
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                names |= set(_ENV_NAME_RE.findall(fh.read()))
        except OSError:
            pass
    return set(n for n in names if not n.startswith("_"))


def _unread_env():
    """Environment names set for this run that this engine never reads."""
    known = _known_env_names()
    return sorted(k for k in os.environ
                  if (k.startswith("PT_") or k.startswith("PP_")) and k not in known)


_UNREAD_ENV = _unread_env()


def _note_unread_env():
    if not _UNREAD_ENV:
        return
    print(f"  ⚠ {len(_UNREAD_ENV)} environment variable(s) this engine does not read: "
          + ", ".join(_UNREAD_ENV)
          + " — this checkout is engine " + SCRIPT_VERSION
          + ". If a setup tool wrote them, this copy is older than that tool: check ENGINE.lock "
            "and bump the pin.")


def endpoint_lock_path():
    """The queue file for this endpoint, or "" when there is nothing to queue for."""
    if ENDPOINT_LOCK_OFF:
        return ""
    url = _endpoint_url()
    if not url:
        return ""
    from urllib.parse import urlsplit
    parts = urlsplit(url if "//" in url else "//" + url)
    host = (parts.netloc or parts.path).lower().strip("/")
    if not host:
        return ""
    digest = hashlib.sha1(host.encode("utf-8")).hexdigest()[:10]
    lock_dir = ENDPOINT_LOCK_DIR or os.path.join(_SCRIPT_DIR, ".locks")
    return os.path.join(lock_dir, f"ai-endpoint-{digest}.lock")


def _endpoint_host_key():
    """The host this run asks, or "" when it asks nothing. The queue is keyed by host, not by URL: a site
    at http://h:8080 and a site at http://h:8080/v1 are the same model."""
    url = _endpoint_url()
    if not url:
        return ""
    from urllib.parse import urlsplit
    parts = urlsplit(url if "//" in url else "//" + url)
    return (parts.netloc or parts.path).lower().strip("/")


def _endpoint_hint_path(host=None):
    host = host or _endpoint_host_key()
    if not host:
        return ""
    h = hashlib.sha1(host.encode("utf-8")).hexdigest()[:10]
    c = hashlib.sha1(os.path.abspath(_SCRIPT_DIR).encode("utf-8")).hexdigest()[:10]
    return os.path.join(ENDPOINT_HINT_DIR, f"{h}-{c}.json")


def _endpoint_warn_other_checkouts():
    """A fresh breadcrumb from another checkout, for the same endpoint, means the queue is not one queue.
    Nothing here stops the run: the point is that the operator learns it from the run log rather than
    from two sites timing out against each other across a model that is busy."""
    others = _endpoint_other_checkouts()
    _ENDPOINT_STATS["otherCheckouts"] = [{"checkout": o.get("checkout"), "site": o.get("site"),
                                          "queueDir": o.get("queue_dir")} for o in others]
    if not others:
        return
    if ENDPOINT_LOCK_DIR:
        where = f"queue directory {ENDPOINT_LOCK_DIR}, so these checkouts are taking turns"
        fix = ""
    else:
        where = "each queue in its own .locks, so they are not taking turns at " + _endpoint_host_key()
        fix = ("\n     fix: set PT_ENDPOINT_LOCK_DIR to one directory every checkout on this machine "
               "can write to, and they will share one queue")
    who = ", ".join(f"{o.get('site') or '?'} in {o.get('checkout') or '?'}" for o in others)
    print(f"  \u26a0 {len(others)} other checkout(s) of this engine are asking the same AI endpoint, "
          f"{where}: {who}" + fix)
    return others


def _endpoint_hint_write():
    """One small record per (endpoint host, checkout): who is asking this model, from which checkout.
    Written after a claim succeeds, dropped when the queue is given back."""
    path = _endpoint_hint_path()
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            slug = _site_meta().get("slug") or os.path.basename(_SCRIPT_DIR)
        except Exception:                                            # noqa: BLE001
            slug = os.path.basename(_SCRIPT_DIR)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"host": _endpoint_host_key(), "checkout": _SCRIPT_DIR,
                       "site": slug, "pid": os.getpid(), "at": time.time(),
                       "queue_dir": ENDPOINT_LOCK_DIR or os.path.join(_SCRIPT_DIR, ".locks")},
                      fh, ensure_ascii=False)
    except OSError as exc:
        print(f"  ⚠ could not leave the endpoint breadcrumb ({exc}) — another checkout on this "
              "machine will not be able to see this one", file=sys.stderr)


def _endpoint_hint_clear():
    path = _endpoint_hint_path()
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


def _endpoint_other_checkouts():
    """Fresh breadcrumbs for the same endpoint left by other checkouts, and stale ones removed. A hint
    whose process is gone is not a neighbour, it is litter."""
    path = _endpoint_hint_path()
    mine = os.path.abspath(_SCRIPT_DIR)
    if not path or not os.path.isdir(os.path.dirname(path)):
        return []
    here = os.path.dirname(path)
    host = _endpoint_host_key()
    prefix = os.path.basename(path).split("-")[0] + "-"
    found = []
    for name in sorted(os.listdir(here)):
        if not (name.startswith(prefix) and name.endswith(".json")):
            continue
        full = os.path.join(here, name)
        try:
            rec = json.load(open(full, encoding="utf-8"))
        except Exception:                                            # noqa: BLE001
            try:
                os.remove(full)
            except OSError:
                pass
            continue
        fresh = time.time() - float(rec.get("at", 0)) < ENDPOINT_STALE_SECONDS
        alive = _pid_alive(int(rec.get("pid", -1)))
        if not (fresh and alive):
            try:
                os.remove(full)
            except OSError:
                pass
            continue
        if os.path.abspath(str(rec.get("checkout", ""))) == mine:
            continue
        found.append(rec)
    return found


def _pid_alive(pid):
    """Is that process running? Not "does that pid name a process object": on Windows a process that has
    exited stays open \u2014 and openable \u2014 until every handle to it is closed, which is what a
    subprocess.Popen does. The exit code is the honest answer: STILL_ACTIVE means running."""
    if pid <= 0:
        return False
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            k32 = ctypes.windll.kernel32
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                return False
            try:
                code = wintypes.DWORD()
                if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return False
                return code.value == STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        os.kill(pid, 0)
        return True
    except Exception:                                                # noqa: BLE001
        return False


def _endpoint_read(path):
    """None when nobody holds it, {} when something holds it that we cannot read."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return None
    except (json.JSONDecodeError, OSError, ValueError):
        return {}


def _endpoint_write(path, payload):
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def _endpoint_claim(path, payload):
    """Take the file in one atomic step. Two processes that both saw it empty cannot both win."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except (FileExistsError, OSError):
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    return True


def _endpoint_held_by_us(data):
    return bool(data) and data.get("pid") == os.getpid()


def endpoint_heartbeat(stage):
    """Pulse the endpoint claim this process holds: its stage, its age, its heartbeat.

    A run's progress pulse keeps both of its claims honest — the site lock and the endpoint queue — but
    those are two different claims about two different resources, and only one of them belongs to every
    process. A process that holds the endpoint without being a site run (a check, a tool that asks the
    model once) has no site lock to update, and writing one is not harmless: measured on two deployments,
    an endpoint-queue check pulsed `_write_heartbeat` and left a live site's `.locks/ai-update.lock`
    pointing at a pid that had already exited, and that site's next update waited on it.
    """
    if not _ENDPOINT_LOCK_PATH:
        return False
    try:
        ours = _endpoint_read(_ENDPOINT_LOCK_PATH)
        if not _endpoint_held_by_us(ours):
            return False
        ours["stage"] = stage or ours.get("stage", "")
        ours["heartbeat_at"] = time.time()
        ours["heldForSeconds"] = int(time.time() - float(ours.get("started_at") or time.time()))
        return _endpoint_write(_ENDPOINT_LOCK_PATH, ours)
    except Exception:
        return False


def acquire_endpoint_lock(mode):
    """Wait for the model, then hold the queue while this run asks it questions.

    True means we may make model calls. False means the endpoint stayed busy past this site's wait
    budget, and the caller must stop rather than crowd in — the run has already fetched, and stopping
    loses nothing that a later run cannot ask for again.
    """
    global _ENDPOINT_LOCK_PATH
    path = endpoint_lock_path()
    _ENDPOINT_STATS["url"] = _endpoint_url()
    _ENDPOINT_STATS["queued"] = bool(path)
    _ENDPOINT_STATS["disabled"] = not path
    if not path:
        reason = "switched off (PT_ENDPOINT_LOCK=off)" if ENDPOINT_LOCK_OFF else "no AI endpoint configured"
        print(f"  \u2139 the endpoint queue is {reason} \u2014 this run will not wait for a neighbour")
        return True
    try:
        site = _site_meta().get("slug") or "site"
    except Exception:
        site = "site"
    mine = {"url": _ENDPOINT_STATS["url"], "site": site, "mode": mode, "pid": os.getpid(),
            "stage": "starting", "started_at": time.time(), "heartbeat_at": time.time()}
    budget = max(0, int(ENDPOINT_WAIT_MINUTES)) * 60
    waited = 0
    while True:
        holder = _endpoint_read(path)
        if holder is None:
            if _endpoint_claim(path, mine):
                _ENDPOINT_LOCK_PATH = path
                held = _ENDPOINT_STATS["waitedSeconds"]
                if held:
                    who = (_ENDPOINT_STATS.get("blockedBy") or {}).get("site") or "a neighbour"
                    print(f"  \U0001f512 AI endpoint ours after waiting {_fmt_secs(held)} "
                          f"(last held by {who})")
                else:
                    print(f"  \U0001f512 AI endpoint queued: {site} holds the queue for "
                          f"{_ENDPOINT_STATS['url']} (pid {os.getpid()})")
                _endpoint_hint_write()
                _endpoint_warn_other_checkouts()
                return True
        elif holder != {}:
            quiet = time.time() - float(holder.get("heartbeat_at") or 0)
            # A heartbeat that is fresh proves the *code* is alive only if the *process* is. A run killed
            # mid-classification — a service timeout, a laptop lid, an operator's Ctrl-C — leaves a claim
            # whose heartbeat is minutes old, and the stale window is 15 minutes: every other site on the
            # machine waits that long for a model that is standing idle. Measured: a holder whose process
            # had been terminated left a claimant politely waiting, saying "busy".
            gone = holder.get("pid") and not _pid_alive(int(holder.get("pid")))
            if gone or quiet > ENDPOINT_STALE_SECONDS:
                took = {"pid": holder.get("pid"), "site": holder.get("site"),
                        "stage": holder.get("stage"), "quietForSeconds": int(quiet)}
                mine["tookOverFrom"] = took
                if _endpoint_write(path, mine):
                    _ENDPOINT_LOCK_PATH = path
                    _ENDPOINT_STATS["tookOverFrom"] = took
                    if gone:
                        print(f"  \U0001f513 the holder's process is gone (pid {took['pid'] or '?'}, "
                              f"{took['site'] or '?'} was at stage {took['stage'] or '?'}, last heartbeat "
                              f"{int(quiet)}s ago) \u2014 the model is idle, so the queue is taken over "
                              "without waiting for the stale window")
                    else:
                        print(f"  \U0001f513 the endpoint queue has been quiet for {int(quiet / 60)} min "
                              f"(holder {took['site'] or '?'} pid {took['pid'] or '?'}, stage "
                              f"{took['stage'] or '?'}) \u2014 taking it over")
                    _endpoint_hint_write()
                    _endpoint_warn_other_checkouts()
                    return True
            else:
                _ENDPOINT_STATS["blockedBy"] = {
                    "site": holder.get("site"), "pid": holder.get("pid"),
                    "mode": holder.get("mode"), "stage": holder.get("stage"),
                    "holdingForSeconds": int(time.time() - float(holder.get("started_at") or time.time()))}
                if not _ENDPOINT_STATS["contended"]:
                    _ENDPOINT_STATS["contended"] = True
                    b = _ENDPOINT_STATS["blockedBy"]
                    print(f"  \u23f3 the AI endpoint is busy \u2014 held by {b['site'] or 'a neighbour'} "
                          f"(pid {b['pid']}, {b['mode'] or '?'}, stage {b['stage'] or '?'}, "
                          f"{_fmt_secs(b['holdingForSeconds'])} in). Waiting up to "
                          f"{ENDPOINT_WAIT_MINUTES} min rather than crowding in.")
                    # A run waiting at the model is the one moment its own lock looks most like a stuck
                    # fetch, because the stage in the file is still "fetching_rss". Name the real state,
                    # and say who else is at this endpoint while the operator is reading this.
                    _write_heartbeat(os.getpid(), mode, "queued_for_endpoint")
                    _endpoint_warn_other_checkouts()
        if waited >= budget:
            _ENDPOINT_STATS["timedOut"] = True
            _ENDPOINT_STATS["waitedSeconds"] = waited
            return False
        time.sleep(ENDPOINT_POLL_SECONDS)
        waited += ENDPOINT_POLL_SECONDS
        _ENDPOINT_STATS["waitedSeconds"] = waited
        # keep this run's own lock alive: the fetch stage it last recorded is minutes old by now, and a
        # waiting run must not look like a dead one to --status, to the next run, or to a stale-lock check
        try:
            _write_heartbeat(os.getpid(), mode, "queued_for_endpoint")
        except Exception:                                       # noqa: BLE001
            pass


def release_endpoint_lock():
    """Give the queue back, and only if it is still ours."""
    global _ENDPOINT_LOCK_PATH
    path, _ENDPOINT_LOCK_PATH = _ENDPOINT_LOCK_PATH, ""
    if not path:
        return
    holder = _endpoint_read(path)
    if holder is None or _endpoint_held_by_us(holder):
        started = float((holder or {}).get("started_at") or time.time())
        _ENDPOINT_STATS["heldForSeconds"] = int(time.time() - started)
        _endpoint_hint_clear()
        try:
            os.remove(path)
            print(f"  \U0001f513 AI endpoint released after {_fmt_secs(_ENDPOINT_STATS['heldForSeconds'])}")
        except OSError as e:
            print(f"  \u26a0 could not release the endpoint queue: {e}")


atexit.register(release_endpoint_lock)


def endpoint_status_lines():
    """Who is at the model right now, in this checkout. `--status` and `pt doctor` read this."""
    out = []
    folder = ENDPOINT_LOCK_DIR or os.path.join(_SCRIPT_DIR, ".locks")
    if ENDPOINT_LOCK_DIR:
        out.append(f"  queue directory: {folder} (shared by every checkout set to the same value)")
    else:
        out.append(f"  queue directory: {folder} (this checkout only \u2014 another checkout of the "
                   "engine on this machine keeps its own queue for the same model)")
    for rec in _endpoint_other_checkouts():
        out.append(f"  neighbour checkout {rec.get('checkout') or '?'} (site {rec.get('site') or '?'}, "
                   f"pid {rec.get('pid')}) is asking the same endpoint with its own queue")
    try:
        names = sorted(n for n in os.listdir(folder)
                       if n.startswith("ai-endpoint-") and n.endswith(".lock"))
    except OSError:
        return out
    for name in names:
        holder = _endpoint_read(os.path.join(folder, name))
        if holder is None:
            continue
        if holder == {}:
            out.append(f"  {name}: unreadable \u2014 a site is waiting rather than assuming it is free")
            continue
        quiet = int(time.time() - float(holder.get("heartbeat_at") or 0))
        # "active" is a claim about a process, so it is answered by the process, not only by the age of
        # its last heartbeat: a killed run looks active for the whole stale window otherwise, and an
        # operator reading --status is told the model is busy when it is idle.
        state = "process gone"
        try:
            if holder.get("pid") and _pid_alive(int(holder.get("pid"))):
                state = "STALE" if quiet > ENDPOINT_STALE_SECONDS else "active"
        except (TypeError, ValueError):
            state = "STALE" if quiet > ENDPOINT_STALE_SECONDS else "active"
        out.append(f"  {holder.get('site') or '?'} holds the queue for {holder.get('url') or '?'} "
                   f"(pid {holder.get('pid')}, {holder.get('mode') or '?'}, "
                   f"stage {holder.get('stage') or '?'}, {_fmt_secs(time.time() - float(holder.get('started_at') or time.time()))} in, "
                   f"heartbeat {quiet}s ago, {state})")
    return out


def _endpoint_health_block():
    block = {k: v for k, v in _ENDPOINT_STATS.items()}
    block["queueDir"] = ENDPOINT_LOCK_DIR or os.path.join(_SCRIPT_DIR, ".locks")
    block["queueShared"] = bool(ENDPOINT_LOCK_DIR)
    return block


def _stopped_run_health(mode, start, articles, skip_upload):
    """What health.json says when a run stopped before publishing, and why.

    health.json describes the last run, not the last publish; `published: false` and
    `stillPublishedAt` are what make that readable. A reader's page keeps the previous payload, and
    an operator reading /health.json sees both facts side by side instead of inferring one from the
    absence of the other.
    """
    live = None
    try:
        with open(DATA_JSON_FILE, "r", encoding="utf-8") as f:
            live = (json.load(f) or {}).get("lastUpdated")
    except Exception:
        live = None
    blocked = _ENDPOINT_STATS.get("blockedBy") or {}
    reason = (f"the AI endpoint stayed busy for {_fmt_secs(_ENDPOINT_STATS['waitedSeconds'])} "
              f"(held by {blocked.get('site') or 'another site'}, stage {blocked.get('stage') or '?'})")
    health = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "scriptVersion": SCRIPT_VERSION,
        "durationSec": round(time.time() - start, 1),
        "stopped": reason,
        "published": False,
        "stillPublishedAt": live,
        "classificationMethod": "not-run",
        "counts": {"articles": len(articles), "relevant": 0, "dropped": 0, "refusals": 0,
                   "keywordFallback": 0, "prefiltered": 0, "llmJudged": 0, "keywordHints": 0,
                   "solutions": 0, "events": 0},
        "feeds": {"total": _FETCH_STATS.get("feeds", 0), "failing": _FEED_ERRORS[:20]},
        "corpus": _corpus_health(),
        "endpoint": _endpoint_health_block(),
        "environment": {"unread": list(_UNREAD_ENV)},
        "staleAfterHours": STALE_AFTER_HOURS,
        "warnings": [reason, f"{len(articles)} fetched item(s) were left unjudged on purpose"],
    }
    if _UNREAD_ENV:
        health["warnings"].append(
            f"{len(_UNREAD_ENV)} environment variable(s) this engine does not read: "
            + ", ".join(_UNREAD_ENV)
            + " \u2014 this checkout's engine is older than whatever set them")
    if _FEED_ERRORS:
        health["warnings"].append(f"{len(_FEED_ERRORS)} feeds failed to fetch")
    if _CORPUS_STATS["error"]:
        health["warnings"].append(f"the corpus is unusable: {_CORPUS_STATS['error']}")
    print(f"\n\u26d4 stopped: {reason}")
    print("  nothing was published, and the page keeps the payload from the last run that did.")
    print("  the fetched items are in the corpus and none of them was marked seen, so the next run")
    print("  asks for them again and is answered from the corpus.")
    if not skip_upload:
        _kv_put("health.json", json.dumps(health, ensure_ascii=False,
                                          separators=(",", ":")).encode("utf-8"), max_retries=2)
    else:
        print("  (upload skipped, so health.json was not written to KV either)")
    _write_local_health(health)          # the run is worth reporting with nowhere to publish it
    return health


def _empty_fetch_health(mode, start, skip_upload, fetch_only=False):
    """What health.json says when the fetch answered nothing at all.

    This is the run most easily mistaken for a quiet news day. Until now `main()` returned before any
    report was written, so a run whose feeds all failed left the previous run's report standing — and
    /health.json, the one file whose job is to separate "nothing happened" from "nothing could be
    read", said nothing happened. So the emptiness is reported as itself: nothing fetched, nothing
    judged, nothing published, the previous payload still serving, and the failing feeds listed.
    """
    live = None
    try:
        with open(DATA_JSON_FILE, "r", encoding="utf-8") as f:
            live = (json.load(f) or {}).get("lastUpdated")
    except Exception:
        live = None
    reason = ("the fetch answered nothing at all: no article was judged and nothing was published")
    health = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "scriptVersion": SCRIPT_VERSION,
        "durationSec": round(time.time() - start, 1),
        "foundNothing": True,
        "published": False,
        "stillPublishedAt": live,
        "classificationMethod": "not-run",
        "counts": {"articles": 0, "relevant": 0, "dropped": 0, "refusals": 0, "keywordFallback": 0,
                   "prefiltered": 0, "llmJudged": 0, "keywordHints": 0, "solutions": 0, "events": 0},
        "feeds": {"total": _FETCH_STATS.get("feeds", 0), "failing": _FEED_ERRORS[:20]},
        "corpus": _corpus_health(),
        "endpoint": _endpoint_health_block(),
        "environment": {"unread": list(_UNREAD_ENV)},
        "staleAfterHours": STALE_AFTER_HOURS,
        "warnings": [reason],
    }
    if _UNREAD_ENV:
        health["warnings"].append(
            f"{len(_UNREAD_ENV)} environment variable(s) this engine does not read: "
            + ", ".join(_UNREAD_ENV)
            + " \u2014 this checkout's engine is older than whatever set them")
    if fetch_only:
        health["fetchOnly"] = True
        health["warnings"].append("this run was told to fetch only, so it never asked the model")
    if _FEED_ERRORS:
        health["warnings"].append(f"{len(_FEED_ERRORS)} feeds failed to fetch")
    if _CORPUS_STATS.get("error"):
        health["warnings"].append(f"the corpus is unusable: {_CORPUS_STATS['error']}")
    print("\n\u26a0 the fetch answered nothing at all.")
    print(f"  {len(_FEED_ERRORS)} feed(s) failed"
          + (f" of {health['feeds']['total']} tried" if health["feeds"]["total"] else "")
          + "; nothing was published, and the page keeps the payload from the last run that did.")
    if not skip_upload:
        _kv_put("health.json", json.dumps(health, ensure_ascii=False,
                                          separators=(",", ":")).encode("utf-8"), max_retries=2)
    _write_local_health(health)
    return health


def _write_local_health(health):
    """The run report, written beside the payload as well as to KV.

    In production /health.json is a Pages Function reading KV. Locally there is no KV, and a preview
    that cannot answer that route cannot show its own age or say whether the last run published — the
    two facts an operator needs on a first run, before anything has been published anywhere. So the
    same document goes to <site>/app/health.json on every run: a run that stopped at the endpoint queue
    gets one, and so does a run told to skip the upload, because it is a record of the run rather than
    a publish.

    It is gitignored, and `pt build` refuses to copy it into a deploy tree: in production the route
    belongs to the Function, and a static copy there would be a second, quieter source of truth.
    """
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(os.path.join(DATA_DIR, "health.json"), "w", encoding="utf-8") as f:
            json.dump(health, f, ensure_ascii=False, separators=(",", ":"))
    except OSError as e:
        print(f"  \u26a0 could not write the local run report: {e}")


SEEN_MAX_AGE_DAYS = 30          # an article key is forgotten after a month
STALE_AFTER_HOURS = 26          # a daily runs every 24 h; past this something is broken
_seen = {}                      # article key -> {"ts": iso, "outcome": ...}


def _article_key(a):
    """Stable identity for an article across runs: link (query/fragment stripped,
    feeds add tracking params) plus title."""
    from urllib.parse import urlsplit, urlunsplit
    link = (a.get("link") or "").strip().lower()
    if link:
        parts = urlsplit(link)
        link = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    title = (a.get("title") or "").strip().lower()
    src = (a.get("source") or "").strip().lower()
    return hashlib.sha1(f"{link}|{title}|{src}".encode("utf-8")).hexdigest()[:16]


def _load_seen_store():
    global _seen
    try:
        with open(SEEN_STORE_FILE, encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            cutoff = datetime.now(timezone.utc).timestamp() - SEEN_MAX_AGE_DAYS * 86400
            fresh = {}
            for k, v in loaded.items():
                if not isinstance(v, dict) or not isinstance(k, str):
                    continue
                try:
                    ts = datetime.fromisoformat(v.get("ts", "")).timestamp()
                except Exception:
                    continue
                if ts >= cutoff and v.get("outcome"):
                    fresh[k] = v
            _seen = fresh
            print(f"\u267b\ufe0f Seen store: {len(_seen)} articles from the last {SEEN_MAX_AGE_DAYS} days loaded")
    except FileNotFoundError:
        pass
    except Exception as e:
        print(f"  ⚠ Seen store unreadable ({e}) — starting empty")
        _seen = {}


def _save_seen_store():
    try:
        os.makedirs(_STATE_DIR, exist_ok=True)
        tmp = SEEN_STORE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_seen, f, ensure_ascii=False)
        os.replace(tmp, SEEN_STORE_FILE)
    except Exception as e:
        print(f"  ⚠ Could not save seen store: {e}")


def _mark_seen(articles):
    """Record only articles that reached a definitive outcome. Refusals and
    keyword fallbacks are deliberately left unmarked so a later run retries them."""
    marked = 0
    now_iso = datetime.now(timezone.utc).isoformat()
    for a in articles:
        outcome = a.get("_outcome")
        if not outcome:
            continue
        _seen[_article_key(a)] = {"ts": now_iso, "outcome": outcome}
        marked += 1
    return marked


# What the last run actually did, for health.json. A quiet page can mean a quiet
# world or a dead pipeline, and the only honest source for that is the run that last
# published.
_FETCH_STATS = {}     # feeds, feedErrors, items, kept, tooOld, noDate, junkTitles, dupes, alreadySeen
_CLASSIFY_STATS = {}  # prefiltered, forLlm, hints
_FEED_ERRORS = []     # feeds that did not answer at all


LOCK_HEARTBEAT_INTERVAL = 60   # seconds between heartbeat writes

# A run's heartbeat used to be written only at stage boundaries, and there was a `_heartbeat_thread`
# defined further down that nothing ever started. Measured on the update server during a normal fast run:
# the classifying stage ran nine minutes while `--status` printed "heartbeat 505s ago, active" — older than
# the five-minute stale window, for a run that was alive and working. What protects a live run is asking
# whether its process exists (3.14.5), and that works; but a heartbeat that stops beating is still a worse
# instrument, and on a machine carrying several sites it is the number another checkout reads. So a long
# stage now pulses itself, rate-limited, from inside the loops that take the time.
_RUN_LOCK_HELD = False     # this process owns a site lock — only a run does
_RUN_MODE = ""
_RUN_STAGE = ""
_LAST_PULSE = 0.0


def _pulse_if_due(stage=""):
    """Pulse this process's claims from inside a long stage, at most once per interval.

    Each claim is pulsed only if this process actually holds it: a site lock for a run, an endpoint claim
    for anything waiting on the model. That distinction is the one 3.14.6 learned the hard way — a process
    that merely holds the model must not write a site lock it does not own, because the next update then
    waits behind a lock nobody holds.
    """
    global _LAST_PULSE
    now = time.time()
    if now - _LAST_PULSE < LOCK_HEARTBEAT_INTERVAL:
        return False
    _LAST_PULSE = now
    did = False
    if _RUN_LOCK_HELD:
        try:
            _write_heartbeat(os.getpid(), _RUN_MODE or "?", stage or _RUN_STAGE)
            did = True
        except Exception:
            pass
    if endpoint_heartbeat(stage or _RUN_STAGE):
        did = True
    return did
LOCK_STALE_THRESHOLD = 600     # seconds before a lock is considered stale (10 min — LLM calls can be slow)
LOCK_FAST_MAX_WAIT = 14400     # max seconds fast will wait for daily (4 hours)
LOCK_FAST_POLL_INTERVAL = 30   # seconds between lock checks in fast mode

# ─── RSS Feeds ───────────────────────────────────────────────────────

RSS_FEEDS_FILE = os.path.join(_PROJECT_ROOT, "rss-feeds.json")

def load_rss_feeds():
    if not os.path.exists(RSS_FEEDS_FILE):
        print(f"❌ {RSS_FEEDS_FILE} not found — which sources to read is local config. "
              "Copy rss-feeds.example.json to rss-feeds.json and edit it.", file=sys.stderr)
        sys.exit(1)
    with open(RSS_FEEDS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)

# ─── Site identity ───────────────────────────────────────────────────

SITE_FILE = os.path.join(_PROJECT_ROOT, "site.json")

# What the site is called in front of readers, what it promises under that name, where it is served
# from, and which languages it publishes in. All of it used to be written into the engine's source:
# the per-tracker page carried this site's name in fifteen places and the sitemap carried its domain,
# which is exactly how a second site became impossible. These are one deployment's answers, so they
# live in site.json and travel in the payload, where the pages read them at request time.
SITE_DEFAULT = {"slug": "", "name": {}, "tagline": {}, "base_url": "",
                "languages": [], "default_language": ""}
_SITE = None


# ─── Knobs a site may turn ──────────────────────────────────────────────────────────
# Each of these numbers decides something a reader sees: how far back a run looks, when two
# reports count as one development, when a re-proposed turning point is the same turning point,
# how many rows travel inline, when the site admits it is out of date. They were constants in the
# source, which made them invisible to whoever operates a site and impossible to fit to a
# different subject — a subject with 300 reports a week and one with 20 are not served by the same
# similarity cut. Choosing them from data is `pt calibrate` (deferred); until then they are at
# least configuration, and the defaults are the values measured on this deployment.
#
# site.json "tuning" key -> the constant it sets, the default, the range that means anything,
# and what turning it up does. `tools/check-tuning.py` fails if this table and the constants
# disagree, and proves that at least two of the knobs change behaviour rather than just being read.
TUNABLES = {
    "fast_window_hours":         {"const": "FAST_AGE_HOURS", "default": 6, "range": (1, 72), "kind": int,
                                  "up": "a fast run reads further back"},
    "daily_window_days":         {"const": "MAX_AGE_DAYS", "default": 7, "range": (1, 30), "kind": int,
                                  "up": "a daily run reads further back"},
    "articles_per_feed":         {"const": "MAX_ARTICLES_PER_FEED", "default": 8, "range": (1, 50), "kind": int,
                                  "up": "more rows arrive from each feed"},
    "seen_days":                 {"const": "SEEN_MAX_AGE_DAYS", "default": 30, "range": (1, 180), "kind": int,
                                  "up": "an article key is remembered longer before it may be fetched again"},
    "archive_sim_threshold":     {"const": "ARCHIVE_SIM_THRESHOLD", "default": 0.55, "range": (0.05, 1.0),
                                  "kind": float, "up": "rows merge into one development more easily — and a false merge deletes an event"},
    "paraphrase_sim":            {"const": "PARAPHRASE_SIM", "default": 0.45, "range": (0.3, 0.9),
                                  "kind": float, "up": "how alike two headlines' character sequences must be for a retelling of one development to fold when the token rule says no — lower merges more easily, and a false merge deletes an event"},
    "llm_paraphrase_fold":       {"const": "LLM_PARAPHRASE_FOLD", "default": 0, "range": (0, 1),
                                  "kind": int, "up": "W7: 1 turns on the LLM-confirmed pass that folds word-divergent retellings the token rule misses (one G20 speech carried as 18 rows). Off by default — the fold deletes rows, so it wakes up only after tools/measure-paraphrase-fold.py measures the false-merge rate against the live archive and it comes back clean"},
    "archive_window_hours":      {"const": "ARCHIVE_DEDUP_WINDOW_HOURS", "default": 24 * 8, "range": (1, 24 * 60),
                                  "kind": int, "up": "rows further apart in time can still be recognised as one development"},
    "archive_max_passes":        {"const": "ARCHIVE_DEDUP_MAX_PASSES", "default": 4, "range": (1, 10), "kind": int,
                                  "up": "the merge keeps looking for pairs, one pass at a time"},
    "corpus_retention_days":        {"const": "CORPUS_RETENTION_DAYS", "default": 30, "range": (7, 365),
                                  "kind": int,
                                  "up": "how long a fetched item stays in the shared corpus, which is how far back a feed that stops answering can still be recovered from"},
    "feed_body_stale_days":         {"const": "FEED_BODY_STALE_DAYS", "default": 14, "range": (1, 365),
                                  "kind": int,
                                  "up": "a feed is named as overdue for a body sooner; a `304` keeps the exchange green without proving content arrived"},
    "endpoint_wait_minutes":        {"const": "ENDPOINT_WAIT_MINUTES", "default": 8, "range": (0, 180),
                                  "kind": int,
                                  "up": "how long a site waits its turn at the AI endpoint before it stops the run instead of crowding in beside another site. Keep it below the timeout of your shortest service unit, or the queue's patience is replaced by a kill"},
    "archive_retention_days":    {"const": "ARCHIVE_RETENTION_DAYS", "default": 45, "range": (7, 365), "kind": int,
                                  "up": "how long an event row stays in the pipeline's memory — this is the "
                                        "site's history, so a short value is a short memory, not a smaller page"},
    "archive_publish_rows":      {"const": "ARCHIVE_PUBLISH_ROWS", "default": 200, "range": (20, 2000), "kind": int,
                                  "up": "how many newest rows per tracker are published to events/<id>.json and "
                                        "rendered on /s/<id>; the local memory keeps whatever retention allows"},
    "archive_chain_floor":       {"const": "ARCHIVE_CHAIN_FLOOR", "default": 0.6, "range": (0.0, 1.0), "kind": float,
                                  "up": "a row must resemble every member of a group, not just its combined wording, "
                                        "before it joins — 0 allows folding through a bridging headline"},
    "archive_gate_sim":          {"const": "ARCHIVE_GATE_SIM", "default": 0.40, "range": (0.05, 1.0), "kind": float,
                                  "up": "how far below archive_sim_threshold a pair may go and still fold, once "
                                        "archive_gate_words is turned on"},
    "archive_gate_words":        {"const": "ARCHIVE_GATE_WORDS", "default": 0, "range": (0, 12), "kind": int,
                                  "up": "shared words that are not this tracker's own vocabulary needed for that "
                                        "lower tier; 0 (the default) keeps it off — see the measured tradeoff in "
                                        "_docs_alike before turning it up"},
    "milestone_window_hours":    {"const": "MILESTONE_WINDOW_HOURS", "default": 36, "range": (1, 24 * 14), "kind": int,
                                  "up": "a turning point re-proposed later is still recognised as the same one"},
    "milestone_sim_threshold":   {"const": "MILESTONE_SIM_THRESHOLD", "default": 0.20, "range": (0.01, 1.0),
                                  "kind": float, "up": "milestones merge on less shared wording"},
    "milestone_shared_entities": {"const": "MILESTONE_SHARED_ENTITIES", "default": 3, "range": (1, 12), "kind": int,
                                  "up": "fewer shared actors are needed to call two turning points the same event"},
    "cross_list_min_terms":      {"const": "CROSS_LIST_MIN_TERMS", "default": 2, "range": (1, 8), "kind": int,
                                  "up": "an event is read from another facet on fewer matching terms — measured, 1 would cross-list half a corpus"},
    "cross_list_phrase_words":   {"const": "CROSS_LIST_PHRASE_WORDS", "default": 3, "range": (2, 8), "kind": int,
                                  "up": "a shorter phrase from another facet is enough to cross-list"},
    "cross_list_max":            {"const": "CROSS_LIST_MAX", "default": 2, "range": (1, 6), "kind": int,
                                  "up": "one event may name more facets it can be read from"},
    "shared_facets_listed":      {"const": "CROSS_LIST_SHARE_TOP", "default": 3, "range": (1, 10), "kind": int,
                                  "up": "a tracker's page names more of the facets it shares rows with"},
    "recent_events_inline":      {"const": "RECENT_EVENTS_INLINE", "default": 40, "range": (1, 200), "kind": int,
                                  "up": "more of the activity feed travels inside data.json instead of being fetched per tracker"},
    "translation_cache_max":     {"const": "TRANSLATION_CACHE_MAX", "default": 8000, "range": (100, 100000), "kind": int,
                                  "up": "more past translation decisions are kept between runs"},
    "stale_after_hours":         {"const": "STALE_AFTER_HOURS", "default": 26, "range": (2, 24 * 7), "kind": int,
                                  "up": "the site waits longer before telling a reader it is out of date"},
}


def _apply_tuning(raw):
    """Move a site's numbers into the engine's constants, and say out loud which ones moved.

    A name that is not a knob, a value of the wrong kind, and a value outside the range where it
    means anything are each reported and left at the default: a typo in a config file must not
    silently change what counts as one development, and a knob nobody can see is how a number stops
    being a decision.
    """
    tuning = raw.get("tuning")
    if tuning is None:
        return {}
    if not isinstance(tuning, dict):
        print("  ⚠ site.json 'tuning' is not an object — every knob stays at its default")
        return {}
    moved = {}
    for key, value in tuning.items():
        knob = TUNABLES.get(str(key).strip().lower())
        if not knob:
            print(f"  ⚠ site.json tuning has no knob named {key!r} — ignored. "
                  f"Knobs: {', '.join(sorted(TUNABLES))}")
            continue
        const, default, kind = knob["const"], knob["default"], knob["kind"]
        if isinstance(value, bool) or not isinstance(value, kind):
            print(f"  ⚠ tuning {key} = {value!r} is not a {kind.__name__} — keeping {default}")
            continue
        lo, hi = knob["range"]
        if not lo <= value <= hi:
            print(f"  ⚠ tuning {key} = {value} is outside {lo}..{hi} — keeping {default}")
            continue
        if const not in globals():
            print(f"  ⚠ tuning knob {key} names {const}, which the engine does not define — ignored")
            continue
        old = globals()[const]
        globals()[const] = value
        moved[key] = (old, value)
        print(f"  ⚙ {key}: {old} → {value} ({knob['up']})")
    if moved:
        print(f"  ⚙ {len(moved)} knob(s) taken from site.json tuning; "
              f"{len(TUNABLES) - len(moved)} left at their defaults")
    return moved


def _slug_of(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")[:40]


# What a site may say about itself, in one table, because there are two readers of site.json and a
# settings page that guesses which key does what is a page that will be quietly wrong. `read_by` names
# the code that actually looks at the key: the pipeline publishes identity into the payload, `pt build`
# writes it into the static shell, and a key nobody reads is a key the operator will eventually stop
# believing. tools/check-admin.py derives the same list from the source and fails if the two disagree.
SITE_FIELDS = {
    "slug": {"kind": "text", "read_by": ["pipeline", "build"],
             "note": "one address-safe name for this site: lowercase letters, digits and hyphens. It is "
                     "the payload's identity, the reader's language-storage key, and the /s/<id> prefix "
                     "of every history page. Absent, it is derived from the English name."},
    "name": {"kind": "textmap", "read_by": ["pipeline", "build"],
             "note": "what the site calls itself, in every language it publishes. It goes into the "
                     "payload, the page title, the landmark's accessible name and the wordmark a crawler "
                     "reads before any script runs."},
    "tagline": {"kind": "textmap", "read_by": ["pipeline", "build"],
                "note": "one line under the name. The welcome voice on the page is this sentence, so it "
                        "must not state a number the site has not measured."},
    "description": {"kind": "textmap", "read_by": ["build"],
                    "note": "the longer description a link preview and the structured data carry. Falls "
                            "back to the tagline, then to the name."},
    "base_url": {"kind": "url", "read_by": ["pipeline", "build"],
                 "note": "the address this site is really served from. It wins over the request host in "
                         "canonicals, hreflang and the sitemap, so a custom domain and its mirror cannot "
                         "disagree \u2014 and a placeholder host is refused rather than published."},
    "languages": {"kind": "langlist", "read_by": ["pipeline", "build"],
                  "note": "the languages readers are shown. This list decides which text fields are "
                          "filled, what the translator is asked for, the shape of its answer, which "
                          "scripts count as contamination, and whether the translation stage runs at all."},
    "default_language": {"kind": "lang", "read_by": ["pipeline", "build"],
                         "note": "the language a first-time reader gets, and the one the sitemap lists at "
                                 "the bare address. It must be one of the languages above."},
    "language_names": {"kind": "map", "read_by": ["pipeline"],
                       "note": "what to call a language when asking a model to write in it. Optional: the "
                               "engine knows the names it grew up with and passes any other code through "
                               "as itself."},
    "logo": {"kind": "text", "read_by": ["build"],
             "note": "the mark in front of the wordmark in the static shell. A site with no logo of its "
                     "own gets the engine's."},
    "donate_url": {"kind": "url", "read_by": ["build"],
                   "note": "a site asking its own readers for money. Name nothing and the page asks for "
                           "nothing \u2014 a copied page's donation link is a stranger's ask, which is why a "
                           "build removes one it cannot account for."},
    "issues_url": {"kind": "url", "read_by": ["build"],
                   "note": "where a reader reports a mistake. It also tells a reader who maintains the "
                           "site, so a copied page's repository link is identity, not a footer."},
    "contact_email": {"kind": "email", "read_by": ["build"],
                      "note": "a mailbox for readers. Same reason: it names who the page belongs to."},
    "og_image": {"kind": "path", "read_by": ["build"],
                 "note": "the social card this site owns, relative to the site root, or absolute. A "
                         "social card is a picture: if the site has none, the page says nothing about "
                         "one rather than promising a file that 404s."},
    "dataset_name": {"kind": "textmap", "read_by": ["build"],
                     "note": "the name of the archive in the structured data crawlers read. Defaults to "
                             "'<name> \u2014 event archive'."},
    "dataset_description": {"kind": "textmap", "read_by": ["build"],
                            "note": "what the archive says it holds, in the structured data. Defaults to "
                                    "the engine's sentence about attribution and importance levels."},
    "footer_links": {"kind": "list", "read_by": ["build"],
                     "note": "advanced: replaces the whole footer link list instead of adding one link. "
                             "Rows are {label_key|label, url, id?, target?}. Edited as JSON, because "
                             "half a list means the site loses the links it did not repeat."},
    "legacy_data_header": {"kind": "bool", "read_by": ["pipeline", "functions"],
                           "note": "send the response header this engine's first deployments named "
                                   "(X-Peace-Paths-Data) beside the one CONTRACT.md declares "
                                   "(X-Papertrail-Data). Off unless a site asks: the old name is kept only "
                                   "while some reader of that site still acts on it, and a payload decides "
                                   "this per publish so an operator can turn it back on without a redeploy."},
    "fetch_user_agent": {"kind": "text", "read_by": ["pipeline"],
                         "note": "who a feed sees when this site asks for it. By default the site's own "
                                 "slug, the engine version and its address, so a publisher reading their "
                                 "log can find the site that knocked. Measured over 72 feeds: the name "
                                 "changes nothing about what answers (the five feeds that refuse this "
                                 "machine refuse every user-agent, including a browser's), so this is for "
                                 "identifiability, not for access. Set it only to name a contact of your "
                                 "own; a blank string means the default."},
    "tuning": {"kind": "tuning", "read_by": ["pipeline"],
               "note": "the engine's own numbers \u2014 how far a run reads back, how long the site "
                       "remembers, how patient it is at the AI endpoint. Every knob and its range is in "
                       "the table below it."},
    "schema_version": {"kind": "int", "read_by": ["pipeline", "build"],
                       "note": "which version of this file the site was written for. Optional, and read: "
                               f"a number this engine does not know ({SITE_SCHEMA_VERSION} is the one it "
                               "reads) is reported as a gap between the tool that wrote the file and the "
                               "engine reading it \u2014 which is what a pinned copy of the engine needs "
                               "to say out loud instead of silently ignoring fields it has never seen."},
}


def load_site():
    """Read site.json, or say out loud that this checkout has no identity configured."""
    global _SITE
    if _SITE is not None:
        return _SITE
    if not os.path.exists(SITE_FILE):
        print(f"  ⚠ {SITE_FILE} not found — the site publishes with no name of its own. "
              "Copy site.example.json to site.json and edit it.")
        _SITE = {"slug": "", "name": {}, "tagline": {}, "base_url": "",
                 "languages": [WORK_LANG], "default_language": "", "fetch_user_agent": "",
                 "legacy_data_header": False}
        return _SITE
    with open(SITE_FILE, "r", encoding="utf-8") as f:
        raw = json.load(f)

    # A version key nothing reads is decoration, and `pt new` has been writing one for releases. Read it
    # is the alternative: it is how a site.json written by a newer tool tells an older pinned copy of the
    # engine that the file may hold fields that copy cannot see \u2014 the difference between a silent
    # misread and a sentence naming the gap.
    global SITE_SCHEMA_SEEN
    SITE_SCHEMA_SEEN = None
    ver = raw.get("schema_version")
    if ver is not None:
        if isinstance(ver, bool) or not isinstance(ver, int):
            print(f"  \u26a0 site.json schema_version {ver!r} is not a number. This engine reads version "
                  f"{SITE_SCHEMA_VERSION}; it cannot tell what else the file was written for.")
        elif ver != SITE_SCHEMA_VERSION:
            print(f"  \u26a0 site.json declares schema_version {ver}; this engine reads version "
                  f"{SITE_SCHEMA_VERSION}. The file may carry keys this version does not read \u2014 if a "
                  "newer tool wrote it, move the engine forward rather than editing the number down.")
            SITE_SCHEMA_SEEN = ver
        else:
            SITE_SCHEMA_SEEN = ver

    site = {"slug": "", "name": {}, "tagline": {}, "base_url": "", "language_names": {},
            "languages": [], "default_language": "", "fetch_user_agent": "",
            "legacy_data_header": False}
    for key in ("slug", "base_url", "default_language"):
        if isinstance(raw.get(key), str):
            site[key] = raw[key].strip()
    # A wire-compat switch, so it is read as a decision rather than a string that happens to say "false".
    # `false` as a JSON string would otherwise turn the old header back on for a site that meant to drop it.
    if raw.get("legacy_data_header") is None:
        site["legacy_data_header"] = False
    elif isinstance(raw.get("legacy_data_header"), bool):
        site["legacy_data_header"] = raw["legacy_data_header"]
    else:
        print("  \u26a0 site.json legacy_data_header is not true or false \u2014 treated as false, so only "
              "the header CONTRACT.md declares is sent. Write true or false, not a string or a number.")
    # Who a feed sees. Empty means the default built from the slug, which is why it is not required.
    if isinstance(raw.get("fetch_user_agent"), str):
        site["fetch_user_agent"] = raw["fetch_user_agent"].strip()
    elif raw.get("fetch_user_agent") is not None:
        print("  ⚠ site.json fetch_user_agent is not a string — the default (the site's own slug and "
              "engine version) is used instead")
    # A name may be one string or one per language; both mean the same thing to a reader.
    for key in ("name", "tagline"):
        val = raw.get(key)
        if isinstance(val, str) and val.strip():
            site[key] = {WORK_LANG: val.strip()}
        elif isinstance(val, dict):
            site[key] = {str(k).strip().lower(): v.strip() for k, v in val.items()
                         if isinstance(v, str) and v.strip()}
    langs = raw.get("languages")
    if isinstance(langs, list) and langs:
        site["languages"] = [str(x).strip().lower() for x in langs if str(x).strip()]
    else:
        # Not naming a language is not the same as publishing one: the translator now asks the model
        # for nothing at all, rather than writing text no reader of this site was promised.
        print("  ⚠ site.json has no 'languages' — the site publishes one language and the "
              "translation stage will not run. List your readers' languages if the site speaks "
              "more than one.")
        site["languages"] = [WORK_LANG]
    # What to call a language when addressing the model. Optional: the engine knows the three it
    # grew up with, and passes any other code through as itself.
    names = raw.get("language_names")
    if isinstance(names, dict):
        site["language_names"] = {str(k).strip().lower(): v.strip() for k, v in names.items()
                                  if isinstance(v, str) and v.strip()}

    if site["default_language"] and site["default_language"] not in site["languages"]:
        print(f"  ⚠ site.json default_language {site['default_language']!r} is not in "
              f"languages {site['languages']} — using {site['languages'][0]!r}")
        site["default_language"] = ""
    if site["base_url"] and not site["base_url"].startswith(("http://", "https://")):
        print(f"  ⚠ site.json base_url {site['base_url']!r} is not an absolute URL — ignored. "
              "The pages will use the address they are served from.")
        site["base_url"] = ""
    if site["base_url"]:
        # Absolute is not the same as real. `base_url` wins over the request host in the pages, the
        # sitemap and every canonical — by design, so a custom domain and the mirror cannot disagree —
        # which makes a placeholder address a published lie about where the site lives.
        host = re.sub(r"^https?://", "", site["base_url"]).split("/")[0].split(":")[0].lower()
        if (host.endswith((".example", ".test", ".local", ".invalid"))
                or host in ("example.com", "localhost", "127.0.0.1")):
            print(f"  ⚠ site.json base_url names a placeholder host ({host}) — ignored. Set it to the "
                  "address this site is actually served from; until then the pages use their own "
                  "address, and no sitemap or canonical points at a domain that does not exist.")
            site["base_url"] = ""
    if site["slug"] and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", site["slug"]):
        print(f"  ⚠ site.json slug {site['slug']!r} must be lowercase letters, digits and "
              "hyphens — deriving one from the name instead")
        site["slug"] = ""
    if not site["slug"]:
        site["slug"] = _slug_of(site["name"].get(WORK_LANG, ""))
    if not site["slug"]:
        print("  ⚠ site.json gives no slug and no English name to derive one from — the frontend "
              "will use its own storage key")

    _apply_tuning(raw)

    _SITE = site
    into = [l for l in site["languages"] if l != WORK_LANG]
    line = (f"  🏷 Site: {site['slug'] or '(no slug)'} · "
            f"languages {', '.join(site['languages'])}")
    line += (f" · translates into {', '.join(into)}" if into
             else " · one language, nothing to translate")
    print(line + f" · {site['base_url'] or 'no base_url (pages use their own address)'}")
    return _SITE


def _site_meta():
    """The identity block a page reads instead of its own source.

    Published in the payload rather than imported, because the Pages Functions are separate
    deployments that cannot read site.json — and a sitemap that guesses its own domain is worse
    than one that asks the payload what domain the site answers on.
    """
    site = load_site()
    langs = list(_langs())
    name = site["name"] or {WORK_LANG: "Papertrail"}
    return {
        "slug": site["slug"],
        "name": name,
        "tagline": site["tagline"],
        "baseUrl": site["base_url"].rstrip("/"),
        "languages": langs,
        "defaultLanguage": site["default_language"] or langs[0],
        # Which response headers a reader of this site can rely on. The Functions are a separate
        # deployment that cannot read site.json, so the payload is the only way a site's choice about
        # the legacy header reaches them.
        "legacyDataHeader": bool(site.get("legacy_data_header")),
    }


def _fetch_identity_report(site=None):
    """Who a feed is answered as, and where that came from.

    Defensive on purpose: a settings report that dies because the identity could not be computed is a
    settings page that shows nothing at all, and the identity is one row among many.
    """
    cfg = str((site or {}).get("fetch_user_agent") or "")
    try:
        sent = _fetch_user_agent()
    except BaseException as exc:                      # SystemExit included: a broken config still answers
        sent = f"(cannot be computed: {type(exc).__name__}: {exc})"
    return {"configured": cfg, "sent": sent,
            "source": "site.json fetch_user_agent" if cfg else "the default built from the site's slug",
            "note": "the string every feed sees when this site asks for it"}

def _data_signal_report(site=None):
    """Which header names one answer is published under, and where that choice came from.

    A reader's frontend, an operator's monitor and a Function all act on this, and none of them can read
    site.json — which is why the choice is published in the payload. The settings report is where an operator
    finds out what readers are actually being given.
    """
    legacy = bool((site or {}).get("legacy_data_header"))
    return {"declared": "X-Papertrail-Data",
            "legacy": "X-Peace-Paths-Data" if legacy else None,
            "legacyRequested": legacy,
            "publishedAs": "meta.legacyDataHeader",
            "note": "the declared name is sent with every answer a payload makes; the older name only while "
                    "this site's payload asks for it. A payload predating the switch keeps both, and a 503 "
                    "with nothing published answers under both because there is no choice to read."}


def settings_report():
    """One answer for whoever edits this site: who it is, which knobs exist, which are set, what the
    engine made of the file, and which keys in it nothing reads.

    The numbers here are what this process would act on, not what the file says: `tunables[].current` is
    the engine's own constant after `load_site()` moved the site's values in, so "at its default" is a
    fact about a run rather than a guess from the text of site.json. And the verdict lines are the
    engine's own sentences about the config, which is the only way a settings page can report what the
    run will do without becoming a second implementation of the reading.
    """
    import contextlib
    import io
    raw, problem = {}, ""
    if os.path.exists(SITE_FILE):
        try:
            loaded = json.load(open(SITE_FILE, encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
            else:
                problem = (f"{SITE_FILE} holds a {type(loaded).__name__}, not an object — the engine "
                           "reads no identity from it")
        except ValueError as exc:
            problem = f"{SITE_FILE} is not readable JSON: {exc}"
    else:
        problem = f"{SITE_FILE} does not exist — the site publishes with no name of its own"

    said, moved = [], {}
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            site = load_site()
        lines = [l.rstrip() for l in buf.getvalue().splitlines() if l.strip()]
        said += [l for l in lines if l.lstrip().startswith("\u26a0") or l.lstrip().startswith("\u2699")]
    except SystemExit as exc:          # a config that fatal must still answer in JSON, not vanish
        site = dict(_SITE or {})
        said.append(f"the engine stopped while reading the config: {exc}")
    unknown = sorted(str(k) for k in raw if str(k) not in SITE_FIELDS)

    knobs = []
    tuned = raw.get("tuning") if isinstance(raw.get("tuning"), dict) else {}
    for name, spec in TUNABLES.items():
        cur = globals().get(spec["const"], spec["default"])
        knobs.append({"name": name, "const": spec["const"], "kind": spec["kind"].__name__,
                      "default": spec["default"], "range": [spec["range"][0], spec["range"][1]],
                      "up": spec["up"], "current": cur, "atDefault": cur == spec["default"],
                      "inFile": name in tuned})

    report_file = os.path.join(DATA_DIR, "health.json")
    run_report = None
    if os.path.exists(report_file):
        try:
            hr = json.load(open(report_file, encoding="utf-8"))
            run_report = {"file": report_file, "mode": hr.get("mode"), "generatedAt": hr.get("generatedAt"),
                          "published": hr.get("published"), "uploadSkipped": hr.get("uploadSkipped"),
                          "events": (hr.get("counts") or {}).get("events"),
                          "feeds": hr.get("feeds"), "warnings": hr.get("warnings") or [],
                          "endpoint": hr.get("endpoint"), "staleAfterHours": hr.get("staleAfterHours")}
        except (OSError, ValueError):
            run_report = {"file": report_file, "unreadable": True}
    return {
        "engineVersion": SCRIPT_VERSION,
        "schemaVersion": SITE_SCHEMA_VERSION,
        "schemaVersionSeen": SITE_SCHEMA_SEEN,
        "siteFile": SITE_FILE,
        "siteFileExists": os.path.exists(SITE_FILE),
        "problem": problem,
        "fields": SITE_FIELDS,
        "raw": raw,
        "site": site,
        "unknownKeys": unknown,
        # who a feed is answered as, and whether that came from the site or from the default. Showing only
        # the configured value would print "" for nearly every site and teach the operator to distrust it.
        "fetchIdentity": _fetch_identity_report(site),
        "dataSignal": _data_signal_report(site),
        "tunables": knobs,
        "verdicts": said,
        "unreadEnv": list(_UNREAD_ENV),
        "runReport": run_report,
        "paths": {"siteDir": SITE_ROOT, "payload": DATA_JSON_FILE, "runReport": report_file,
                  "state": _STATE_DIR, "locks": _LOCK_DIR, "corpus": CORPUS_FILE or "(switched off)"},
    }


def cmd_settings(out_path=None):
    """`--settings`: what this site is and which numbers it has moved.

    With `--settings-out FILE` the whole report goes to that file as JSON, and stdout keeps the human
    sentences. The file is not a courtesy: the pipeline prints which `.env` it read before any mode can
    silence it \u2014 that line is the answer to "which config did this run see?" \u2014 so a mode that wants
    machine-readable output asks for a file, which is the same shape `--probe-json` and `--find-feeds-out`
    already have. Nothing here is locked, asked or written.
    """
    rep = settings_report()
    if out_path:
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(rep, ensure_ascii=False, indent=1, default=str, fp=fh)
        print(f"  \U0001f4d0 settings report written: {out_path}")
    for line in rep["verdicts"]:
        print(line)
    knobs = rep["tunables"]
    moved = [k for k in knobs if not k["atDefault"]]
    print(f"  \U0001f3f7 {rep['site'].get('slug') or '(no slug)'} \u00b7 "
          f"{len(knobs)} knobs, {len(moved)} moved from their defaults")
    ident = rep.get("fetchIdentity") or {}
    print(f"     \U0001f4e1 a feed sees this site as: {ident.get('sent', '?')} "
          f"\u2014 from {ident.get('source', '?')}")
    sig = rep.get("dataSignal") or {}
    print(f"     \U0001f6c2 a reader is told where the data came from by: {sig.get('declared', '?')}"
          + (f" and {sig.get('legacy')}" if sig.get("legacyRequested")
             else " \u2014 the older name is off, so nothing answers under it"))
    for k in moved:
        print(f"     \u2699 {k['name']} = {k['current']} (default {k['default']}, "
              f"range {k['range'][0]}..{k['range'][1]})")
    if rep["unknownKeys"]:
        print(f"  \u26a0 site.json sets {len(rep['unknownKeys'])} key(s) nothing reads: "
              + ", ".join(rep["unknownKeys"]) + " \u2014 they change nothing, which is different from "
              "being wrong: a key the engine has never heard of is reported, a key the engine stopped "
              "reading is not.")
    if rep["unreadEnv"]:
        print(f"  \u26a0 {len(rep['unreadEnv'])} environment variable(s) this engine does not read: "
              + ", ".join(rep["unreadEnv"]))
    if rep["runReport"]:
        rr = rep["runReport"]
        print(f"  \u23f1 last run here: {rr.get('mode') or '?'} at {rr.get('generatedAt') or '?'} \u2192 "
              f"published={rr.get('published')}, events={(rr.get('events'))}")
    else:
        print(f"  \u23f1 no run report here: nothing has run this site on this machine, or it ran before "
              f"a run wrote its own report. The report belongs to the run, not to the publish, and it "
              f"would be written to {rep['paths']['runReport']}")
    return 0


# ──── The site's languages ─────────────────────────────────
# The engine writes in one working language and asks a model to render each reader-facing text in
# whatever other languages the site declares in site.json. Nothing outside this block may name a
# language — that is PLAN.md M0 0-4's criterion, and tools/check-vocabulary.py fails the build on a
# "he"/"ar" literal anywhere else in the file. The two tables below are its only named exemptions,
# and both are mechanism rather than identity: one tells the model what to call a language, the
# other knows which characters prove a translation reached the script it claims to be in.
WORK_LANG = "en"

# A site can name its own languages (site.json -> language_names); these three are here so a clone
# does not have to. An unnamed code reaches the model as itself.
_LANG_NAMES = {"en": "English", "he": "Hebrew", "ar": "Arabic"}

# Proof that a translation is in the script it claims. A language not listed gets no script check
# rather than a wrong one; the "equals the English source" check still runs for it. This is a table
# of scripts, not of readers: a clone publishing Russian gets Cyrillic here, and a Hebrew site is
# still protected from a model that answers in some other alphabet.
_SCRIPT_RANGES = {"he": ("\u0590", "\u05FF"), "ar": ("\u0600", "\u06FF"),
                  "ru": ("\u0400", "\u04FF"), "el": ("\u0370", "\u03FF"),
                  "zh": ("\u4E00", "\u9FFF"), "ko": ("\uAC00", "\uD7AF")}

# Two ranges the batch validator has always treated as contamination outright, because the two
# languages it grew up with never contain them. They stand down for a site that publishes a language
# written in one of them — which is what a hardcoded rule could never do.
_ALWAYS_FOREIGN = (("\u4E00", "\u9FFF"), ("\u0400", "\u04FF"))


def _langs():
    """Every language this site publishes to readers, in the site's own order."""
    return tuple(load_site()["languages"] or [WORK_LANG])


def _target_langs():
    """The languages the translator has to produce. Empty for an English-only site, which is the
    whole of 0-4: with nothing to translate the translation stage asks the model nothing at all."""
    return tuple(l for l in _langs() if l != WORK_LANG)


def _text_fields():
    """The keys one reader-facing text carries: the working language plus each target language."""
    return (WORK_LANG,) + _target_langs()


def _lang_name(lang):
    names = load_site().get("language_names") or {}
    return names.get(lang) or _LANG_NAMES.get(lang, lang)


def _script_range(lang):
    """(first, last) code points of a language's script, or None when the engine cannot know."""
    return _SCRIPT_RANGES.get(lang)


def _foreign_ranges():
    """Ranges that are contamination in any translation this site asks for: the always-foreign ones,
    minus any a language this site publishes is written in."""
    declared = [r for r in map(_script_range, _langs()) if r]
    return [(lo, hi) for lo, hi in _ALWAYS_FOREIGN
            if not any(a <= lo and hi <= b for a, b in declared)]


def _text_map(text, others=None):
    """One reader-facing text, in the languages this site publishes. The working language holds
    what the engine wrote; the others start empty and are filled by the translator."""
    out = {WORK_LANG: text}
    for lang in _target_langs():
        out[lang] = (others or {}).get(lang, "")
    return out


def _fill_text(dst, src_map):
    """Copy this site's target languages out of one text map into another. Returns whether anything
    arrived, so a caller can count the texts it still has to translate."""
    got = False
    for lang in _target_langs():
        val = src_map.get(lang, "") if isinstance(src_map, dict) else ""
        if val:
            dst[lang] = val
            got = True
    return got


def _translated_into(obj):
    """True when a text map already carries every language this site publishes."""
    return all(str((obj or {}).get(lang) or "").strip() for lang in _target_langs())


def _text_needs_work(t):
    """A text that still lacks one of the site's languages, or repeats the English inside one.
    Untranslated English wearing a Hebrew field is the failure mode that hid for months, so the
    equality check is not optional."""
    if not isinstance(t, dict):
        return bool(str(t).strip())
    en = str(t.get(WORK_LANG) or "").strip()
    if not en:
        return False
    for lang in _target_langs():
        val = str(t.get(lang) or "").strip()
        if not val or val == en:
            return True
    return False


def _text_shape(what):
    """The answer shape for one reader-facing sentence, in the languages this site publishes. Used
    in the built-in narrative prompt, where hardcoding three languages would tell an English-only
    clone to answer in languages it does not publish."""
    parts = ['"%s": "<one short %s>"' % (WORK_LANG, what)]
    for lang in _target_langs():
        parts.append('"%s": "<the same %s in %s>"' % (lang, what, _lang_name(lang)))
    return "{" + ", ".join(parts) + "}"


# ─── Categories, Prompts, Source Profiles, Stakeholders ─────────────

CATEGORIES_FILE = os.path.join(SITE_ROOT, "categories.json")
PROMPTS_FILE = os.path.join(SITE_ROOT, "prompts.json")
SOURCE_PROFILES_FILE = os.path.join(SITE_ROOT, "source-profiles.json")
# Which words this site never wants, which words mean an otherwise-boring item is still ours,
# and which outlet names appear as headline suffixes. Site policy, so it is local config:
# see vocabulary.example.json and CONFIG.md.
VOCAB_FILE = os.path.join(SITE_ROOT, "vocabulary.json")
STAKEHOLDERS_FILE = os.path.join(_PROJECT_ROOT, "stakeholders.json")


def load_stakeholders():
    if not os.path.exists(STAKEHOLDERS_FILE):
        return {}
    with open(STAKEHOLDERS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def load_source_profiles():
    """Load source bias profiles from source-profiles.json."""
    if not os.path.exists(SOURCE_PROFILES_FILE):
        print(f"  ⚠ {SOURCE_PROFILES_FILE} not found. Using defaults.")
        return {}
    with open(SOURCE_PROFILES_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


_VOCAB = None


def load_vocabulary():
    """Load this site's vocabulary (exclude/subject terms, outlet aliases) from vocabulary.json.

    Missing file is not an error and not a secret: the engine simply has no opinion about what is
    boring, and says so, because silence here reads as "the site decided nothing is excluded".
    """
    global _VOCAB
    if _VOCAB is not None:
        return _VOCAB
    if not os.path.exists(VOCAB_FILE):
        print(f"  ⚠ {VOCAB_FILE} not found — no exclusion or outlet-alias policy. "
              "Copy vocabulary.example.json to vocabulary.json.")
        _VOCAB = {"exclude_terms": [], "subject_terms": [], "outlet_names": [],
                  "calque_repairs": {}, "ui": {}}
        return _VOCAB
    with open(VOCAB_FILE, "r", encoding="utf-8") as f:
        raw = json.load(f)
    raw_repairs = raw.get("calque_repairs") or {}
    repairs = {}
    for lang, pairs in raw_repairs.items():
        good = []
        for pair in (pairs or []):
            if (isinstance(pair, (list, tuple)) and len(pair) == 2
                    and all(isinstance(x, str) and x for x in pair)):
                good.append([pair[0], pair[1]])
            else:
                print(f"  ⚠ calque_repairs.{lang}: skipping {pair!r} — a repair is [word, replacement]")
        if good:
            repairs[lang] = good
    _VOCAB = {
        "exclude_terms": [str(t).lower() for t in raw.get("exclude_terms", [])],
        "subject_terms": [str(t).lower() for t in raw.get("subject_terms", [])],
        "outlet_names": [str(t).lower() for t in raw.get("outlet_names", [])],
        "calque_repairs": repairs,
        "ui": raw.get("ui") or {},
    }
    ui = len(_VOCAB["ui"])
    nrep = sum(len(v) for v in _VOCAB["calque_repairs"].values())
    print(f"  📖 Vocabulary: {len(_VOCAB['exclude_terms'])} exclude terms, "
          f"{len(_VOCAB['subject_terms'])} subject terms, {len(_VOCAB['outlet_names'])} outlet aliases"
          + (f", {nrep} calque repairs" if nrep else "")
          + (f", {ui} ui word sets" if ui else ""))
    if not ui:
        print('  ⚠ vocabulary.json has no "ui" block — the sentences a reader sees will be '
              "English-only. See vocabulary.example.json.")
    else:
        gaps = [k for k in _UI_FALLBACK if k not in _VOCAB["ui"]]
        if gaps:
            print(f"  ⚠ vocabulary.json ui is missing {', '.join(sorted(gaps))} — those sentences "
                  "fall back to English while the rest of the site may not be")
    return _VOCAB


# ─── What kind of thing a tracker is ──────────────────────────────────────────────
# A `process` moves through stages and has a ladder to report. A `facet` is a slice of the subject
# with no such thing — a technology site's "rules & policy" or "hardware & compute" does not advance
# from stage 1 to stage 2 — and a tracker with no ladder of its own must not be handed the engine's
# generic one and made to look like it does. Absent means `process`: that is what every tracker
# published before frames existed has always been.
FRAMES = ("process", "facet")
NO_LADDER = ("no stage ladder — this tracker is a facet of the subject, not a process that moves "
             "through stages; do not describe stages that do not exist")


def _frame_of(cat):
    return (cat or {}).get("frame") if (cat or {}).get("frame") in FRAMES else "process"


# Cross-listing: one event may be *read* from a second facet without being *counted* twice. A single
# short keyword match would cross-list half the corpus on the word "talks", so a second subject
# qualifies only with two of its own distinct terms, or one term long enough to be a phrase.
CROSS_LIST_MIN_TERMS = 2
CROSS_LIST_PHRASE_WORDS = 3
CROSS_LIST_MAX = 2
CROSS_LIST_SHARE_TOP = 3       # how many shared facets a tracker's own page names


def _cross_list(events, sol_id, cat_map, kw_map):
    """Tag each event with the other published subjects it plainly touches.

    Decided by the same keyword prior the classifier is handed, not by the model, and never by adding
    the event to a second tracker's `events`: membership stays single, so `keyMetric`,
    `initiativeCount`, `signalCounts` and `sourceMix` keep meaning exactly one thing. Returns how
    many events were cross-listed, which the run prints and the health endpoint counts.
    """
    order = list(cat_map)
    hits = 0
    for ev in events:
        # `_ev_plain_text`, not `title`: a published row carries `text` in the site's languages and
        # has no `title` at all, so reading `title` alone judged every row carried over from an
        # earlier run on its snippet only. Measured on this site's archive: 11 of 123 rows qualify
        # with the text and snippet together, 2 of 123 when the text is ignored.
        text = f"{_ev_plain_text(ev)} {ev.get('snippet') or ''}".lower()
        found = {}                      # cat_id -> (distinct terms matched, longest term in words)
        for kw, cid in kw_map.items():
            if not kw or cid == sol_id or cid not in cat_map or kw not in text:
                continue
            cnt, longest = found.get(cid, (0, 0))
            found[cid] = (cnt + 1, max(longest, len(kw.split())))
        ranked = sorted(found, key=lambda c: (-found[c][0], order.index(c)))
        keep = [c for c in ranked[:CROSS_LIST_MAX]
                if found[c][0] >= CROSS_LIST_MIN_TERMS or found[c][1] >= CROSS_LIST_PHRASE_WORDS]
        if keep:
            ev["also_in"] = keep
            hits += 1
        else:
            ev.pop("also_in", None)
    return hits


def _shared_with(events, sol_id):
    """The other side of `also_in`: which facets this tracker's rows are also read from, and how often.

    One row cross-listed into two facets contributes once to each of them, never twice to the same,
    and nothing here changes a row's membership — it is a pointer a reader can follow, not a second
    count of the same development.
    """
    counts = {}
    for ev in events:
        for cid in (ev.get("also_in") or []):
            if cid and cid != sol_id:
                counts[cid] = counts.get(cid, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [{"id": cid, "count": c} for cid, c in ranked[:CROSS_LIST_SHARE_TOP]]


def _apply_frame(sol, cat):
    """Say again, out of the site's configuration, what kind of tracker this is and which ladder it
    stands on.

    The published payload carries solution objects over from run to run — a fast run appends events to
    the previous object, a daily run copies a quiet tracker's object forward — so a fact written only
    in the build path never reaches a tracker that already has a history. The first 3.7.0 publish on
    this site reported `crossListed` for all seven trackers and `frame` for none of them for exactly
    this reason. Both carry-over paths call this, and a facet's borrowed ladder is taken back.
    """
    if not cat:
        return
    sol["frame"] = _frame_of(cat)
    if sol["frame"] == "facet":
        sol["phases"] = []
        sol["phaseIndex"] = None
        return
    sol["phases"] = cat.get("phases") or _ui_words("default_phases")
    if isinstance(sol.get("phaseIndex"), int):
        sol["phaseIndex"] = min(max(sol["phaseIndex"], 0), len(sol["phases"]) - 1)


def _frame_stats(data):
    """How the site is cut, and how much of its reporting belongs to more than one facet.

    `crossListedEvents` counts rows that carry a second facet; `crossListing` counts the pairs. The
    two are separate because one row cross-listed into two facets is one row, not two.
    """
    out = {"process": 0, "facet": 0, "crossListedEvents": 0, "crossListing": 0}
    for sol in data.get("solutions", []):
        out["facet" if sol.get("frame") == "facet" else "process"] += 1
        for ev in sol.get("events") or []:
            if ev.get("also_in"):
                out["crossListedEvents"] += 1
                out["crossListing"] += len(ev["also_in"])
    return out


# Fallbacks are English and subject-neutral on purpose: a clone with no vocabulary.json still
# runs, and the warning above tells the operator the reader will get English. No site's words here.
_UI_FALLBACK = {
    "direction_words": {"advancing": {"en": "advancing"}, "stable": {"en": "stable"},
                        "stalling": {"en": "stalling"}},
    "phase_change": {"en": "Phase changed: {from} to {to}"},
    "direction_improved": {"en": "Direction improved: {from} to {to}"},
    "direction_worsened": {"en": "Direction worsened: {from} to {to}"},
    "momentum_summary": {"en": "{advancing} advancing, {stable} stable, {stalling} stalling."},
    "momentum_summary_active": {"en": "{advancing} advancing, {stable} stable, {stalling} stalling "
                                      "({active} active)."},
    "developments_label": {"en": "developments"},
    "default_phases": [{"en": "Announced"}, {"en": "Negotiated"}, {"en": "Agreed"},
                       {"en": "Implemented"}, {"en": "Completed"}],
}


def _ui_words(key):
    """A word set from vocabulary.json → ui (direction words, phase names, a metric label)."""
    return (load_vocabulary().get("ui") or {}).get(key) or _UI_FALLBACK[key]


def _ui_text(key, **fields):
    """One sentence, in every language this site has words for."""
    tmpl = (load_vocabulary().get("ui") or {}).get(key) or _UI_FALLBACK[key]
    out = {}
    for lang, text in tmpl.items():
        try:
            out[lang] = text.format(**fields)
        except (KeyError, IndexError):
            out[lang] = text
            print(f"  ⚠ ui.{key}.{lang} could not be rendered with {sorted(fields)}")
    return out


def _connect(key, a, b):
    """Join two trilingual word sets into one sentence per language. The template carries the
    connective words ("X אל Y" in Hebrew, "من X إلى Y" in Arabic) because that is the only way
    the sentence reads as written rather than assembled."""
    out = {}
    for lang in sorted(set(a) & set(b)):
        out[lang] = _ui_text(key, **{"from": a[lang], "to": b[lang]})[lang]
    return out


def _momentum(counts, active=None):
    """Direction, label and the summary sentence, in one place. This used to be written twice and
    the two copies had drifted: one counted active trackers, the other did not."""
    if counts["advancing"] > counts["stalling"]:
        m_dir, m_label = "advancing", "Net Positive"
    elif counts["stalling"] > counts["advancing"]:
        m_dir, m_label = "stalling", "Net Negative"
    else:
        m_dir, m_label = "stable", "Mixed Signals"
    fields = dict(counts)
    if active is None:
        return m_dir, m_label, _ui_text("momentum_summary", **fields)
    fields["active"] = active
    return m_dir, m_label, _ui_text("momentum_summary_active", **fields)


def _is_language_map(raw):
    """Does this object map the site's own language codes to text?

    Those are stages the frontend translates at reading time — a real site's `categories.json` holds
    stages like `{"en": …, "he": …, "ar": …}`, and its payload must keep all three. So the test is
    against the site's language list rather than against a pattern: a dict whose keys are all
    languages this site publishes is a stage in several languages, and anything else is a machine
    artifact. Flattening one of these would delete a translation, which is the opposite of the fix.
    """
    if not isinstance(raw, dict) or not raw:
        return False
    known = set(_langs()) | {WORK_LANG}
    return (all(str(k) in known for k in raw)
            and all(isinstance(v, str) and v.strip() for v in raw.values()))


def _phase_label(raw):
    """One stage of a tracker as the ladder prints it.

    A stage in `categories.json` is a string, or a localized object like `{"en": "Ceasefire"}`: the
    frontend and the per-tracker page print it as one rung label, in a space about 28 characters
    wide. A model asked to design stages sometimes answers an object with `name` and `description`,
    and the `str()` of that object is what a reader used to get — measured on a wizard-made site,
    the ladder printed `1. {'name': 'Issue Publicatio…` and the per-tracker page printed the whole
    repr as the current stage. So the label is taken out of such an object, and the description is
    left out of a place it never fitted; a stage carrying the site's languages is left whole.
    """
    if _is_language_map(raw):
        return raw
    if isinstance(raw, dict):
        for key in (WORK_LANG, "name", "label", "title", "description"):
            value = str(raw.get(key) or "").strip()
            if value:
                return value
        return ""
    text = str(raw).strip()
    if text.startswith("{") and text.endswith("}"):
        # A stage written as the repr of the object a model answered with. Older pins left these in
        # real sites' categories.json, so the artifact is parsed as the literal it is (ast, not a
        # guess) and the label survives; a string that only looks like this is left alone.
        try:
            import ast
            parsed = ast.literal_eval(text)
        except (SyntaxError, ValueError):
            return text
        if isinstance(parsed, dict):
            return _phase_label(parsed)
        return text
    return text


def _phase_stages(raw):
    """The stages of a tracker, capped at 6 rungs, empty ones dropped, machine artifacts reduced to
    the label a reader can read."""
    return [s for s in (_phase_label(p) for p in (raw or [])) if s][:6]


def _stage_needs_label(value):
    """Is this stage something other than what the ladder prints — a model's stage object, or the
    repr of one? A stage in the site's own languages is not one of those."""
    if isinstance(value, dict):
        return not _is_language_map(value)
    text = value.strip() if isinstance(value, str) else ""
    return text.startswith("{") and text.endswith("}")


def load_categories():
    if not os.path.exists(CATEGORIES_FILE):
        print(f"❌ {CATEGORIES_FILE} not found — which subjects this site tracks is local config. "
              "Copy categories.example.json to categories.json and edit it.", file=sys.stderr)
        sys.exit(1)
    with open(CATEGORIES_FILE, "r", encoding="utf-8") as f:
        cats = json.load(f)
    # This is the one door every path reads a tracker through — the payload, the asks and the
    # rendered ladder — so stage labels are settled here, once, instead of at each of the places
    # that print them. Said out loud, because a file carrying a machine artifact is still the site's
    # editorial file, and the operator should know it is being read as labels.
    broken = sum(1 for c in cats for v in (c.get("phases") or []) if _stage_needs_label(v))
    for c in cats:
        if c.get("phases"):
            c["phases"] = _phase_stages(c["phases"])
    if broken:
        print(f"  \u26a0 categories.json: {broken} stage(s) are not plain labels (an object, or the "
              'repr of one) \u2014 read as their label. Write them as strings, or {"en": \u2026} per '
              "language, and the ladder shows exactly what you wrote.")
    cat_map = {c["id"]: c for c in cats}
    all_ids = list(cat_map.keys())
    core_ids = [c["id"] for c in cats if c.get("core", False)]
    all_kws = {}
    for c in cats:
        kws = c.get("keywords", [])
        if kws:
            all_kws[c["id"]] = kws
        frame = c.get("frame")
        if frame is not None and frame not in FRAMES:
            print(f"  ⚠ categories.json: {c['id']} has frame {frame!r} — not one of "
                  f"{' / '.join(FRAMES)}; treating it as a process")
        if _frame_of(c) == "facet" and c.get("phases"):
            print(f"  ⚠ categories.json: {c['id']} is a facet but declares {len(c['phases'])} "
                  "stage(s). A facet has no ladder; the stages are ignored")
    n_facet = sum(1 for c in cats if _frame_of(c) == "facet")
    if n_facet:
        print(f"  🧭 {n_facet} of {len(cats)} trackers are facets: no ladder, no stage asked of them")
    return cat_map, all_ids, core_ids, all_kws


def save_categories(cat_map):
    cats_list = []
    for c in cat_map.values():
        cats_list.append({
            "id": c["id"],
            "icon": c.get("icon", "📌"),
            "name": c["name"],
            "description": c.get("description", ""),
            "phases": c.get("phases", []),
            "keywords": c.get("keywords", []),
            "core": c.get("core", False),
        })
        if c.get("frame") in FRAMES:
            cats_list[-1]["frame"] = c["frame"]
    with open(CATEGORIES_FILE, "w", encoding="utf-8") as f:
        json.dump(cats_list, f, indent=2, ensure_ascii=False)


def load_prompts():
    if os.path.exists(PROMPTS_FILE):
        with open(PROMPTS_FILE, "r", encoding="utf-8") as f:
            prompts = json.load(f)
        print(f"  📝 Prompts loaded from {PROMPTS_FILE}")
        return prompts
    else:
        # The built-in prompts state the output contract and nothing else: no opinion about which
        # news matters, no terminology. A site run on them would classify by the contract alone.
        print("  ⚠ prompts.json not found — running on the built-in generic prompts, which carry "
              "no editorial policy. Copy prompts.example.json to prompts.json.")
        return _DEFAULT_PROMPTS


# ═══════════════════════════════════════════════════════════════════════
# Lock Management — prevents fast from running while daily is active
# ═══════════════════════════════════════════════════════════════════════

def _write_heartbeat(pid, mode, stage=""):
    """Write heartbeat data to lock file so other processes can check status.

    `started_at` survives while the same pid holds the lock. Overwriting it made --status report a run
    that had been going 20 minutes as "0m12s in", which is the number an operator uses to decide whether
    a run is slow or merely long.
    """
    global _RUN_LOCK_HELD, _RUN_MODE, _RUN_STAGE, _LAST_PULSE
    _RUN_LOCK_HELD = True          # whoever writes a site lock owns a site run
    _RUN_MODE = mode
    _RUN_STAGE = stage or _RUN_STAGE
    _LAST_PULSE = time.time()
    started = time.time()
    try:
        with open(LOCK_FILE, encoding="utf-8") as f:
            prev = json.load(f) or {}
        if prev.get("pid") == pid and prev.get("started_at"):
            started = float(prev["started_at"])
    except Exception:
        pass
    data = {
        "pid": pid,
        "mode": mode,
        "stage": stage,
        "started_at": started,
        "heartbeat_at": time.time(),
    }
    try:
        with open(LOCK_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except Exception:
        pass  # non-critical
    # The endpoint queue is kept alive by the same pulse, so its stage is never a guess and a holder
    # that dies mid-narrative goes stale on schedule rather than looking busy for another 15 minutes.
    # The reverse is not true, and that asymmetry is what caused a check to leave a dead site lock in a
    # live deployment: only a run owns a site lock, so a process that merely holds the endpoint calls
    # endpoint_heartbeat directly. See that function.
    endpoint_heartbeat(stage)


def _lock_holder_state(lock_data):
    """Whether the process that wrote this lock is still running.

    "Busy" and "gone" are different claims and the lock file cannot tell them apart: it holds a pid and a
    heartbeat, and a run killed by a service restart stops updating its heartbeat while its pid is already
    dead. The endpoint queue learned this in 3.14.2; the site's own lock had not, so a killed run blocked
    the next one for the full stale window while `--status` printed "✓ active". Returns
    (alive|None, pid, stage, seconds_since_heartbeat); None means there is no pid available to ask.
    """
    pid = lock_data.get("pid")
    hb = float(lock_data.get("heartbeat_at", 0) or 0)
    age = int(time.time() - hb) if hb else -1
    try:
        pid_i = int(pid)
    except (TypeError, ValueError):
        return None, pid, lock_data.get("stage", "?"), age
    return _pid_alive(pid_i), pid_i, lock_data.get("stage", "?"), age


def acquire_lock(mode):
    """Acquire exclusive lock. For 'daily' mode, takes the lock immediately.
    For 'fast' mode, waits if daily holds the lock (up to LOCK_FAST_MAX_WAIT).
    Returns True if lock acquired, False if fast should skip.
    """
    pid = os.getpid()
    
    if mode == "daily":
        # Daily always takes the lock — overwrites any stale fast lock
        if os.path.exists(LOCK_FILE):
            try:
                with open(LOCK_FILE, "r", encoding="utf-8") as f:
                    existing = json.load(f)
                existing_pid = existing.get("pid")
                existing_mode = existing.get("mode", "unknown")
                last_hb = existing.get("heartbeat_at", 0)
                alive, _pid_i, _stage, age = _lock_holder_state(existing)
                # If existing lock is stale or from a fast run, take it
                if alive is False:
                    print(f"  🔓 the lock holder's process is gone (pid {existing_pid}, mode "
                          f"{existing_mode}, it was at stage '{existing.get('stage', '?')}', last "
                          f"heartbeat {age}s ago) — nothing is running, daily takes the lock")
                elif last_hb and (time.time() - last_hb) > LOCK_STALE_THRESHOLD:
                    print(f"  🔓 Found stale lock (pid {existing_pid}, mode {existing_mode}, {int(time.time()-last_hb)}s old) — taking over")
                elif existing_mode == "fast":
                    print(f"  🔓 Fast lock detected (pid {existing_pid}) — daily takes priority")
                else:
                    print(f"  🔓 Previous daily lock (pid {existing_pid}) — taking over")
            except (json.JSONDecodeError, FileNotFoundError):
                pass  # corrupted lock, take it
        
        _write_heartbeat(pid, "daily", "started")
        print(f"  🔒 Daily lock acquired (pid {pid})")
        return True
    
    elif mode == "fast":
        # Fast waits for daily to finish
        waited = 0
        while waited < LOCK_FAST_MAX_WAIT:
            if not os.path.exists(LOCK_FILE):
                _write_heartbeat(pid, "fast", "started")
                print(f"  🔒 Fast lock acquired (pid {pid})")
                return True
            
            try:
                with open(LOCK_FILE, "r", encoding="utf-8") as f:
                    lock_data = json.load(f)
                holder_mode = lock_data.get("mode", "unknown")
                holder_pid = lock_data.get("pid", "?")
                stage = lock_data.get("stage", "?")
                last_hb = lock_data.get("heartbeat_at", 0)

                alive, _pid_i, _stage, age = _lock_holder_state(lock_data)
                if alive is False:
                    print(f"  🔓 the lock holder's process is gone (pid {holder_pid}, mode "
                          f"{holder_mode}, it was at stage '{stage}', last heartbeat {age}s ago) — "
                          "nothing is running here, so the lock is taken without waiting out the stale "
                          "window. A run interrupted by a service restart leaves exactly this behind.")
                    _write_heartbeat(pid, "fast", "started")
                    return True

                # Check for stale lock
                if last_hb and (time.time() - last_hb) > LOCK_STALE_THRESHOLD:
                    print(f"  🔓 Stale lock detected (pid {holder_pid}, mode {holder_mode}, stage '{stage}', {int(time.time()-last_hb)}s since heartbeat) — taking over")
                    _write_heartbeat(pid, "fast", "started")
                    return True
                
                if holder_mode == "daily":
                    remaining = LOCK_FAST_MAX_WAIT - waited
                    print(f"  ⏳ Daily update running (pid {holder_pid}, stage '{stage}') — fast waiting ({int(remaining)}s remaining)")
                    time.sleep(LOCK_FAST_POLL_INTERVAL)
                    waited += LOCK_FAST_POLL_INTERVAL
                elif holder_mode == "fast":
                    # Another fast holds the lock — check if stale. The stale window stays as the fallback
                    # for a lock with no pid to ask; when the process answers, waiting is correct.
                    if last_hb and (time.time() - last_hb) > LOCK_STALE_THRESHOLD:
                        print(f"  🔓 Stale fast lock (pid {holder_pid}) — taking over")
                        _write_heartbeat(pid, "fast", "started")
                        return True
                    else:
                        print(f"  ⏳ Another fast update running (pid {holder_pid}, stage '{stage}', "
                              f"{age}s since its last heartbeat) — waiting")
                        time.sleep(LOCK_FAST_POLL_INTERVAL)
                        waited += LOCK_FAST_POLL_INTERVAL
                else:
                    # Unknown mode, treat as stale
                    print(f"  🔓 Unknown lock mode '{holder_mode}' — taking over")
                    _write_heartbeat(pid, "fast", "started")
                    return True
            except (json.JSONDecodeError, FileNotFoundError):
                _write_heartbeat(pid, "fast", "started")
                print(f"  🔒 Fast lock acquired (pid {pid})")
                return True
        
        # Timed out — skip this fast run
        print(f"  ⏭️  Daily update still running after {LOCK_FAST_MAX_WAIT}s — skipping this fast run")
        return False
    
    return True


def release_lock(mode):
    """Release the lock file."""
    global _RUN_LOCK_HELD
    _RUN_LOCK_HELD = False
    try:
        if os.path.exists(LOCK_FILE):
            os.remove(LOCK_FILE)
            print(f"  🔓 Lock released")
    except Exception as e:
        print(f"  ⚠ Failed to release lock: {e}")


# ─── Hardcoded default prompts ───
# Built-in prompts: the output CONTRACT the pipeline validates — field names, keys, shapes —
# and deliberately nothing else. Which stories matter, what counts as progress in a given
# subject, and which words to use in which language are a deployment's editorial policy, and
# they live in the gitignored prompts.json (copy prompts.example.json and edit it). When that
# file is missing, load_prompts() says so loudly instead of running quietly on these defaults.
#
# Every literal brace in a prompt that goes through .format() is doubled. Four of the previous
# defaults had single braces and would have raised KeyError had prompts.json ever been absent
# (article_user, taxonomy, research, generate_category) — tools/check-narrative-contract.py now
# asserts the placeholder set of every prompt instead of trusting them.
_DEFAULT_PROMPTS = {
    "classifier": {
        "system": (
            "You classify news articles for a site that tracks a small number of initiatives. "
            "For each article, decide whether it concerns one of them and what it means for it. "
            "Answer with one JSON object and nothing else. Inside string values never use "
            "unescaped double quotes.\n\n"
            "The initiatives this site tracks:\n{CATEGORIES_BLOCK}\n\n"
            "Answer with exactly these keys:\n"
            '  "me_relevant": true or false — does the article concern one of the initiatives '
            'above, or events that bear directly on one?\n'
            '  "category":    the id of that initiative, or null. Only these ids: {CATEGORY_IDS}\n'
            '  "tier":        "initiative" when the article is about the initiative itself — a '
            'decision, plan, agreement, stage, obstacle or setback in it; "context" when it is '
            'about the world around the initiative rather than its own progress.\n'
            '  "sentiment":   "positive" | "neutral" | "negative" — for the initiative, not for '
            "the article's tone.\n"
            '  "type":        "reporting" | "analysis" | "opinion"\n'
            '  "signal_level": "major" | "notable" | "minor" — SIGNAL LEVEL RUBRIC:\n'
            "     major   — a decision, document or framework adopted by a body with the "
            "authority to change the initiative's terms. Being disputed or reversible does not "
            "lower it.\n"
            "     notable — real movement that the initiative could still ignore or undo.\n"
            "     minor   — day-to-day reporting that changes nothing.\n"
            "     Violence and casualties are never major on their own, however serious: judge "
            "what happened to the initiative, not how many people were hurt.\n"
            "     `tier` and `signal_level` are independent. An initiative-tier article can be "
            "minor, and a context-tier article can be notable. Never answer \"context\" to mean "
            "unimportant, and never answer \"minor\" to mean \"not about the initiative\".\n"
            '     An article whose tier is "context" is never "major".'
        ),
    },
    "article_user": {
        "user": (
            "Title: {TITLE}\nSource: {SOURCE}\n{SOURCE_PROFILE}Content: {SNIPPET}\n\n"
            'Return one JSON object with exactly: {{"me_relevant": ..., "category": ..., '
            '"tier": ..., "sentiment": ..., "type": ..., "signal_level": ...}}'
        ),
    },
    "batch_user": {
        "user": (
            "Classify these {BATCH_SIZE} articles. Answer with one object per article under the "
            "key \"results\", in the SAME ORDER as above, one per line.\n\n{ARTICLES_TEXT}\n\n"
            "Each object carries: me_relevant, category, tier, sentiment, type, signal_level. "
            "No article number field. Only these category ids: {CATEGORY_IDS}\n\n"
            "SIGNAL LEVEL RUBRIC for signal_level — major: a decision, document or framework by a "
            "body able to change the initiative's terms, even if it is disputed; notable: real "
            "movement the initiative could still ignore or undo; minor: day-to-day noise around "
            "the initiative, one statement by one official, re-runs of older news. Violence and "
            "casualties are never major on their own, however serious. `tier` and `signal_level` "
            "are independent. An initiative-tier article can be minor, and a context-tier article "
            "can be notable. Never answer \"context\" to mean unimportant."
        ),
    },
    "phases": {
        "system": (
            "You track how far an initiative has progressed. Pick, for each one below, the stage "
            "label that best describes where it stands now. Answer with one JSON object and "
            "nothing else."
        ),
        "user": (
            "For each initiative, choose the current stage from the stages listed for it.\n\n"
            "Rules: a stage marked complete is finished — do not pick it, pick the next one. "
            "Turbulence around an initiative means it is stalled at its current stage, not back "
            "at an earlier one. Move backwards only on clear evidence that a settled outcome was "
            "formally undone. Weigh the most recent events most. Do not advance a stage on one "
            "article alone.\n\n{SOLUTIONS_TEXT}\n\n"
            'Output ONLY: {{"phases": {{"<initiative-id>": <0-based stage index>}}}}'
        ),
    },
    "narrative_select": {
        "system": (
            "You are an editor at a site that tracks initiatives. You do not write prose. You "
            "decide which events a reader should see and whether this week changed the course of "
            "an initiative. Answer with one JSON object and nothing else. Inside string values, "
            "never use unescaped double quotes."
        ),
        "user": (
            "{SOLUTION_NAME} — {STAGE_LINE}. Direction so far: {DIRECTION}.\n\n"
            "EVENTS from the last 7 days, numbered, already ranked by importance. "
            "[initiative] = about the initiative itself; [context] = the events around it.\n"
            "{EVENTS_TEXT}\n\n"
            "Answer with EXACTLY these keys and nothing else:\n"
            '{{\n'
            '  "keyEventIndices":   [integers, 3-5 of the numbers above, most important first],\n'
            '  "keyOpinionIndices": [integers, up to 3, [] if no opinion pieces are listed],\n'
            '  "milestoneUpdates":  [at most 2 items of {{"index": <number of an [initiative] '
            'event>, "date": "YYYY-MM-DD", "en": "<one sentence: what changed, and why it will '
            'still matter in a year>"}}]\n'
            "}}\n\n"
            "Rules:\n"
            "- Only integers that appear above. Never invent an event or a number.\n"
            "- Several rows are often the same development phrased by different outlets. Pick ONE "
            "of them — the clearest wording — and spend the rest of your picks on different "
            "developments.\n"
            "- A milestone is a turning point, not a day: something settled that will still matter "
            "in a year — an agreement signed or collapsed, a new participant or forum, a "
            "recognition, a plan formally adopted, a stage change, a process revived or killed. "
            "Never a single incident, statement or casualty count: those belong in the week's "
            "report. Only an [initiative] event can be a milestone, and its number must be in the "
            "index field. If the week had no turning point, milestoneUpdates is []."
        ),
    },
    "narrative_prose": {
        "system": (
            "You write a short column for a site that tracks initiatives. Journalist's voice: "
            "plain words, short sentences, no jargon, no bureaucratic abstractions. Answer with "
            "one JSON object and nothing else. Inside string values, never use unescaped double "
            "quotes."
        ),
        "user": (
            "{SOLUTION_NAME}\n\n"
            "=== LONG-TERM MEMORY (accumulated over months) ===\n"
            "Previous summary:\n{PREV_LONG_TERM}\n\n"
            "Milestones so far:\n{MILESTONES_TEXT}\n\n"
            "Weekly history (oldest to newest):\n{WEEKLY_HISTORY_TEXT}\n\n"
            "=== EVENTS FROM THE LAST 7 DAYS ===\n{EVENTS_TEXT}\n\n"
            "Answer with EXACTLY these keys and nothing else:\n"
            '{{\n'
            '  "longTerm":        "<3-6 sentences: the arc of this initiative from its origin to '
            'today, using the milestones and the weekly history; incorporate the last 7 days, do '
            'not merely repeat the previous summary>",\n'
            '  "weeklyHighlight": "<4-8 sentences: the last 7 days only. Name each development '
            'with its date written as YYYY-MM-DD and the actors involved: what moved, what failed, '
            'what to watch next week>",\n'
            '  "shifts": [at most 3 items of {{"desc": {SHIFT_DESC}, "type": '
            '"policy|diplomatic|military|economic|humanitarian|political", "direction": '
            '"positive" or "negative", "date": "YYYY-MM-DD"}}]\n'
            "}}\n\n"
            "Rules:\n"
            "- longTerm and weeklyHighlight in English; the site translates those two itself. "
            "Every shift carries the sentence in every language the shape above shows.\n"
            "- Write dates as YYYY-MM-DD. Never write 'yesterday', 'last week' or a day name: a "
            "reader may open this page a week later.\n"
            "- Nothing that is not in the events above. Never write the markers [initiative], "
            "[context] or signal= inside a string."
        ),
    },
    "research": {
        "system": (
            "You help define what a tracker watches. Answer with one JSON object and nothing else."
        ),
        "user": (
            "Improve the definition of this tracked subject: {CATEGORY_ID} ({CATEGORY_NAME})\n"
            "Description: {CATEGORY_DESCRIPTION}\nStages: {CATEGORY_PHASES}\n"
            "Keywords: {CATEGORY_KEYWORDS}\n\nArticles seen recently:\n{ARTICLES_TEXT}\n\n"
            "Rewrite the description, redesign the stages, suggest 6-10 keywords that identify "
            'the subject. Output: {{"description": "...", "phases": [...], "keywords": [...]}}'
        ),
    },
    "generate_category": {
        "system": (
            "You define a new subject for an initiative tracker. Answer with one JSON object and "
            "nothing else."
        ),
        "user": (
            "Define a tracked subject named {CATEGORY_NAME}. It needs a one-paragraph description, "
            "5 stages naming the rungs of progress through it \u2014 each one a short label of a few "
            "words, never an object \u2014 and 6-10 identifying keywords.\n"
            'Output: {{"description": "...", "icon": "...", "phases": [...], "keywords": [...]}}'
        ),
    },
    "new_site_trackers": {
        "system": ("You propose what a brand-new news tracker should follow, from the headlines "
                   "its candidate sources have already published. Answer with one JSON object and "
                   "nothing else."),
        "user": (
            "The site is about: {SUBJECT}.\n\nThese are headlines its candidate sources "
            "published in the last few days:\n{HEADLINES}\n\nPropose 3 to 5 subjects "
            "(\"trackers\") this site should follow side by side. Each needs: id (lower-case "
            "letters, digits and single hyphens, at most 40 characters, stable \u2014 it becomes "
            "part of a URL), name, one-sentence description, 5-12 keywords that identify the "
            "subject in a headline, and 4-6 stages naming the rungs of progress through it \u2014 each "
            "one a short label of a few words, never an object. Keywords are a "
            "prior for a classifier, not a filter: prefer words that actually appear in the "
            "headlines above. A subject with no natural progress still gets stages; they are "
            "ignored for it. Do not propose a subject the headlines above cannot support.\n"
            'Output: {{"categories": [{{"id": "...", "name": "...", "description": "...", '
            '"keywords": [...], "phases": [...]}}]}}'
        ),
    },
    "taxonomy": {
        "system": (
            "You propose what an initiative tracker should watch, from the news it is already "
            "seeing. Answer with one JSON object and nothing else."
        ),
        "user": (
            "These subjects are already tracked:\n{CORE_BLOCK}\n\nNews seen recently that does not "
            "fit them:\n{ARTICLES_TEXT}\n\nPropose up to 5 new subjects worth tracking, each with "
            'id, name, description, icon, 5 phases and keywords. Output: {{"categories": [...]}}'
        ),
    },
    # The vocabulary of the subject is editorial, not mechanical: a real deployment supplies its
    # own term lists (see prompts.json / prompts.example.json) so Hebrew and Arabic read as
    # written by a journalist of that field rather than as transliterations.
    "translation": {
        "he_glossary": "",
        "ar_glossary": "",
    },
}

# ─── Global prompt store ───
PROMPTS = None


def inject_category(cat_map, cat_id, name, description, icon=None):
    if cat_id in cat_map:
        cat_map[cat_id]["description"] = description
    else:
        cat_map[cat_id] = {
            "id": cat_id, "icon": icon or "📌", "name": name,
            "phases": _ui_words("default_phases"),
            "description": description, "keywords": [], "core": False,
        }


# ═══════════════════════════════════════════════════════════════════════
# Date Parsing
# ═══════════════════════════════════════════════════════════════════════

def _parse_rss_date(date_str):
    """Parse RSS date in any common format → ISO 8601 string.
    Handles: RFC 822 (Tue, 02 Jun 2026 21:44:08 +0000), ISO 8601, and fallback."""
    if not date_str:
        return None
    # Try ISO 8601
    try:
        dt = datetime.fromisoformat(date_str)
        return dt.isoformat()
    except (ValueError, TypeError):
        pass
    # Try RFC 822 (emailutils.parsedate_to_datetime handles +0000, GMT, etc.)
    try:
        dt = parsedate_to_datetime(date_str)
        return dt.isoformat()
    except Exception:
        pass
    # Try common patterns: "Jun 2, 2026", "02/06/2026", etc.
    from datetime import datetime as _dt
    for fmt in ("%b %d, %Y", "%d/%m/%Y", "%m/%d/%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = _dt.strptime(date_str.strip(), fmt)
            dt = dt.replace(tzinfo=timezone.utc)
            return dt.isoformat()
        except ValueError:
            pass
    # Give up — last resort: localized month name + year, then unknown
    return _parse_loose_date(date_str)


# ═══════════════════════════════════════════════════════════════════════
# RSS Fetching & Parsing
# ═══════════════════════════════════════════════════════════════════════

def _extract_text(raw_html):
    """Visible text of an RSS description/encoded content block.

    Google News wraps its headline in an anchor whose href is a ~300-character base64
    redirect, and escapes the markup inside the CDATA. BeautifulSoup unescapes it while
    parsing and therefore hands the anchor back as *text* — which is how every snippet
    from the eight Google News feeds reached the classifier and the archive as a redirect
    blob instead of prose (measured: the first 170 characters of a Gaza item were
    `<a href="https://news.google.com/rss/articles/CBMimgFBVV95cUxOSE1lWjBpMF8…`). It also
    invented "entities" (CBMitgJBVV95…, nzkxcgzoyuhmbznoedlav) that the resolution rule's
    entity gate then treated as names.

    So: unescape (twice, because some feeds double-escape), strip tags, drop URL debris.
    Snippets are prose context — the link itself is stored separately in `link`.
    """
    txt = raw_html or ""
    for _ in range(2):
        un = html.unescape(txt)
        if un == txt:
            break
        txt = un
    if HAS_BS4:
        txt = BeautifulSoup(txt, "html.parser").get_text(separator=" ", strip=True)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = re.sub(r"https?://\S+", " ", txt)
    return re.sub(r"\s+", " ", txt).strip()


def _read_response(f):
    """Read an HTTP response body, decoding Content-Encoding.
    Several feeds (Walla, The Independent) only serve gzip/deflate — reading
    them as text produced 0 items."""
    import gzip, zlib
    raw = f.read(2000000)
    enc = (f.headers.get("Content-Encoding") or "").lower()
    if "gzip" in enc:
        try:
            raw = gzip.decompress(raw)
        except OSError:
            pass
    elif "deflate" in enc:
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            try:
                raw = zlib.decompress(raw, -zlib.MAX_WBITS)
            except zlib.error:
                pass
    return raw.decode("utf-8", errors="replace")[:1000000]


# Month names used by feeds that publish localized pubDate values
# (e.g. Crisis Group serves 'الأربعاء, نوفمبر 18, 2026 - 17:44').
_MONTH_WORDS = {}
for _idx, _names in enumerate([
    ("january", "janvier", "gennaio", "enero", "janeiro", "يناير", "كانون الثاني", "ינואר", "января", "ocak"),
    ("february", "fevrier", "febbraio", "febrero", "fevereiro", "فبراير", "شباط", "פברואר", "февраля", "subat"),
    ("march", "mars", "marzo", "março", "مارس", "آذار", "מרץ", "марта", "mart"),
    ("april", "avril", "aprile", "abril", "أبريل", "نيسان", "אפריל", "апреля", "nisan"),
    ("may", "mai", "maggio", "mayo", "maio", "مايو", "أيار", "מאי", "мая"),
    ("june", "juin", "giugno", "junio", "junho", "يونيو", "حزيران", "יוני", "июня", "haziran"),
    ("july", "juillet", "luglio", "julio", "julho", "يوليو", "تموز", "יולי", "июля", "temmuz"),
    ("august", "aout", "agosto", "agosto ", "أغسطس", "آب", "אוגוסט", "августа", "ağustos"),
    ("september", "septembre", "settembre", "septiembre", "setembro", "سبتمبر", "أيلول", "ספטמבר", "сентября", "eylul"),
    ("october", "octobre", "ottobre", "octubre", "outubro", "أكتوبر", "تشرين الأول", "אוקטובר", "октября", "ekim"),
    ("november", "novembre", "novembre", "noviembre", "novembro", "نوفمبر", "تشرين الثاني", "נובמבר", "ноября", "kasim"),
    ("december", "décembre", "dicembre", "diciembre", "dezembro", "دجنبر", "كانون الأول", "דצמבר", "декабря", "aralik"),
], 1):
    for _n in _names:
        _MONTH_WORDS[_n.strip().lower()] = _idx


def _parse_loose_date(date_str):
    """Last-resort parse: any 'month name + year' with an optional day.
    Returns ISO string or None."""
    try:
        s = re.sub(r"\d{1,2}:\d{2}(:\d{2})?", " ", " " + date_str.strip() + " ")
        low = s.lower()
        year_m = re.search(r"\b(19|20)\d{2}\b", s)
        if not year_m:
            return None
        year = int(year_m.group(0))
        month, matched = None, None
        for word, num in _MONTH_WORDS.items():
            if word in low:
                month, matched = num, word
                break
        if not month:
            return None
        after = low.split(matched, 1)[1]
        day_m = re.search(r"\b(\d{1,2})\b", after)
        if not day_m:
            before = re.findall(r"\b(\d{1,2})\b", low.split(matched, 1)[0])
            day_m = re.search(r"(\d{1,2})", before[-1]) if before else None
        day = int(day_m.group(1)) if day_m else 1
        if not 1 <= day <= 31:
            day = 1
        return datetime(year, month, day, tzinfo=timezone.utc).isoformat()
    except Exception:
        return None


def _tag(block, names):
    """Return the text of the first matching tag name (RSS or Atom)."""
    for name in names:
        m = re.search(rf"<{name}\b[^>]*>(.*?)</{name}>", block, re.DOTALL)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return None


def _feed_link(block):
    """Article link from RSS <link>x</link> or Atom <link href="x"/>."""
    m = re.search(r'''<link[^>]*rel=["']alternate["'][^>]*href=["']([^"']+)["']''', block)
    if not m:
        m = re.search(r'''<link[^>]*href=["']([^"']+)["']''', block)
    if m:
        return m.group(1).strip()
    m = re.search(r"<link[^>]*>(.*?)</link>", block, re.DOTALL)
    return m.group(1).strip() if m else ""


# What the engine says to the network when it asks a publisher for a page or a feed. It lives
# here rather than inline because the same identity has to appear in feed fetching *and* in
# feed discovery: a wizard that probes with one user-agent and discovers with another gets
# results the pipeline would never see. Renaming it is a measured change (some hosts answer
# this one with 429s), so it is one edit, not five.
# Who a feed sees when we knock. The string used to be `Mozilla/5.0 (compatible; PeaceMeter/1.0)`:
# `PeaceMeter` is what the predecessor of this pipeline called itself years ago, and it was still printed on
# every request of every site built from this engine, so a publisher deciding whether to let us in is
# answered with a name that does not exist.
#
# Measured on the update server against all 72 configured feeds (2026-12-06) with the pipeline's own headers:
# the old string, an engine string and a site string each fail exactly the same 5 feeds, and a desktop-browser
# string fails those same 5 — Guardian, Amnesty, Euronews-ME, Iran International and the CCHR answer 403/406
# to any user-agent from that machine. A run reports them as healthy only because the corpus already holds
# their validators: conditional GET answers 304 and the blocked body is never asked for again. A bare
# `Mozilla/5.0` is strictly worse (one further feed refuses it). So the name is free to change, and nothing
# about the wire changes.
#
# What the translation ask consists of, as a version tag. Bump it when the ask is reassembled: cached
# decisions then read as older than the rules this site has, which is what makes the count reportable.
TRANSLATION_CONTRACT = "t1"


def _fetch_user_agent():
    """`Mozilla/5.0 (compatible; <site slug>/<engine version>; +<where the site lives>)`.

    A publisher reading their access log should find the site that asked. `site.json -> fetch_user_agent`
    replaces the whole string for a deployment that would rather identify itself some other way.
    """
    site = load_site()
    over = str(site.get("fetch_user_agent") or "").strip()
    if over:
        return over
    who = site.get("slug") or "papertrail"
    ver = SCRIPT_VERSION.split("-")[0]
    base = str(site.get("base_url") or "").strip()
    if base:
        return "Mozilla/5.0 (compatible; %s/%s; +%s)" % (who, ver, base)
    return "Mozilla/5.0 (compatible; %s/%s)" % (who, ver)


def fetch_rss(url, source, max_items, publisher="", corpus=None):
    """One feed. With a corpus open, the request is conditional and the answer is remembered.

    Conditional GET is the polite half of sharing a corpus: a host that already gave us this
    document answers `304` in a few hundred bytes, which is what makes several sites reading the
    same wire without a 429 epidemic possible.
    """
    _pulse_if_due("fetching_rss")   # 75 feeds x a network round trip is a long stage too
    headers = {
        "User-Agent": _fetch_user_agent(),
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
        "Accept-Encoding": "gzip, deflate",
    }
    state = _corpus_state(corpus, url)
    if state:
        if state["etag"]:
            headers["If-None-Match"] = state["etag"]
        if state["last_modified"]:
            headers["If-Modified-Since"] = state["last_modified"]
    try:
        req = Request(url, headers=headers)
        with urlopen(req, timeout=8) as f:
            code = getattr(f, "status", None) or f.getcode()
            etag = (f.headers.get("ETag") or "").strip()
            last_modified = (f.headers.get("Last-Modified") or "").strip()
            xml = "" if code == 304 else _read_response(f)
    except HTTPError as e:
        if e.code == 304:
            # Nothing new: not a failure, and worth saying quietly because it is the shared
            # corpus doing its job.
            _CORPUS_STATS["notModified"] += 1
            _corpus_note(corpus, url, source, publisher, 304, 0,
                        (e.headers.get("ETag") or "").strip(),
                        (e.headers.get("Last-Modified") or "").strip())
            return []
        print(f"  ⚠ {source}: {e}")
        # A soft failure is still a failure: health.json's feeds.failing is the only
        # signal the site has about feed drift, and the append below used to sit after
        # `return []`, so it never ran and the report always said "failing: []".
        _FEED_ERRORS.append({"source": source, "error": str(e)[:120]})
        _corpus_note(corpus, url, source, publisher, e.code, 0)
        return []
    except Exception as e:
        print(f"  ⚠ {source}: {e}")
        _FEED_ERRORS.append({"source": source, "error": str(e)[:120]})
        _corpus_note(corpus, url, source, publisher, 0, 0)
        return []
    if "<html" in xml[:200] or "<!DOCTYPE html" in xml[:200]:
        _FEED_ERRORS.append({"source": source, "error": "answered HTML, not XML"})
        _corpus_note(corpus, url, source, publisher, 0, 0)
        return []

    # RSS 2.0 (<item>) and Atom (<entry>) — Atom feeds were silently dropped before.
    item_blocks = re.findall(r"<item\b[^>]*>(.*?)</item>", xml, re.DOTALL)
    if not item_blocks:
        item_blocks = re.findall(r"<entry\b[^>]*>(.*?)</entry>", xml, re.DOTALL)
    agg_feed = _is_aggregator(url)
    articles = []
    for block in item_blocks[:max_items]:
        title_raw = _tag(block, ("title",))
        if not title_raw:
            continue
        link = _feed_link(block)
        date_raw = _tag(block, ("pubDate", "published", "updated", "dc:date", "date"))

        title = title_raw.replace("<![CDATA[", "").replace("]]>", "")
        title = html.unescape(title)
        title = re.sub(r"&\w+;|&#\d+;|&#x[0-9a-fA-F]+;", "", title)
        title = re.sub(r"<[^>]+>", "", title)

        raw = _tag(block, ("content:encoded", "description", "content", "summary", "media:description"))
        if raw:
            raw = raw.replace("<![CDATA[", "").replace("]]>", "")
            snippet = _extract_text(raw)
        else:
            snippet = ""
        snippet = snippet[:1200]

        # Parse RSS date (RFC 822, ISO 8601, localized month name, or other)
        date_str = _parse_rss_date(date_raw) if date_raw else None

        pub_name, pub_domain = _item_publisher(block) if agg_feed else ("", "")
        articles.append({
            "title": title, "link": link, "date": date_str,
            # Item-level <source> wins (aggregators name the real publisher there), then
            # the feed's declared publisher, then the feed name.
            "source": pub_name or publisher or source,
            "feed": source,
            "source_domain": pub_domain,
            "snippet": snippet,
        })
    if corpus is not None:
        _corpus_store(corpus, url, source, publisher, articles)
        _corpus_note(corpus, url, source, publisher, code or 200, len(articles), etag,
                      last_modified)
    return articles


# ── title hygiene at ingest ────────────────────────────────────────────────
# RSS titles are not event descriptions. They are publisher chrome: rolling live
# blogs, video labels, link digests, and Google-News style " - Outlet" suffixes.
# 16% of published events carried an outlet suffix and 9 were live blogs / link
# roundups / TV tickers, which also made cross-source resolution harder because the
# same story had five different strings attached to it.
_SECTION_PREFIX = re.compile(
    r"^\s*(?:live|live updates|live blog|developing|breaking|watch|video|report|"
    r"analysis|opinion|preview|exclusive|update|updated|podcast)\s*[:|\u2013-]\s*", re.I)
_ROLLING_LIVE = re.compile(r"^\s*[^.:;!?]{0,28}?\blive\b\s*[:|]\s*", re.I)
_TICKER_PREFIX = re.compile(r"^\s*[A-Z][A-Za-z]{1,6}\.\s*[.\u00b7]\s*(?:#\S+\s*)*[|\uff5c]?\s*")
_HASHTAG = re.compile(r"#\w{2,}")
_LINK_DIGEST = re.compile(
    r"^\s*\d{1,2}[/-]\d{1,2}\s+links?\b|\blinks?\s+pt\s*\d?\b|\broundup\b|"
    r"^\s*(?:quick\s+)?links\s*[:|]", re.I)
_OUTLET_SUFFIX = re.compile(r"\s[-\u2013\u2014|]\s?([A-Za-z0-9' .,&()#-]{2,34})\s*$")


def _norm_name(value):
    v = re.sub(r"[^a-z0-9 ]", " ", (value or "").lower())
    v = re.sub(r"\s+", " ", v).strip()
    return v[4:] if v.startswith("the ") else v


_OUTLET_NAMES = None



def _outlet_names():
    """Publisher names we can strip from the end of a headline, from our own config."""
    global _OUTLET_NAMES
    if _OUTLET_NAMES is None:
        # aliases the feeds and profiles do not mention (Google News appends outlet names to
        # headlines of outlets we do not subscribe to), plus every publisher we do know
        raw = [str(x) for x in load_vocabulary().get("outlet_names", [])]
        # stored both ways on purpose: the lookup below compares _norm_name(tail), and "the
        # guardian" normalises to "guardian", so a raw-only list silently never matched
        names = set(raw) | {_norm_name(x) for x in raw}
        try:
            for key in load_source_profiles():
                names.add(_norm_name(key))
        except Exception:
            pass
        try:
            for _name, _url, ft, _pub in map(_feed_entry, load_rss_feeds()):
                names.add(_norm_name(ft or _name))
                names.add(_norm_name(_name))
                if _pub:
                    names.add(_norm_name(_pub))
        except Exception:
            pass
        _OUTLET_NAMES = {n for n in names if len(n) >= 2}
    return _OUTLET_NAMES


def _clean_title(title, publisher=None):
    """Strip publisher chrome. Returns "" for link digests and ticker fragments."""
    t = (title or "").strip()
    if not t or _LINK_DIGEST.search(t):
        return ""
    t = _TICKER_PREFIX.sub("", t)
    t = _ROLLING_LIVE.sub("", t).strip()
    for _ in range(3):
        stripped = _SECTION_PREFIX.sub("", t).strip()
        if stripped == t:
            break
        t = stripped
    # An aggregator item tells us exactly who published it — strip that suffix by name,
    # which works for outlets we have never seen before.
    pub_norm = _norm_name(publisher) if publisher else ""
    if len(pub_norm) >= 2:
        for _ in range(2):
            mt = _OUTLET_SUFFIX.search(t)
            if not mt or _norm_name(mt.group(1)) != pub_norm:
                break
            t = t[:mt.start()].strip()
    names = _outlet_names()
    for _ in range(2):
        mt = _OUTLET_SUFFIX.search(t)
        if not mt:
            break
        tail = _norm_name(mt.group(1))
        if not tail or tail not in names:
            break
        t = t[:mt.start()].strip()
    t = _HASHTAG.sub(" ", t)
    t = _strip_url_debris(t)
    t = _strip_repeated_tail(t)
    t = re.sub(r"\s{2,}", " ", t).strip(" -–—|:. ")
    return t


_URL_DEBRIS = re.compile(r"\s*[-|–—:]?\s*https?://\S*$|\s[-|–—:]\s*https?\w*$")
_TAIL_PHRASE = re.compile(r"[-|–—:]\s*([A-Za-z0-9'’.& ]{2,40})$")


def _strip_url_debris(title):
    """Drop a URL glued to the end of a headline.

    Some feeds put the link inside the title and cut it mid-stream, so the card reads
    "Cyprus seeks active role in IMEC... - https://www.indiaga" or ends in a bare dash.
    """
    t = title
    for _ in range(2):
        nt = _URL_DEBRIS.sub("", t).strip()
        if nt == t:
            break
        t = nt
    return t.strip(" -–—|:")


def _strip_repeated_tail(title):
    """Drop an outlet name repeated at the end of a headline.

    Aggregators append the outlet to a title that already ends with it: "Two-state
    solution 'only viable path to peace' in Mideast: UN chief | Daily Sabah - Daily Sabah".
    The tail is only removed when the words directly before it are the same words, so an
    honest subtitle that merely shares a topic word survives.
    """
    t = title
    for _ in range(2):
        m = _TAIL_PHRASE.search(t)
        if not m:
            break
        tail = m.group(1).strip()
        head = t[:m.start()].rstrip()
        tn = _norm_name(tail)
        if not tn or tn.isdigit():
            break
        if _norm_name(head[-len(tail):]) != tn and tn not in _norm_name(head[-60:]):
            break
        t = head
    return t.strip(" -–—|:")


# ── source truth ───────────────────────────────────────────────────────────
# 8 of our 72 feeds are Google News search feeds. Each of their items carries the
# real publisher in <source url="…">Name</source>, but the pipeline recorded the feed
# name instead, so five outlets describing one development were all "Google News - Gaza":
# cross-source attestation could not accumulate (4 of 132 events had a second source),
# and the classifier was told the bias profile of a search feed instead of Haaretz or
# Al Jazeera. Take the publisher from the item; keep the feed name for diagnostics.
_AGGREGATOR_HOSTS = ("news.google.com", "news.google.co.il", "aggregator.google.com",
                     "www.bing.com", "bing.com", "feedburner.com")
_ITEM_SOURCE = re.compile(r"<source\b[^>]*>(.*?)</source>", re.I | re.DOTALL)
_ITEM_SOURCE_URL = re.compile(r"<source\b[^>]*url=['\"]([^'\"]+)", re.I)


def _url_host(value):
    from urllib.parse import urlsplit
    try:
        host = (urlsplit(value or "").netloc or "").lower()
    except Exception:
        return ""
    return host[4:] if host.startswith("www.") else host


def _is_aggregator(url):
    host = _url_host(url)
    return any(host == h or host.endswith("." + h) for h in _AGGREGATOR_HOSTS)


def _item_publisher(block):
    """(publisher name, publisher domain) for one feed item, when the feed names one."""
    mt = _ITEM_SOURCE.search(block)
    if not mt:
        return "", ""
    name = html.unescape(re.sub(r"<[^>]+>", "", mt.group(1))).strip()
    # Google ships taglines inside the publisher name: "CSIS | Center for Strategic and
    # International Studies", "ABC News - Breaking News, Latest News and Videos".
    name = re.split(r"\s[|\u2013]\s", name)[0].strip()
    if len(name) > 26:
        name = re.split(r"\s-\s", name)[0].strip()
    url_mt = _ITEM_SOURCE_URL.search(block)
    return name, _url_host(url_mt.group(1) if url_mt else "")


_PROFILE_INDEX = None


def _profile_index():
    """source-profiles.json keyed by normalised publisher name (built once)."""
    global _PROFILE_INDEX
    if _PROFILE_INDEX is None:
        try:
            raw = load_source_profiles() or {}
        except Exception:
            raw = {}
        idx = {}
        for key, val in raw.items():
            n = _norm_name(key)
            if n and isinstance(val, dict):
                idx.setdefault(n, val)
        _PROFILE_INDEX = idx
    return _PROFILE_INDEX


def _profile_for(source, source_profiles=None):
    """Bias profile for a publisher name.

    The config is keyed by *feed* names, while after source normalisation the pipeline
    carries publishers, so an exact dict lookup matched almost nothing. Match the
    normalised name, and allow a prefix only on a word boundary ("aljazeera english"
    matches "aljazeera", "israel" alone does not match "israel hayom").
    """
    if not source:
        return None
    if source_profiles:
        hit = source_profiles.get(source)
        if isinstance(hit, dict):
            return hit
    n = _norm_name(source)
    if not n:
        return None
    idx = _profile_index()
    hit = idx.get(n)
    if hit:
        return hit
    for key, val in idx.items():
        if len(key) >= 6 and n.startswith(key + " "):
            return val
        if len(n) >= 6 and key.startswith(n + " "):
            return val
    return None


def _feed_entry(feed):
    """(name, url, tag, publisher) for one row of rss-feeds.json.

    The feed's name is not always its publisher. 23 of the 72 feeds are a section or
    topic of one outlet ("Haaretz - Domestic", "Washington Times - Iran", "BBC - Yemen"),
    and their items were filed under the feed name. One publisher then looked like
    several: the publisher count was inflated, an outlet's coverage was split across
    labels in every aggregate, and — the part that actually broke a feature — an outlet
    could confirm *itself*: "Haaretz - Domestic" counted as a second source for
    "Haaretz" (seen live in the archive). A 4th element names the publisher when the
    feed's own name does not.
    """
    tag = feed[2] if len(feed) > 2 else "media"
    publisher = feed[3] if len(feed) > 3 and feed[3] else ""
    return feed[0], feed[1], tag, publisher


_FEED_PUBLISHERS = None


def _feed_publisher_map():
    """feed name -> publisher, for feeds whose name is a section of an outlet."""
    global _FEED_PUBLISHERS
    if _FEED_PUBLISHERS is None:
        table = {}
        try:
            for feed in load_rss_feeds():
                name, _url, _tag, publisher = _feed_entry(feed)
                if publisher and _norm_name(publisher) != _norm_name(name):
                    table[_norm_name(name)] = publisher
        except Exception:
            pass
        _FEED_PUBLISHERS = table
    return _FEED_PUBLISHERS


def _publisher_label(source):
    """Repair a publisher label that is really a section-feed name."""
    if not source:
        return source
    return _feed_publisher_map().get(_norm_name(source)) or source


def _fix_event_snippet(ev):
    """Re-clean an archived snippet written before `_extract_text` handled escaped markup.

    Memory rows keep the snippet for archive resolution, and for eight feeds that field was
    a Google News redirect blob. Cleaning it here (in the pipeline, not by hand) lets the
    archive converge without a migration.
    """
    snip = ev.get("snippet")
    if not snip:
        return
    clean = _extract_text(snip)
    if clean != snip:
        ev["snippet"] = clean[:1200]


def _fix_event_title(ev):
    """Re-clean an archived headline for URL debris and a doubled outlet name.

    Two patterns survived ingest: a feed that puts the link inside the title and cuts it
    mid-stream ("... Minister Hadjimanolis - https://www.indiaga"), and an aggregator that
    appends an outlet the title already ends with ("... UN chief | Daily Sabah - Daily
    Sabah"). Repaired at publish time so old rows converge without a hand-edit.
    """
    txt = ev.get("text")
    if not isinstance(txt, dict):
        return False
    en = txt.get(WORK_LANG) or ""
    if not en:
        return False
    fixed = re.sub(r"\s{2,}", " ", _strip_repeated_tail(_strip_url_debris(en))).strip(" -–—|:.")
    if not fixed or fixed == en:
        return False
    txt[WORK_LANG] = fixed
    ev["text"] = txt
    return True


def _fix_event_publishers(ev):
    """Normalise an archived event's publishers and remove self-confirmation.

    The archive was built while section feeds were filed under their feed name, so old
    events carry labels like "Haaretz - Domestic". Repairing them in the pipeline (never
    by hand-editing runtime state) lets the one-entry-per-publisher attestation rule apply
    to rows that were written before it existed. A second label for the same publisher
    becomes a reprint, which is what it always was.
    """
    ev["source"] = _publisher_label(ev.get("source"))
    primary = _norm_name(ev.get("source") or "")
    atts = ev.get("attestations") or []
    if not atts:
        return
    kept = []
    for att in atts:
        att["source"] = _publisher_label(att.get("source"))
        n = _norm_name(att.get("source") or "")
        if not n:
            continue
        if n == primary:
            ev.setdefault("reprints", []).append({"source": att.get("source"),
                                                  "link": att.get("link", "")})
            continue
        if any(_norm_name(k.get("source")) == n for k in kept):
            continue
        kept.append(att)
    if kept != atts:
        ev["attestations"] = kept


def fetch_all_feeds(age_hours=None, skip_seen=False):
    feeds = load_rss_feeds()
    print(f"\U0001f4e1 Fetching {len(feeds)} RSS feeds...")
    now = datetime.now(timezone.utc)
    max_age = now.timestamp() - (age_hours * 3600 if age_hours else MAX_AGE_DAYS * 86400)

    corpus = _corpus_open()
    fetched = []
    quiet = []            # feeds that finished with nothing in hand
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as executor:
        futures = {
            executor.submit(fetch_rss, url, name, MAX_ARTICLES_PER_FEED, publisher, corpus):
            (name, url, publisher)
            for name, url, _ft, publisher in map(_feed_entry, feeds)
        }
        try:
            for future in concurrent.futures.as_completed(futures, timeout=45):
                name, url, publisher = futures[future]
                try:
                    got = future.result(timeout=5)
                except Exception:
                    got = []
                if not got:
                    quiet.append((name, url, publisher))
                fetched.extend(got)
        except concurrent.futures.TimeoutError:
            print(f"  ⚠ RSS fetch timeout — got {len(fetched)} articles so far")
        finally:
            executor.shutdown(wait=False)
        for fut, (name, url, publisher) in futures.items():
            if not fut.done() and (name, url, publisher) not in quiet:
                quiet.append((name, url, publisher))
    if corpus is not None:
        fetched.extend(_corpus_recover(corpus, quiet, fetched, max_age))
        _corpus_prune(corpus)
        _report_body_ages()

    all_articles = []
    no_date = 0
    too_old = 0
    junk_titles = 0
    for a in fetched:
        date_str = a.get("date")
        if not date_str:
            # No parseable date — discard, don't assume "now"
            no_date += 1
            continue
        try:
            dt = datetime.fromisoformat(date_str)
            if dt.timestamp() < max_age:
                too_old += 1
                continue
        except Exception:
            no_date += 1
            continue
        publisher = a.get("source") if a.get("feed") and a.get("source") != a.get("feed") else None
        cleaned = _clean_title(a.get("title", ""), publisher)
        if not cleaned:
            junk_titles += 1
            continue
        a["title"] = cleaned
        all_articles.append(a)

    # Dedupe: first by link (exact same article), then by title
    seen_links = set()
    seen_titles = set()
    unique = []
    for a in all_articles:
        link = a.get("link", "").strip().lower()
        title = a["title"].lower().strip()
        if link and link in seen_links:
            continue
        if title in seen_titles:
            continue
        if link:
            seen_links.add(link)
        seen_titles.add(title)
        unique.append(a)

    print(f"  → {len(unique)} unique articles ({len(fetched) - len(unique)} filtered: "
          f"{too_old} too old, {no_date} no date, {junk_titles} link digests/tickers, "
          f"{len(all_articles) - len(unique)} dupes)")
    skipped_seen = 0
    if skip_seen and _seen:
        fresh = [a for a in unique if _article_key(a) not in _seen]
        skipped_seen = len(unique) - len(fresh)
        print(f"  ♻️ {skipped_seen} already classified in an earlier run (skipped), "
              f"{len(fresh)} new")
        unique = fresh

    global _FETCH_STATS
    _FETCH_STATS = {
        "feeds": len(feeds), "feedErrors": len(_FEED_ERRORS),
        "items": len(fetched), "kept": len(unique), "tooOld": too_old,
        "noDate": no_date, "junkTitles": junk_titles,
        "dupes": len(all_articles) - len(unique), "alreadySeen": skipped_seen,
    }
    return unique


# ═══════════════════════════════════════════════════════════════════════
# Phase 1: Taxonomy Proposal
# ═══════════════════════════════════════════════════════════════════════

def probe_feeds(path, max_items=25, out_json=None, wall_seconds=90):
    """What a candidate feed actually gives, before a site is built on it.

    `pt new` asks this before it scaffolds anything, because the one question a list of URLs cannot
    answer is whether there is anything feedable there at all. The fetcher is `fetch_rss` — the same
    one a real run uses, with its gzip, Atom, soft-404 and localized-date handling — so a probe
    cannot flatter a feed the pipeline would fail on, nor fail one the pipeline reads fine.

    It reports each feed's reach as well as its answer: RSS does not go back further than the oldest

    item a feed offers, and that window is the entire history a new site will ever have.

    It asks for twenty-five items rather than eight because a wizard turns this report into a

    recommendation, and "does this feed publish things about your subject?" cannot be answered from

    eight headlines: a general newspaper feed that carries the subject once a week looks empty on

    eight, and a feed that answers with a rolling live blog looks full.

    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            rows = json.load(f)
    except Exception as e:                                       # noqa: BLE001
        print(f"\u274c {path}: {e}", file=sys.stderr)
        return None
    if not isinstance(rows, list) or not rows:
        print(f"\u274c {path}: expected a JSON list of [name, url] rows", file=sys.stderr)
        return None
    rows = [_feed_entry(r) for r in rows]
    print(f"\U0001f50d probing {len(rows)} feed(s) with the fetcher a run of this site would use")

    got = [None] * len(rows)
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(rows))) as ex:
        futs = {ex.submit(fetch_rss, url, name, max_items, publisher): i
                for i, (name, url, _tag, publisher) in enumerate(rows)}
        try:
            for fut in concurrent.futures.as_completed(futs, timeout=wall_seconds):
                got[futs[fut]] = fut.result(timeout=5)
        except concurrent.futures.TimeoutError:
            print(f"  \u26a0 the probe stopped after {wall_seconds}s \u2014 reporting what answered")
        finally:
            ex.shutdown(wait=False)

    errors = {}
    for e in _FEED_ERRORS:
        errors.setdefault(e.get("source"), e.get("error"))

    report = []
    for i, (name, url, _tag, publisher) in enumerate(rows):
        items = got[i]
        row = {"name": name, "url": url, "declared": publisher,
               "answered": items is not None, "entries": len(items or [])}
        if items is None:
            row["error"] = f"no answer within {wall_seconds}s"
        elif not items:
            row["error"] = errors.get(name) or "answered, but not one item in it"
        dates = sorted(a.get("date") for a in (items or []) if a.get("date"))

        row["oldest"], row["newest"] = (dates[0][:10], dates[-1][:10]) if dates else (None, None)

        # A feed that answers with last year's news is not a source for a site whose run reads the

        # last week, and a relevance-ranked query feed is exactly that: it is ranked by match, not by

        # date, so most of what it offers is already history. This is the number that decides whether

        # the next run would find anything at all.

        cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")

        row["fresh"] = sum(1 for d in dates if d[:10] >= cutoff)

        row["freshDays"] = 7
        pubs = collections.Counter(a.get("source") for a in (items or []) if a.get("source"))
        row["publishers"] = [p for p, _n in pubs.most_common(3)]
        # The share matters when a wizard turns a probe into configuration: naming a feed's
        # publisher is an editorial claim, and it is only defensible when the items themselves
        # agree. See _feed_rows_from_probe in pt.py.
        row["publisherCounts"] = [{"name": p, "count": n} for p, n in pubs.most_common(3)]
        row["samples"] = [str(a.get("title", ""))[:120] for a in (items or [])[:15]]
        report.append(row)

    for row in sorted(report, key=lambda r: (-r["entries"], r["name"])):
        if row["entries"]:
            print(f"  \u2713 {row['entries']:>3} item(s)  {row['oldest']} \u2192 {row['newest']}  "

                  f"{row['fresh']} inside the last {row['freshDays']} days  {row['name']}")
            if row["publishers"] and row["publishers"][0] != row["name"]:
                print(f"      published by: {', '.join(row['publishers'])}")
            for t in row["samples"][:3]:

                print(f"      \u00b7 {t}")

            if len(row["samples"]) > 3:

                print(f"      \u00b7 \u2026 {len(row['samples']) - 3} more headline(s) in the report")
        else:
            print(f"  \u2717   0 item(s)  {row['name']} \u2014 {row['error']}")

    answered = [r for r in report if r["entries"]]
    total = sum(r["entries"] for r in report)
    oldest = min((r["oldest"] for r in answered if r["oldest"]), default=None)
    feeding = [r for r in report if r.get("fresh")]

    print(f"\n  {len(answered)} of {len(report)} feed(s) gave items, {total} items in total")

    print(f"  {len(feeding)} of them offered something inside the last 7 days, which is the window a "

          "run reads:\n  a feed outside it answers today and publishes nothing.")
    if oldest:
        print(f"  the furthest back any of them reached is {oldest}. That is a gift, not a promise: "

              "the first run of this\n  site is the only moment it will ever see those items, and "

              "RSS never reaches further back.")
    result = {"feeds": report, "answered": len(answered), "entries": total, "oldest": oldest}
    if out_json:
        try:
            with open(out_json, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, indent=1)
            print(f"  report written: {out_json}")
        except Exception as e:                                       # noqa: BLE001
            print(f"  \u26a0 could not write {out_json}: {e}", file=sys.stderr)
    return result


def _read_page(url, timeout=15):
    """GET a page as text, with the encoding handling the feed fetcher already has."""
    req = Request(url, headers={
        "User-Agent": _fetch_user_agent(),
        "Accept": "text/html,application/xhtml+xml,*/*",
        "Accept-Encoding": "gzip, deflate",
    })
    with urlopen(req, timeout=timeout) as f:
        return _read_response(f)


def find_feeds(urls, out_json=None, timeout=15):
    """Where a publisher's own pages advertise their feeds.

    A person setting up a site knows *publishers* ("BBC", "the local paper", "the ministry") far more
    readily than feed URLs, and most publishers advertise the feed in their HTML. This reads each page
    once with the engine's own fetch identity, takes what it advertises, and only then falls back to
    the handful of conventional paths — recording which is which, because a guessed path that answers
    is a different kind of claim than a link the publisher put there.
    """
    from urllib.parse import urljoin, urlparse

    try:
        with open(urls, "r", encoding="utf-8") as f:
            pages = json.load(f)
    except Exception as e:                                       # noqa: BLE001
        print(f"\u274c {urls}: expected a JSON list of page URLs \u2014 {e}", file=sys.stderr)
        return None
    if not isinstance(pages, list) or not pages:
        print(f"\u274c {urls}: expected a JSON list of page URLs", file=sys.stderr)
        return None

    advertised = re.compile(
        r"""<link\b[^>]*?(?:rel=["']alternate["'][^>]*?type=["'](?:application|text)/(?:rss|atom)"""
        r"""(?:\+xml)?["']|type=["'](?:application|text)/(?:rss|atom)(?:\+xml)?["'][^>]*?"""
        r"""rel=["']alternate["'])[^>]*?>""", re.I)
    href_of = re.compile(r"""href=["']([^"']+)["']""", re.I)
    title_of = re.compile(r"""title=["']([^"']+)["']""", re.I)
    link_hint = re.compile(r"""<a\b[^>]*?href=["']([^"']*(?:/rss|/feed|\.rss|\.xml)[^"']*)["']""", re.I)
    GUESSES = ("/rss", "/feed", "/rss.xml", "/feed/")

    report = []
    for page in pages:
        page = str(page).strip()
        if not page:
            continue
        row = {"page": page, "candidates": [], "error": None}
        try:
            html = _read_page(page, timeout=timeout)
        except Exception as e:                                   # noqa: BLE001
            row["error"] = str(e)[:140]
            report.append(row)
            print(f"  \u2717 {page} \u2014 {row['error']}")
            continue
        seen = set()

        def add(u, evidence, label=""):
            u = (u or "").strip()
            if not u or u.startswith(("mailto:", "javascript:", "#", "data:")):
                return
            absolute = urljoin(page, u)
            if absolute in seen:
                return
            seen.add(absolute)
            row["candidates"].append({"feed": absolute, "evidence": evidence, "title": label})

        for tag in advertised.findall(html)[:6]:
            m = href_of.search(tag)
            t = title_of.search(tag)
            add(m.group(1) if m else "", "advertised by the publisher in <link rel=alternate>",
                (t.group(1) if t else "")[:60])
        for u in link_hint.findall(html)[:8]:
            add(u, "a link on the page that looks like a feed")
        if not row["candidates"]:
            parts = urlparse(page)
            root = "%s://%s" % (parts.scheme, parts.netloc)
            for path in GUESSES:
                add(root + path, "guessed at a conventional path")
        report.append(row)
        print(f"  \u2713 {page}: {len(row['candidates'])} candidate(s)")
        for c in row["candidates"][:6]:
            print(f"      · {c['feed']}  ({c['evidence']})")

    flat = []
    for row in report:
        for c in row["candidates"]:
            flat.append([c.get("title") or _host_of(row["page"]), c["feed"]])
    print(f"\n  {len(flat)} candidate feed(s) from {len(report)} page(s)")
    if out_json:
        try:
            with open(out_json, "w", encoding="utf-8") as f:
                json.dump({"pages": report, "feeds": flat}, f, ensure_ascii=False, indent=1)
            print(f"  candidates written: {out_json}")
        except Exception as e:                                       # noqa: BLE001
            print(f"  \u26a0 could not write {out_json}: {e}", file=sys.stderr)
    return {"pages": report, "feeds": flat}


def _host_of(url):
    from urllib.parse import urlparse
    return (urlparse(url).netloc or url).replace("www.", "")


def _stem5(word):

    """A blunt stem for the work language: the first five letters, or the whole word if shorter.

    A keyword is not a string to grep for. A proposal that wrote "customs terminals" has to be allowed

    to match a headline that wrote "custom terminal", and "railways" has to match "railway". Five

    letters is roughly where English inflection stops changing which word a word is. It is crude on

    purpose: a real stemmer would have to know a language, and this engine publishes in three.

    """

    w = re.sub(r"[^a-z0-9\u0590-\u05ff\u0600-\u06ff]+", "", str(word).lower())

    return w[:5] if len(w) >= 5 else w

def _keyword_seen(keyword, evidence, stems):

    """Has this proposed keyword been seen in what the candidate sources actually published?

    Exact phrase first, because that is the strongest claim. Then one word of at least five letters

    whose stem appears: that is what a plural, a gerund or a compound gets you. Then the whole phrase

    word by word, for a keyword made only of short words. What stays refused is a keyword none of

    whose words appear anywhere in the fetched headlines \u2014 which is the definition of a tracker

    invented from a wish rather than from the source.

    """

    keyword = (keyword or "").strip().lower()

    if not keyword:

        return False

    if keyword in evidence:

        return True

    words = [w for w in re.split(r"[^a-z0-9\u0590-\u05ff\u0600-\u06ff]+", keyword) if w]

    if not words:

        return False

    if any(len(w) >= 5 and _stem5(w) in stems for w in words):

        return True

    return len(words) > 1 and all(len(w) >= 4 and _stem5(w) in stems for w in words)

def propose_trackers_from_probe(report_path, subject, out_path=None, limit=60):
    """Name the trackers a brand-new site should follow, from headlines it has already fetched.

    This is the one step of setting up a site that a person cannot be asked to do well cold: writing
    `categories.json` means deciding, before seeing any data, what processes are worth following and
    what words identify them in a headline. The probe already fetched real headlines, so the ask is
    grounded in them, and the answer is then *checked against that same evidence*: a tracker whose
    keywords appear in none of the fetched headlines is a wish, not a tracker, and is dropped loudly
    rather than published as an empty bucket.
    """
    try:
        with open(report_path, "r", encoding="utf-8") as f:
            report = json.load(f)
    except Exception as e:                                       # noqa: BLE001
        print(f"\u274c {report_path}: {e}", file=sys.stderr)
        return None
    headlines = []
    for row in report.get("feeds", []):
        for t in row.get("samples") or []:
            t = str(t).strip()
            if t and t not in headlines:
                headlines.append(f"- [{row.get('name')}] {t}")
        if len(headlines) >= limit:
            break
    if not headlines:
        print("\u274c the probe report holds no headlines to learn from \u2014 probe the feeds first",
              file=sys.stderr)
        return None

    prompts = PROMPTS if isinstance(PROMPTS, dict) else load_prompts()
    # A site's prompts.json written before this ask existed still gets the built-in contract: the
    # ask is about the engine's output shape, not about the subject's vocabulary.
    ask = (prompts or {}).get("new_site_trackers") or _DEFAULT_PROMPTS["new_site_trackers"]
    user = ask["user"].format(SUBJECT=subject, HEADLINES="\n".join(headlines[:limit]))
    try:
        data = _llm_chat(
            [{"role": "system", "content": ask["system"]}, {"role": "user", "content": user}],
            max_tokens=2500, temperature=0.0, json_mode=True)
    except Exception as e:                                       # noqa: BLE001
        print(f"\u274c the model endpoint did not answer ({e}) \u2014 write categories.json yourself "
              "from the placeholder", file=sys.stderr)
        return None
    if isinstance(data, str):
        data = _safe_json(_repair_json(data))
    if not isinstance(data, dict) or not isinstance(data.get("categories"), list):
        print("\u274c the answer is not the object the ask asked for \u2014 nothing was written",
              file=sys.stderr)
        return None

    evidence = " \n ".join(headlines[:limit]).lower()

    evidence_stems = {_stem5(w) for w in re.findall(r"[a-z\u0590-\u05ff\u0600-\u06ff]+", evidence)

                      if len(w) >= 4}

    proposals, dropped = [], []
    for cat in data["categories"]:
        if not isinstance(cat, dict):
            dropped.append(("not an object", str(cat)[:40]))
            continue
        cid = re.sub(r"[^a-z0-9-]+", "-", str(cat.get("id") or "").lower().strip()).strip("-")
        cid = re.sub(r"-{2,}", "-", cid)[:40]
        if not re.match(r"^[a-z0-9][a-z0-9-]{1,38}$", cid):
            dropped.append(("id cannot be a /s/<id> path segment", str(cat.get("id"))[:40]))
            continue
        name = str(cat.get("name") or "").strip()
        if not name:
            dropped.append(("no name", cid))
            continue
        keywords = [str(k).strip().lower() for k in (cat.get("keywords") or []) if str(k).strip()]
        keywords = list(dict.fromkeys(keywords))[:12]
        if len(keywords) < 3:
            dropped.append((f"only {len(keywords)} keyword(s)", cid))
            continue
        # The ask invites stages; a model often answers objects. Reduced to their label here, at
        # the door, so a site's categories.json never starts life holding a repr.
        phases = _phase_stages(cat.get("phases"))
        if any(cid == c["id"] for c in proposals):
            dropped.append(("duplicate id", cid))
            continue
        hit = [k for k in keywords if _keyword_seen(k, evidence, evidence_stems)]
        if not hit:
            dropped.append(("no keyword appears in a single fetched headline", cid))
            continue
        proposals.append({
            "id": cid, "name": {WORK_LANG: name},
            "description": {WORK_LANG: str(cat.get("description") or "").strip()},
            "icon": str(cat.get("icon") or "\U0001f4cc"),
            "keywords": keywords, "phases": phases,
            "matchedKeywords": len(hit),
        })
        if len(proposals) >= 5:
            break

    print(f"  {len(proposals)} tracker(s) proposed from {len(headlines)} fetched headline(s)")

    print("    (a proposal is refused when none of its keywords appear in those headlines: the")

    print("     headlines are the only evidence a brand-new site has)")
    for c in proposals:
        print(f"    \u2713 {c['id']}: {c['name'][WORK_LANG]} "
              f"({len(c['keywords'])} keywords, {len(c['phases'])} stages, "
              f"{c['matchedKeywords']} keyword(s) seen in the headlines)")
    for why, what in dropped:
        print(f"    \u2717 dropped {what} \u2014 {why}")
    if not proposals:
        print("\u274c nothing the model proposed survived the evidence check \u2014 write the trackers "
              "yourself", file=sys.stderr)
        return None
    for c in proposals:
        c.pop("matchedKeywords", None)
    if out_path:
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(proposals, f, ensure_ascii=False, indent=1)
            f.write("\n")
        print(f"  categories written: {out_path}")
    return proposals


def propose_taxonomy(articles, core_cats=None):
    sample = articles[:100]
    lines = [f"{i+1}. {a['title']}" for i, a in enumerate(sample)]
    articles_text = "\n".join(lines)

    core_block = ""
    if core_cats:
        core_lines = [f"  - {c['id']}: {c['name']} — {c['description']}" for c in core_cats]
        core_block = "\n\nCORE categories (MUST include):\n" + "\n".join(core_lines)

    prompt = PROMPTS["taxonomy"]["user"].format(CORE_BLOCK=core_block, ARTICLES_TEXT=articles_text)
    return _llm_chat([
        {"role": "system", "content": PROMPTS["taxonomy"]["system"]},
        {"role": "user", "content": prompt}
    ], max_tokens=16000, timeout=300)


# ═══════════════════════════════════════════════════════════════════════
# Phase 2: AI Classification (with source_weight + signal_level + type)
# ═══════════════════════════════════════════════════════════════════════

SIGNAL_LEVELS = ("major", "notable", "minor")
SIGNAL_VALUE = {"major": 9, "notable": 5, "minor": 2}   # internal ranking weight only
# What kind of thing a momentum shift was. Protocol, not vocabulary: the payload publishes one of these
# words and the frontend renders it, so it is named here rather than left inline where it reads like a
# term list. A site's own keywords are allowed to be ordinary English words — "diplomatic", "military" —
# and this list must not be mistaken for the site's vocabulary having crept back into the code.
SHIFT_TYPES = ("policy", "diplomatic", "military", "economic", "humanitarian", "political")


def _level_from_score(score, tier=None):
    """Fold an old 1-10 grade into the three levels (archive rows predate the levels)."""
    try:
        s = float(score)
    except (TypeError, ValueError):
        return "notable"
    if s >= 8 and tier != "context":
        return "major"
    return "notable" if s >= 5 else "minor"


def _signal_of(obj, tier=None):
    """Normalise one verdict onto three levels, and derive the number used for ranking.

    The 1-10 scale was fake precision: across 158 published events a quarter sat exactly on 5,
    nothing reached 9 or 10, and the two things that consumed it — the card order and the
    "major development" badge, gated at signal_score >= 9 — were sorted by volume and never
    fired respectively. Three levels with a written rubric is a question a model answers the
    same way twice. Both shapes are accepted here: archived rows carry only a number, and a
    parse gap still needs a default, so signal_score is derived from the level, never the other
    way round, and is never published as a grade.

    A context-tier verdict is capped at notable. This is the same rule the prompt states, put in
    code as well because the prompt can be reworded by anyone editing prompts.json while the
    reader's card cannot: only initiative-tier content may be called the biggest kind of
    development, so a strike or a casualty report can never push a tracker to the top of the
    page. Measured before the cap: one batch of anchor headlines promoted "two Italians killed in
    an Iranian drone attack" to major on its own.
    """
    lvl = str(obj.get("signal_level") or "").strip().lower()
    tier = tier if tier in ("initiative", "context") else obj.get("tier")
    if lvl not in SIGNAL_LEVELS:
        score = obj.get("signal_score")
        lvl = _level_from_score(score, tier) if score is not None else "notable"
    elif lvl == "major" and tier == "context":
        lvl = "notable"
    obj["signal_level"] = lvl
    obj["signal_score"] = SIGNAL_VALUE[lvl]
    return lvl


def _make_classifier_prompt(cat_map, solution_contexts=None):
    cat_ids = list(cat_map.keys())
    lines = []
    for cid in cat_ids:
        c = cat_map[cid]
        line = f"  {cid}: {c['name']} — {c['description']}"
        phases = c.get("phases", [])
        if phases:
            phase_strs = [p.get(WORK_LANG, p) if isinstance(p, dict) else p for p in phases]
            line += f"\n    Phases: {' → '.join(phase_strs)}"
        if solution_contexts and cid in solution_contexts:
            line += f"\n    [Context: {solution_contexts[cid]}]"
        lines.append(line)
    block = "\n".join(lines)
    cat_list = ", ".join(cat_ids)
    return PROMPTS["classifier"]["system"].format(CATEGORIES_BLOCK=block, CATEGORY_IDS=cat_list), cat_ids




def _kw_map_from(all_kws):
    """keyword → category. The only source of keywords is each category's own `keywords` list
    (categories.json), which the admin panel edits. Nothing is baked into the engine: measured,
    111 terms for 7 trackers, and moving them out changed no classification decision (348 texts,
    113 hints / 14 pre-filtered identical)."""
    kw_map = {}
    for cat_id, kws in all_kws.items():
        for kw in kws:
            kw_map[str(kw).lower().strip()] = cat_id
    return kw_map


def _build_keyword_map(cat_map):
    return _kw_map_from({c["id"]: c.get("keywords", [])
                         for c in cat_map.values() if c.get("keywords")})


def _keyword_classify_one(title, snippet, kw_map, order=None):
    """Classify a single article by keywords. Returns (category_id, confidence) or (None, 0).

    `order` is the order the categories appear in categories.json. Without it a tie between two
    categories is settled by whichever keyword hash landed first in the map, so the same corpus
    could hand the classifier a different hint after any edit to a keyword list. Ties now go to
    the category listed first, which is the one the operator considers primary.
    """
    text = f"{title} {snippet}".lower()
    scores = {}
    for kw, cat_id in kw_map.items():
        if kw in text:
            scores[cat_id] = scores.get(cat_id, 0) + 1
    if scores:
        rank = {cid: i for i, cid in enumerate(order or [])}
        best = max(scores, key=lambda c: (scores[c], -rank.get(c, len(rank))))
        return best, scores[best]
    return None, 0


def _batch_classify(articles, system_prompt, valid_ids, source_profiles=None, batch_size=10, hints=None):
    """Classify a batch of articles in a single LLM call.
    `hints` maps id(article) -> category the keyword pass suggests; the model may overrule it.
    Returns list of classification dicts, one per article."""
    n = len(articles)
    hints = hints or {}
    txt = ""
    for j, a in enumerate(articles):
        source = a.get("source", "")
        profile = ""
        sp = _profile_for(source, source_profiles)
        if sp:
            profile = f" (bias: {sp.get('lean','unknown')}, {sp.get('region','unknown')})"
        hint = hints.get(id(a))
        hint_line = f"\n<hint-category>{hint}</hint-category>" if hint else ""
        txt += (f"<article_{j+1}>\n<title>{a['title']}</title>\n"
                f"<snippet>{a.get('snippet','')[:300]}</snippet>\n"
                f"<source>{source}{profile}</source>{hint_line}\n</article_{j+1}>\n")

    user = PROMPTS["batch_user"]["user"].format(
        BATCH_SIZE=n, ARTICLES_TEXT=txt, CATEGORY_IDS=", ".join(valid_ids)
    )
    # The shared classifier prompt is written for one article; under response_format
    # json_object the model then answers for the *first* article only and the whole
    # batch has to be retried one by one. State the batch contract explicitly.
    batch_system = system_prompt + (
        "\n\nBATCH MODE: several articles are being classified in this one turn. "
        'Answer with a single JSON object of the form {"results": [ ... ]} containing '
        "exactly " + str(n) + " classification objects, one per article, in the same order as "
        "the articles above. Never answer for only the first article, never add prose, "
        "never add other keys."
        "\nA <hint-category> tag, where present, is only what the surface keywords suggested — "
        "read the article and overrule it if the article says otherwise."
    )

    body = {
        "model": AI_MODEL,
        "messages": [
            {"role": "system", "content": batch_system},
            {"role": "user", "content": user},
        ],
        # A 10-article batch of 10 classification objects does not fit in a fixed 2000.
        "max_tokens": min(8000, max(2000, 260 * n)),
        "temperature": 0.0,
        "response_format": {"type": "json_object"},
        "chat_template_kwargs": {"enable_thinking": False},
    }

    raw = None
    parsed = None
    for attempt in range(2):
        response = _post_llm(body, timeout=300)
        if response is None:
            return None
        raw = response.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
        if raw.startswith("```"):
            lines = raw.split("\n")
            raw = "\n".join(lines[1:-1]).strip() if len(lines) > 2 else "".join(lines[1:]).strip()
        parsed = _safe_json(raw)
        if parsed is not None:
            break
        print(f"  ⚠ Batch response truncated/unparseable (attempt {attempt + 1}/2) — retrying")
    if isinstance(parsed, dict):
        # Accept the wrapper under whatever key the model picked, and a bare
        # classification object when only one article was asked for.
        for key in ("results", "articles", "classifications", "items", "data"):
            if isinstance(parsed.get(key), list):
                parsed = parsed[key]
                break
        else:
            lists = [v for v in parsed.values() if isinstance(v, list)]
            if len(lists) == 1:
                parsed = lists[0]
            elif n == 1 and ("category" in parsed or "me_relevant" in parsed):
                parsed = [parsed]
    if isinstance(parsed, list) and len(parsed) == n:
        # Fill in defaults
        results = []
        for item in parsed:
            item.setdefault("type", "reporting")
            item.setdefault("source_weight", 2)
            _signal_of(item)
            results.append(item)
        return results

    # Parse failed — return None to trigger fallback (preserve raw for debugging)
    try:
        os.makedirs(STAGING_DIR, exist_ok=True)
        dbg = os.path.join(STAGING_DIR, f"batch_raw_{int(time.time())}.txt")
        with open(dbg, "w", encoding="utf-8") as f:
            f.write(raw)
        print(f"  ⚠ Batch JSON parse failed (expected {n} results, got {len(parsed) if isinstance(parsed, list) else 'non-list'}) — raw saved to {dbg}")
        if raw:
            print("     " + " ".join(raw[:200].split()))
    except Exception:
        pass
    return None


def _classify_article(article, system_prompt, valid_ids, source_profiles=None, hint=None):
    """Classify one article. Returns dict with type, signal_level, source_weight."""
    snippet = article.get("snippet", "")
    context = snippet if snippet else article["title"]
    source_line = f"\n<source>{article['source']}</source>" if article.get("source") else ""

    # Source profile context
    source_name = article.get("source", "")
    source_profile = "N/A"
    sp = _profile_for(source_name, source_profiles)
    if sp:
        source_profile = f"lean={sp.get('lean','unknown')}, region={sp.get('region','unknown')}"

    user_prompt = PROMPTS["article_user"]["user"].format(
        TITLE=article['title'],
        SNIPPET=context,
        SOURCE=article.get('source', ''),
        SOURCE_PROFILE=source_profile
    )
    if hint:
        user_prompt += (f"\n<hint-category>{hint}</hint-category>\n"
                        "The keywords on this article suggest that category. It is a suggestion "
                        "only — judge the article, and pick another category if it fits better.")

    body = {
        "model": AI_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ],
        "max_tokens": 1500,
        "temperature": 0.0,
        "response_format": {"type": "json_object"},
        "chat_template_kwargs": {"enable_thinking": False},
    }

    response = _post_llm(body, timeout=120)
    if response is None:
        return None

    result_text = response.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
    if not result_text:
        return {"_refused": True, "_text": "(empty response)"}

    if result_text.startswith("```"):
        lines = result_text.split("\n")
        result_text = "\n".join(lines[1:-1]).strip() if len(lines) > 2 else "".join(lines[1:]).strip()

    first_brace = result_text.find('{')
    last_brace = result_text.rfind('}')
    if first_brace != -1 and last_brace > first_brace:
        try:
            obj = json.loads(result_text[first_brace:last_brace+1])
            if "me_relevant" in obj:
                # Ensure new fields exist
                obj.setdefault("type", "reporting")
                obj.setdefault("source_weight", 2)
                _signal_of(obj)
                return obj
        except json.JSONDecodeError:
            pass
    return {"_refused": True, "_text": result_text[:100]}


def classify_articles(articles, system_prompt, valid_ids, source_profiles=None):
    """Two-pass classification: keyword filter → batch LLM for uncertain articles.
    Pass 1: pre-filter on the site's exclusion terms (unless a subject term rescues the item),
    then a keyword *prior* (conf>=2). Both lists are local config: vocabulary.json, categories.json.
    Pass 2: Batch LLM classify remaining articles (batch_size=25)
    Falls back to single-article LLM if batch parse fails."""
    _vocab = load_vocabulary()
    exclude_terms = _vocab["exclude_terms"]
    subject_terms = _vocab["subject_terms"]
    KW_THRESHOLD = 2  # Minimum keyword confidence for pass-1 acceptance
    BATCH_SIZE = 25

    print(f"\U0001f916 Classifying {len(articles)} articles (two-pass: keyword + batch LLM)...")
    pairs = []
    relevant = 0
    dropped = 0
    pre_filtered = 0
    kw_hinted = 0
    ai_failures = 0
    llm_answered = 0
    ai_refusals = 0
    kw_fallback = 0
    stage_file = os.path.join(STAGING_DIR, "classification.json")
    start_time = time.time()

    kw_map = _kw_map_from(all_kws)
    # ── PASS 1: exclusion filter, then keyword *prior* ──
    # A keyword match used to be a verdict: it pinned sentiment to "neutral", type to
    # "reporting" and signal to 5, and skipped the LLM outright - about a third of the
    # corpus. So a third of the judgement behind momentum and ranking was a constant.
    # The match is now only a hint handed to the classifier, which can overrule it.
    remaining = []
    hints = {}
    for article in articles:
        text = f"{article['title']} {article.get('snippet', '')}".lower()
        excluded = any(kw in text for kw in exclude_terms)
        if excluded and not any(kw in text for kw in subject_terms):
            article["_outcome"] = "prefilter"
            pre_filtered += 1
            continue

        cat_id, conf = _keyword_classify_one(article['title'], article.get('snippet', ''), kw_map,
                                             order=valid_ids)
        if conf >= KW_THRESHOLD and cat_id:
            hints[id(article)] = cat_id
            kw_hinted += 1
        remaining.append(article)

    global _CLASSIFY_STATS
    _CLASSIFY_STATS = {"prefiltered": pre_filtered, "forLlm": len(remaining), "hints": kw_hinted}
    print(f"  Pass 1: {pre_filtered} pre-filtered, {len(remaining)} for the LLM"
          f" ({kw_hinted} keyword hints)")

    def _classify_hinted(article):
        """Single-article classification carrying this article's keyword hint."""
        return _classify_article(article, system_prompt, valid_ids, source_profiles,
                                 hint=hints.get(id(article)))

    # ── PASS 2: Batch LLM for remaining ──
    if remaining:
        print(f"  Pass 2: Batch LLM classifying {len(remaining)} articles (batch={BATCH_SIZE})...")
        batch_idx = 0
        for bi in range(0, len(remaining), BATCH_SIZE):
            batch = remaining[bi:bi+BATCH_SIZE]
            batch_idx += 1

            # Try batch classification
            batch_results = _batch_classify(batch, system_prompt, valid_ids, source_profiles,
                                            BATCH_SIZE, hints=hints)

            if batch_results is None:
                # Batch parse failed — fall back to single-article
                print(f"  ⚠ Batch {batch_idx} parse failed, falling back to single-article")
                for article in batch:
                    result = _classify_hinted(article)
                    if isinstance(result, dict) and result.get("_refused"):
                        ai_refusals += 1
                        continue
                    if result is None:
                        ai_failures += 1
                        if ai_failures <= 3:
                            result = _classify_hinted(article)
                            if result: ai_failures = 0
                        if result is None:
                            # Soft keyword fallback (conf>=1) — never drop data when LLM is busy
                            cat_id = _fallback_classify(article, all_kws)
                            if cat_id:
                                result = {"me_relevant": True, "category": cat_id,
                                          "sentiment": "neutral", "type": "reporting",
                                          "signal_level": "minor", "signal_score": SIGNAL_VALUE["minor"],
                                          "source_weight": 2,
                                          "tier": "context",
                                          "classified_by": "keyword",
                                          "_kw_fallback": True}
                                kw_fallback += 1
                            else:
                                dropped += 1
                                continue
                    if isinstance(result, dict) and not result.get("_kw_fallback"):
                        llm_answered += 1
                    r, d = _add_classified(pairs, result, article, valid_ids)
                    relevant += r
                    dropped += d
            else:
                for article, result in zip(batch, batch_results):
                    if isinstance(result, dict) and result.get("_refused"):
                        ai_refusals += 1
                        continue
                    llm_answered += 1
                    r, d = _add_classified(pairs, result, article, valid_ids)
                    relevant += r
                    dropped += d

            # Stream progress
            processed = len(pairs) + dropped
            wall = time.time() - start_time
            avg = wall / max(processed, 1)
            eta = avg * (len(articles) - processed)
            stage = {
                "progress": processed,
                "total": len(articles),
                "relevant": relevant,
                "dropped": dropped,
                "refusals": ai_refusals,
                "pre_filtered": pre_filtered,
                "keyword_hints": kw_hinted,
                "wall_seconds": round(wall, 1),
                "avg_per_article": round(avg, 2),
                "eta_seconds": round(eta, 1),
            }
            with open(stage_file, "w", encoding="utf-8") as f:
                json.dump(stage, f, indent=2, ensure_ascii=False)
            pct = processed * 100 // len(articles)
            print(f"  [{processed}/{len(articles)} ({pct}%)] {relevant} relevant, {dropped} dropped | {wall:.0f}s elapsed, ETA {eta:.0f}s")

    # Item 11 support: stamp each article with a definitive outcome so the next fast
    # run can skip it instead of paying the LLM again. When the LLM refused or fell
    # back, the LLM-routed articles stay unmarked and get retried next run.
    _relevant_ids = {id(a) for a, _ in pairs}
    _uncertain_run = ai_refusals > 0 or kw_fallback > 0
    for a in articles:
        if "_outcome" in a:
            continue
        if id(a) in _relevant_ids:
            a["_outcome"] = "relevant"
        elif not _uncertain_run:
            a["_outcome"] = "dropped"

    # Save final
    by_llm = sum(1 for _, c in pairs if c.get("classified_by", "llm") == "llm")
    by_kw = sum(1 for _, c in pairs if c.get("classified_by") == "keyword")
    final_stage = {
        "complete": True,
        "total": len(articles),
        "relevant": relevant,
        "dropped": dropped,
        "refusals": ai_refusals,
        "pre_filtered": pre_filtered,
        "keyword_hints": kw_hinted,
        "llm_classified": by_llm,
        "llm_answered": llm_answered,
        "kw_fallback": kw_fallback,
        "wall_seconds": round(time.time() - start_time, 1),
        "pairs_count": len(pairs),
    }
    with open(stage_file, "w", encoding="utf-8") as f:
        json.dump(final_stage, f, indent=2, ensure_ascii=False)
    print(f"  💾 Staged → staging/classification.json")

    print(f"  Total: {relevant} relevant ({by_llm} LLM + {by_kw} keyword-fallback), "
          f"{dropped} dropped, {ai_refusals} refusals, {pre_filtered} pre-filtered, "
          f"{kw_hinted} keyword hints")
    if ai_refusals > 0:
        pct = ai_refusals / max(len(articles), 1) * 100
        print(f"  🚨 AI content filter: {ai_refusals} articles ({pct:.1f}%)")
    if kw_fallback > 0:
        print(f"  ⚠ {kw_fallback} articles keyword-fallback (LLM unavailable)")
    return pairs, ai_refusals, kw_fallback, llm_answered


def _add_classified(pairs, result, article, valid_ids):
    """Helper: add a classified article to pairs list. Returns (relevant_added, dropped_added)."""
    if result.get("me_relevant"):
        sol = result.get("category") or result.get("solution")
        if sol not in valid_ids:
            sol = _fallback_classify(article, all_kws) or "regional"
            print(f"  ⚠ Unknown category '{result.get('category')}', fallback → '{sol}'")
        pairs.append((article, {
            "solution": sol,
            "sentiment": result.get("sentiment", "neutral"),
            "risk": result.get("risk", 5),
            "type": result.get("type", "reporting"),
            "signal_score": result.get("signal_score", 5),
            "signal_level": result.get("signal_level") if result.get("signal_level") in SIGNAL_LEVELS else "notable",
            "source_weight": result.get("source_weight", 2),
            # Item 13: record who decided, so a keyword-only judgement can never be
            # mistaken for a model judgement (see the keyword fallback above).
            "classified_by": result.get("classified_by", "llm"),
            # What kind of content this is for the reader: a development of the
            # initiative itself, or the war/politics around it. Anything the model did
            # not label counts as context, never as initiative progress.
            "tier": result.get("tier") if result.get("tier") in ("initiative", "context") else "context",
        }))
        return (1, 0)
    else:
        return (0, 1)


# ═══════════════════════════════════════════════════════════════════════
# Keyword fallback classifier
# ═══════════════════════════════════════════════════════════════════════

POSITIVE_WORDS = ["agreed", "signed", "resumed", "reopened", "released", "deal", "progress", "restored"]
NEGATIVE_WORDS = ["killed", "attack", "strike", "bombing", "destroyed", "escalat", "crisis", "failed"]


def _fallback_classify(article, kw_map):
    lower = article["title"].lower()
    scores = {}
    for cat_id, kws in kw_map.items():
        for kw in kws:
            if kw in lower:
                weight = 2 if " " in kw else 1
                scores[cat_id] = scores.get(cat_id, 0) + weight
    if scores:
        max_score = max(scores.values())
        return [k for k, v in scores.items() if v == max_score][0]
    return None


def keyword_classify(articles, kw_map):
    """Fallback keyword classification with default new fields."""
    results = []
    for article in articles:
        cat = _fallback_classify(article, kw_map)
        if cat:
            lower = article["title"].lower()
            pos = sum(1 for w in POSITIVE_WORDS if w in lower)
            neg = sum(1 for w in NEGATIVE_WORDS if w in lower)
            sentiment = "positive" if pos > neg else "negative" if neg > pos else "neutral"
            results.append((article, {
                "solution": cat, "sentiment": sentiment, "risk": 5,
                "type": "reporting", "signal_level": "minor", "signal_score": SIGNAL_VALUE["minor"],
                "source_weight": 2,
                # A keyword match can place an article near a tracker; it cannot say the
                # initiative moved. Never mark keyword output as initiative content.
                "tier": "context", "classified_by": "keyword",
            }))
    return results


# ═══════════════════════════════════════════════════════════════════════
# Phase 1b: Event Clustering
# ═══════════════════════════════════════════════════════════════════════

def _normalize_title(title):
    """Normalize title for clustering comparison."""
    t = title.lower().strip()
    t = re.sub(r'[^\w\s]', ' ', t)
    t = re.sub(r'\s+', ' ', t)
    # Remove common stop words
    stop = {'the', 'a', 'an', 'in', 'on', 'at', 'to', 'for', 'of', 'and', 'or', 'is', 'was', 'are', 'were'}
    words = t.split()
    words = [w for w in words if w not in stop and len(w) > 2]
    return ' '.join(words)


def _title_similarity(t1, t2):
    """Compute token overlap similarity between two normalized titles."""
    set1 = set(t1.split())
    set2 = set(t2.split())
    if not set1 or not set2:
        return 0.0
    intersection = set1 & set2
    union = set1 | set2
    return len(intersection) / len(union)


def _char_ngrams(text, n=3):
    """Character n-grams of a normalized title, whitespace gone. A signal that survives
    rewording: two headlines for one development share the character sequences of their
    key terms even when they share few whole words after the stopword pass."""
    t = re.sub(r"\s+", "", (text or "").lower())
    if len(t) < n:
        return {t} if t else set()
    return {t[i:i + n] for i in range(len(t) - n + 1)}


def _char_ngram_jaccard(a, b, n=3):
    ga, gb = _char_ngrams(a, n), _char_ngrams(b, n)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)


# ── Event resolution (what the clustering below actually uses) ──────────
# The old rule — Jaccard over normalized *titles* at 0.65 (0.55 inside 6 h) — was a
# no-op in practice: on a 266-article / 48-hour fixture it merged nothing at all
# (261 clusters from 266 articles), because different outlets word the same event
# differently. Titles alone also throw away the part that actually overlaps: the
# snippet. These helpers back an IDF-weighted Jaccard over title+snippet.
_STOPWORDS = frozenset("""a an the on at to for of and or is was are were be been being
with without from into over under about as by that this these those it its their his her
they them we our you your not no than then have has had do does did will would can could
should may might must said says say new report reports reported reporting says after
before amid up down out off more most other others between over amid amid today monday
tuesday wednesday thursday friday saturday sunday""".split())


def _event_tokens(text):
    """Lowercase word tokens with light stemming, stopwords and short words gone."""
    t = re.sub(r"[^\w\s]", " ", (text or "").lower())
    out = []
    for w in t.split():
        if len(w) < 3 or w in _STOPWORDS:
            continue
        if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        if len(w) > 5 and w.endswith("ing"):
            w = w[:-3]
        elif len(w) > 4 and w.endswith("ed"):
            w = w[:-2]
        if len(w) > 2:
            out.append(w)
    return out


def _event_entities(raw):
    """Proper-noun-ish tokens (capitalized words, acronyms, numbers) — the strongest
    evidence that two reports describe the same event."""
    out = set()
    for w in re.findall(r"[A-Za-z][A-Za-z'’\-]+|\d[\d,.%]{1,}", raw or ""):
        w = w.strip("'’-")
        if len(w) < 3:
            continue
        if w[0].isupper() or w.isupper() or w[0].isdigit():
            out.add(w.lower())
    return out


def cluster_events(pairs, source_profiles=None, threshold=0.52, time_window_hours=6):
    """Cluster articles describing the same event.
    
    Returns list of clustered events, each with:
      - representative article (highest effective_signal)
      - attestations (other sources reporting same event)
      - cross_attestation_bonus if sources have different leans
    """
    print(f"\U0001f517 Clustering {len(pairs)} articles into events...")
    
    # Group by solution first
    by_solution = {}
    for article, classification in pairs:
        sol = classification.get("solution", "regional")
        by_solution.setdefault(sol, []).append((article, classification))
    
    clustered = {}
    total_clusters = 0
    
    for sol_id, sol_pairs in by_solution.items():
        # Normalize titles
        normalized = []
        for article, classification in sol_pairs:
            norm = _normalize_title(article["title"])
            eff_signal = classification.get("signal_score", 5) * (classification.get("source_weight", 2) / 2)
            normalized.append((article, classification, norm, eff_signal))
        
        if len(normalized) <= 1:
            # Single article = single cluster
            clustered[sol_id] = [_make_cluster(normalized, source_profiles)]
            total_clusters += 1
            continue

        # ── vectors for the IDF-weighted similarity ──
        docs = []
        for article, classification, norm, eff_signal in normalized:
            raw = f"{article['title']} . {article.get('snippet', '')}"
            docs.append({
                "idx": len(docs),
                "toks": set(_event_tokens(raw)),
                "ents": _event_entities(f"{article['title']} {article.get('snippet', '')}"),
                "norm": norm,
                "date": _parse_event_date(article.get("date")),
                "used": False,
            })
        df = collections.Counter()
        for d in docs:
            for w in d["toks"]:
                df[w] += 1
        n_docs = len(docs)
        idf = {w: math.log((n_docs + 1.0) / (v + 1.0)) + 1.0 for w, v in df.items()}
        ent_df = collections.Counter()
        for d in docs:
            for e in d["ents"]:
                ent_df[e] += 1
        # "Israel" in an Israel-focused bucket proves nothing; entities that show up
        # in most of the bucket are excluded from the entity gate.
        common_ents = {e for e, v in ent_df.items() if v > max(2, 0.25 * n_docs)}

        def weight(d):
            return sum(idf.get(w, 1.0) for w in d["toks"])

        def similar(a, b):
            # Syndicated / re-run copy: near-identical titles always merge.
            ta, tb = set(a["norm"].split()), set(b["norm"].split())
            if _title_similarity(a["norm"], b["norm"]) >= 0.8:
                return True
            # Same headline with a kicker/prefix on one side ("Evictions and erasure:
            # How Palestinian life…" vs "How Palestinian life…") — one title's tokens
            # are simply a subset of the other's, which Jaccard punishes.
            small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
            if len(small) >= 4 and small <= big:
                return True
            # W2: a retelling, not a reprint. Two headlines for one development can share few
            # whole words and still share the character sequences of their key terms; the token
            # rule below misses them by design (it is tuned not to merge different stories).
            # Measured on the live archive (2026-12-17, 17913 within-tracker pairs): same-story
            # retellings score 0.47-0.64, different stories 0.10, unrelated pairs p99=0.29 — so
            # PARAPHRASE_SIM sits in the gap. The caller's time window still gates this.
            if _char_ngram_jaccard(a["norm"], b["norm"]) >= PARAPHRASE_SIM:
                return True
            inter = a["toks"] & b["toks"]
            if not inter:
                return False
            wi = sum(idf.get(w, 1.0) for w in inter)
            sim = wi / (weight(a) + weight(b) - wi)
            if not ((a["ents"] & b["ents"]) - common_ents) and sim < 0.7:
                sim *= 0.4          # no shared rare entity → topical overlap only
            eff = threshold - (0.05 if a["date"] and b["date"]
                                and abs((a["date"] - b["date"]).total_seconds()) < time_window_hours * 3600 else 0)
            return sim >= eff

        # Heuristic clustering
        clusters = []
        used = set()

        for i in range(len(normalized)):
            if i in used:
                continue
            cluster = [normalized[i]]
            used.add(i)

            for j in range(i + 1, len(normalized)):
                if j in used:
                    continue

                # Check time proximity
                dt_i, dt_j = docs[i]["date"], docs[j]["date"]
                time_diff = abs((dt_i - dt_j).total_seconds()) / 3600 if dt_i and dt_j else 0

                # Same event, different outlet: IDF-weighted title+snippet overlap
                sim_ok = similar(docs[i], docs[j])

                if sim_ok and time_diff < 48:
                    cluster.append(normalized[j])
                    used.add(j)
            
            if cluster:
                clusters.append(cluster)
        
        # Build clustered events
        clustered_events = []
        for cluster in clusters:
            clustered_events.append(_make_cluster(cluster, source_profiles))
        
        clustered[sol_id] = clustered_events
        total_clusters += len(clustered_events)
    
    # Flatten
    all_clustered = []
    for sol_id, events in clustered.items():
        for event in events:
            event["_solution"] = sol_id
        all_clustered.extend(events)
    
    print(f"  → {total_clusters} clusters from {len(pairs)} articles"
          f" ({max(0, len(pairs) - total_clusters)} merged as the same event)")
    return all_clustered, clustered


def _parse_event_date(value):
    try:
        return datetime.fromisoformat(value)
    except Exception:
        return None


def _make_cluster(cluster_items, source_profiles):
    """Create a clustered event from a group of similar articles.
    
    Picks representative (highest effective_signal), collects attestations,
    checks for cross-attestation bonus.
    """
    # Sort by effective_signal desc
    cluster_items.sort(key=lambda x: x[3], reverse=True)
    rep_article, rep_class, _, rep_eff_signal = cluster_items[0]
    
    # Compute effective_signal for representative
    sig = rep_class.get("signal_score", 5)
    sw = rep_class.get("source_weight", 2)
    effective_signal = sig * (sw / 2)
    
    # Attestations — one per publisher, counted on the normalised name so that
    # "Haaretz" and "Haaretz - Domestic" are not treated as two confirmations.
    attestations = []
    reprints = []
    att_sources = set()
    source_leans = set()
    rep_source = rep_article.get("source", "")
    att_sources.add(_norm_name(rep_source))
    rep_profile = _profile_for(rep_source, source_profiles)
    if rep_profile:
        source_leans.add(rep_profile.get("lean", "unknown"))

    for article, classification, _, eff_signal in cluster_items[1:]:
        src = article.get("source", "")
        if _norm_name(src) not in att_sources:
            att_sources.add(_norm_name(src))
            attestations.append({
                "source": src,
                "link": article.get("link", ""),
                "signal_score": classification.get("signal_score", 5),
                "source_weight": classification.get("source_weight", 2),
            })
        else:
            # Same publisher again (wire copy, a reprint under a new headline). Part of the
            # event, but not a second source — recorded so nothing is silently dropped.
            reprints.append({"source": src, "link": article.get("link", "")})
        src_profile = _profile_for(src, source_profiles)
        if src_profile:
            source_leans.add(src_profile.get("lean", "unknown"))
    
    # Cross-attestation bonus
    has_cross_bonus = len(source_leans) >= 2
    if has_cross_bonus:
        effective_signal += 2
    
    # The classifier's own text, or the headline in the working language.
    text = rep_class.get("text")
    if not text or not isinstance(text, dict):
        # The classifier did not give us text in our languages, so the headline goes in as the
        # working language and the translation stage picks it up like any other text.
        text = _text_map(rep_article["title"])

    return {
        "title": rep_article["title"],
        "text": text,
        "link": rep_article["link"],
        "source": rep_article.get("source", ""),
        "date": rep_article["date"],
        "snippet": rep_article.get("snippet", ""),
        "type": rep_class.get("type", "reporting"),
        "sentiment": rep_class.get("sentiment", "neutral"),
        "signal_score": sig,
        "signal_level": rep_class.get("signal_level") if rep_class.get("signal_level") in SIGNAL_LEVELS else _level_from_score(sig, rep_class.get("tier")),
        "source_weight": sw,
        "effective_signal": round(effective_signal, 1),
        "risk": rep_class.get("risk", 5),
        "tier": rep_class.get("tier") if rep_class.get("tier") in ("initiative", "context") else "context",
        "attestations": attestations,
        "reprints": reprints,
        "cross_attestation_bonus": has_cross_bonus,
        "cluster_size": len(cluster_items),
    }


# ═══════════════════════════════════════════════════════════════════════
# Phase 2: Solution-Level Narrative Generation
# ═══════════════════════════════════════════════════════════════════════

# What the two narrative calls actually did, published in the health report. The point of
# counting is that a silently degraded narrative is invisible: until the calls were split
# and validated, the pipeline believed its own defaults for key events and stopped adding
# milestones, and nothing anywhere said so.
_NARRATIVE_STATS = {"selectCalls": 0, "selectRepaired": 0, "selectDefaulted": 0,
                    "proseCalls": 0, "proseRepaired": 0, "proseFailed": 0,
                    "weeklyDated": 0, "weeklyUndated": 0, "shiftsKept": 0,
                    "keyEventPicks": 0, "keyEventDupes": 0,
                    "milestonesProposed": 0, "milestonesRejected": 0}

_ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_WEEKDAY_WORDS = re.compile(r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday"
                            r"|yesterday|today|tomorrow|last week|this week|next week"
                            r"|weeks ago|days ago)\b", re.I)
_MACHINE_MARK_RE = re.compile(r"\[(initiative|context)\]|signal\s*=\s*\d+|signal\s*=")


def _scrub_marks(text):
    """Remove pipeline annotations a model copied out of its own input.

    Removing the marker alone left "The  plan" (double space) and "خطة 5" (the number that
    belonged to signal=5), so the leftover whitespace and digits go too.
    """
    if not text:
        return ""
    out = _MACHINE_MARK_RE.sub(" ", text)
    out = re.sub(r"\s{2,}", " ", out)
    return out.strip()



def _as_text(value):
    """A published field may be a string or an {en,he,ar} map; read its English."""
    if isinstance(value, dict):
        return str(value.get(WORK_LANG) or "").strip()
    return str(value or "").strip()


def _int_indices(raw, n_events, limit, label, problems):
    """Keep only the numbers this answer was allowed to name."""
    if raw is None:
        problems.append(f"{label} is missing")
        return []
    if not isinstance(raw, list):
        problems.append(f"{label} is not a list")
        return []
    out, seen = [], set()
    for v in raw:
        try:
            i = int(v)
        except (TypeError, ValueError):
            problems.append(f"{label}: {v!r} is not an event number")
            continue
        if not 1 <= i <= n_events:
            problems.append(f"{label}: {i} is outside 1..{n_events}")
            continue
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out[:limit]


def _validate_select(obj, featured):
    """Judge the selection answer against what the pipeline can check.

    Returns (usable_answer, problems). A problem is not cosmetic: each one is an event the
    reader would or would not see, or a milestone that would enter a permanent timeline.
    """
    problems = []
    if not isinstance(obj, dict):
        return {}, ["the selection call returned no JSON object"]
    initiative = {i for i, ev in enumerate(featured, 1)
                  if (ev.get("tier") or "context") == "initiative"}
    ke = _int_indices(obj.get("keyEventIndices"), len(featured), 5, "keyEventIndices", problems)
    ko = _int_indices(obj.get("keyOpinionIndices"), len(featured), 3, "keyOpinionIndices", problems)
    mus = []
    raw_mu = obj.get("milestoneUpdates")
    if raw_mu is None:
        problems.append("milestoneUpdates is missing")
    elif not isinstance(raw_mu, list):
        problems.append("milestoneUpdates is not a list")
    else:
        for m in raw_mu:
            if not isinstance(m, dict):
                problems.append("a milestoneUpdate is not an object")
                continue
            try:
                idx = int(m.get("index"))
            except (TypeError, ValueError):
                problems.append("a milestoneUpdate names no event")
                continue
            if not 1 <= idx <= len(featured):
                problems.append(f"a milestoneUpdate names event {idx}, outside 1..{len(featured)}")
                continue
            if idx not in initiative:
                problems.append(f"milestoneUpdate names event {idx}, which is not an [initiative] event")
                continue
            mus.append({"index": idx, "date": m.get("date"), WORK_LANG: _as_text(m.get(WORK_LANG))})
    extra = [k for k in obj
             if k not in ("keyEventIndices", "keyOpinionIndices", "milestoneUpdates")]
    if extra:
        problems.append("answered with keys that were not asked for: " + ", ".join(sorted(extra)[:6]))
    _NARRATIVE_STATS["milestonesProposed"] += len(mus)
    _NARRATIVE_STATS["milestonesRejected"] += len(raw_mu or []) - len(mus) if isinstance(raw_mu, list) else 0
    return ({"keyEventIndices": ke, "keyOpinionIndices": ko, "milestoneUpdates": mus[:2]},
            problems)


def _validate_prose(obj):
    """Judge the prose answer: length, real dates, well-formed shifts, no pipeline markers."""
    problems = []
    if not isinstance(obj, dict):
        return {}, ["the prose call returned no JSON object"]
    long_term = _as_text(obj.get("longTerm"))
    weekly = _as_text(obj.get("weeklyHighlight"))
    if len(long_term.split()) < 20:
        problems.append("longTerm is missing or under 20 words")
    if len(weekly.split()) < 30:
        problems.append("weeklyHighlight is missing or under 30 words")
    dated = len(_ISO_DATE_RE.findall(weekly))
    if not dated:
        problems.append("weeklyHighlight carries no date written as YYYY-MM-DD"
                        + (" and dates its events by weekday name instead"
                           if _WEEKDAY_WORDS.search(weekly) else ""))
    for field, text in (("longTerm", long_term), ("weeklyHighlight", weekly)):
        if _MACHINE_MARK_RE.search(text):
            problems.append(f"{field} contains a pipeline marker ([initiative], [context] or signal=)")
    shifts = []
    raw_shifts = obj.get("shifts")
    if isinstance(raw_shifts, list):
        for s in raw_shifts:
            if not isinstance(s, dict):
                continue
            desc = s.get("desc")
            en = _as_text(desc)
            # The model writes shifts in every published language (see the answer shape in the
            # narrative prompt), so each language is kept as it came back.
            others = {l: str(desc.get(l) or "").strip() for l in _target_langs()
                      } if isinstance(desc, dict) else {}
            if not en:
                continue
            if len(shifts) >= 3:
                problems.append("more than 3 shifts; the extra ones were dropped")
                break
            shifts.append({
                "desc": _text_map(_scrub_marks(en), {l: _scrub_marks(v) for l, v in others.items()}),
                "type": s.get("type") if s.get("type") in SHIFT_TYPES else "political",
                "direction": s.get("direction") if s.get("direction") in ("positive", "negative") else "negative",
                "date": str(s.get("date") or "")[:10],
            })
    elif raw_shifts is not None:
        problems.append("shifts is not a list")
    return ({"longTerm": _scrub_marks(long_term)[:1800],
             "weeklyHighlight": _scrub_marks(weekly)[:2400],
             "shifts": shifts,
             "_dated": dated}, problems)


def _narrative_pair(cat, stage_line, current_phase, phase_index, phase_count, direction, featured,
                    events_text, prev_long_term, milestones_text, weekly_history_text):
    """Ask for decisions and for prose in separate calls, and validate each answer.

    Measured on 2026-11-30 against the live router, using the published week of every
    tracker: one call asked to write 400 words AND select events AND propose milestones
    returned the requested shape 0 times in 21 attempts (as shipped, with an explicit
    output contract added, and with json_object grammar forced). Each copied whole event
    objects back instead, so keyEventIndices and milestoneUpdates were absent, the
    pipeline used its own defaults for key events, and the milestone timeline stopped
    growing. Asked for decisions alone in a short call: 7 of 7 exact, all 28 event
    numbers valid, 0 milestones on context events. Asked for prose alone: 7 of 7 clean,
    each weekly report naming 4-6 real dates instead of "on Sunday", and the pair took
    9.3 s per tracker against 17 s for the single call.
    """
    select_user = PROMPTS["narrative_select"]["user"].format(
        SOLUTION_NAME=cat["name"], STAGE_LINE=stage_line, CURRENT_PHASE=current_phase,
        PHASE_INDEX=phase_index, PHASE_COUNT=phase_count, DIRECTION=direction,
        EVENTS_TEXT=events_text)
    sel_msgs = [{"role": "system", "content": PROMPTS["narrative_select"]["system"]},
                {"role": "user", "content": select_user}]
    _NARRATIVE_STATS["selectCalls"] += 1
    sel_raw = _llm_chat(sel_msgs, max_tokens=900, timeout=150, json_mode=True)
    sel, sel_problems = _validate_select(sel_raw, featured)
    if sel_problems:
        _NARRATIVE_STATS["selectRepaired"] += 1
        print(f"    ⚠ {cat['name']}: selection answer unusable ({'; '.join(sel_problems[:3])}) — asking once more")
        retry = sel_msgs + [
            {"role": "assistant", "content": json.dumps(sel_raw, ensure_ascii=False)[:1500]},
            {"role": "user", "content": "That answer cannot be used: " + "; ".join(sel_problems)
             + ". Answer again with exactly the keys asked for, and only event numbers from the list."},
        ]
        sel_raw2 = _llm_chat(retry, max_tokens=900, timeout=150, json_mode=True)
        sel2, sel_problems2 = _validate_select(sel_raw2, featured)
        if len(sel2["keyEventIndices"]) > len(sel["keyEventIndices"]):
            sel, sel_problems = sel2, sel_problems2
    if not sel["keyEventIndices"]:
        _NARRATIVE_STATS["selectDefaulted"] += 1
        print(f"    ⚠ {cat['name']}: no usable selection answer — the site will show its own default key events")

    prose_user = PROMPTS["narrative_prose"]["user"].format(
        SOLUTION_NAME=cat["name"], PREV_LONG_TERM=prev_long_term or "None yet (first run).",
        MILESTONES_TEXT=milestones_text, WEEKLY_HISTORY_TEXT=weekly_history_text,
        EVENTS_TEXT=events_text, SHIFT_DESC=_text_shape("sentence"))
    prose_msgs = [{"role": "system", "content": PROMPTS["narrative_prose"]["system"]},
                  {"role": "user", "content": prose_user}]
    _NARRATIVE_STATS["proseCalls"] += 1
    prose_raw = _llm_chat(prose_msgs, max_tokens=2000, timeout=240)
    prose, prose_problems = _validate_prose(prose_raw)
    if prose_problems:
        _NARRATIVE_STATS["proseRepaired"] += 1
        print(f"    ⚠ {cat['name']}: narrative needed a repair ({'; '.join(prose_problems[:3])}) — asking once more")
        retry = prose_msgs + [
            {"role": "assistant", "content": json.dumps(prose_raw, ensure_ascii=False)[:2000]},
            {"role": "user", "content": "That answer cannot be used: " + "; ".join(prose_problems)
             + ". Answer again with exactly the keys asked for, at the lengths asked for."},
        ]
        prose_raw2 = _llm_chat(retry, max_tokens=2000, timeout=240)
        prose2, prose_problems2 = _validate_prose(prose_raw2)
        if len(prose2.get("weeklyHighlight", "").split()) > len(prose.get("weeklyHighlight", "").split()):
            prose, prose_problems = prose2, prose_problems2
    if len(prose.get("weeklyHighlight", "").split()) < 30:
        _NARRATIVE_STATS["proseFailed"] += 1
        print(f"    ⚠ {cat['name']}: no usable narrative from the model — keeping the previous one")
        return None
    if prose["_dated"]:
        _NARRATIVE_STATS["weeklyDated"] += 1
    else:
        _NARRATIVE_STATS["weeklyUndated"] += 1
        print(f"    ⚠ {cat['name']}: the week's report still names no date")
    _NARRATIVE_STATS["shiftsKept"] += len(prose["shifts"])
    out = dict(sel)
    # The rest of the pipeline and the site expect {en, he, ar} here: shipping a bare
    # English string makes the Hebrew page render English prose, and the translation
    # stage silently has nothing to fill in. Measured live on 2026-11-30 — the first run
    # after the prose call asked for English came out with 0 Hebrew narrative fields.
    out["longTerm"] = _text_map(prose["longTerm"])
    out["weeklyHighlight"] = _text_map(prose["weeklyHighlight"])
    out["shifts"] = prose["shifts"]
    return out


def _corpus_wt(corpus):
    """IDF weights and token profiles for a set of events — the archive rule's weighting."""
    docs, df = {}, collections.Counter()
    for e in corpus:
        doc = _ev_doc(e)
        docs[id(e)] = doc
        df.update(doc["toks"])
    n = max(len(corpus), 1)

    def wt(term, _df=df, _n=n):
        return 1.0 / (1.0 + _df[term] / _n)
    return wt, docs


def _doc_of(docs, e):
    return docs.get(id(e)) or _ev_doc(e)


def _distinct_key_events(picked, corpus, threshold=None):
    """Drop a pick that is the same development as a pick already kept.

    Measured on the live week of 2026-11-30: the Gaza tracker's five model picks were five
    outlets' phrasings of one cabinet decision — "Israel OKs initial pilot of international
    force to disarm Hamas in Gaza", "Israel greenlights Gaza stabilization force", "Under
    pressure from U.S., Israel approves Gaza peace force deployment", "Israel approves
    limited International Stabilization Force mission...", "Israel authorises pilot
    deployment of Gaza stabilisation force...". Five copies of one decision on a card reads
    as five developments. Same similarity rule as the archive, same threshold.
    """
    threshold = ARCHIVE_SIM_THRESHOLD if threshold is None else threshold
    if len(picked) < 2:
        return list(picked)
    wt, docs = _corpus_wt(corpus)
    kept = []
    for e in picked:
        doc = _doc_of(docs, e)
        if any(_doc_sim(doc, _doc_of(docs, k), wt) >= threshold for k in kept):
            continue
        kept.append(e)
    return kept


def generate_narratives(clustered_by_solution, cat_map, existing_data, force_narrative=False):
    """Generate per-solution narratives (longTerm, weeklyHighlight, keyEvents, keyOpinions, shifts).
    
    Returns dict {solution_id: narrative_obj}.
    """
    print(f"\U0001f4dc Generating narratives for {len(clustered_by_solution)} solutions...")
    narratives = {}
    
    for sol_id, events in clustered_by_solution.items():
        cat = cat_map.get(sol_id)
        if not cat:
            continue
        
        # Sort by effective_signal desc
        events_sorted = sorted(events, key=lambda e: e.get("effective_signal", 0), reverse=True)
        
        # Get previous narrative + long-term memory
        prev_narrative = None
        prev_long_term = ""
        prev_shifts = []
        prev_milestones = []
        prev_weekly_history = []
        if existing_data:
            for sol in existing_data.get("solutions", []):
                if sol["id"] == sol_id:
                    prev_narrative = sol.get("narrative")
                    if prev_narrative:
                        lt = prev_narrative.get("longTerm", "")
                        prev_long_term = lt if isinstance(lt, str) else lt.get(WORK_LANG, "")
                        prev_shifts = prev_narrative.get("shifts", [])
                        prev_milestones = prev_narrative.get("milestones", [])
                        prev_weekly_history = prev_narrative.get("weeklyHistory", [])
                    break
        
        # Determine current phase
        phase_index = 0
        if existing_data:
            for sol in existing_data.get("solutions", []):
                if sol["id"] == sol_id:
                    phase_index = sol.get("phaseIndex", 0)
                    break
        
        phases = [] if _frame_of(cat) == "facet" else cat.get("phases", [])
        current_phase_raw = phases[phase_index] if (phases and 0 <= phase_index < len(phases)) else (
            "Unknown" if phases else NO_LADDER)
        current_phase = current_phase_raw.get(WORK_LANG, str(current_phase_raw)) if isinstance(current_phase_raw, dict) else current_phase_raw
        # One sentence for one fact. A staged tracker is told which rung it stands on; a facet is
        # told it has none, so the model cannot invent a stage to write about. The legacy
        # CURRENT_PHASE / PHASE_INDEX / PHASE_COUNT placeholders stay filled for the prompt copy of
        # sites written before {STAGE_LINE} existed.
        stage_line = (f"current stage: {current_phase} (index {phase_index} of {len(phases)})"
                      if phases else NO_LADDER)
        
        # The narrative describes the FULL window (7 days on daily runs) —
        # use the top events from it, not just events new since the last run.
        featured = events_sorted[:15]

        # Build numbered events text (code attaches metadata from these indices later)
        events_text = ""
        for i, ev in enumerate(featured, 1):
            att_str = f" (+{len(ev.get('attestations', []))} sources)" if ev.get("attestations") else ""
            snip = (ev.get("snippet") or "").strip()[:140]
            snip_str = f" — {snip}" if snip else ""
            events_text += f"  [{i}] [{ev.get('tier', 'context')}/{ev['type']}] signal={ev['effective_signal']} {ev['title']} ({ev['source']}, {ev.get('date', '')[:10]}){att_str}{snip_str}\n"
        
        # Build long-term memory texts
        milestones_text = "\n".join(
            f"  - {m.get('date', '?')}: {m.get(WORK_LANG, '')}" for m in prev_milestones[-15:]
        ) or "None yet."
        weekly_history_text = "\n".join(
            f"  - {h.get('week', '')}: {h.get(WORK_LANG, '')}" for h in prev_weekly_history[-12:]
        ) or "None yet."
        
        direction = next((s.get("direction", "stable") for s in (existing_data or {}).get("solutions", [])
                          if s["id"] == sol_id), "stable") or "stable"

        result = _narrative_pair(cat, stage_line, current_phase, phase_index, len(phases), direction,
                                 featured, events_text, prev_long_term, milestones_text,
                                 weekly_history_text)

        if result:
            # Attach REAL event metadata from selected indices (no LLM metadata copying)
            def _by_indices(key, default):
                out = []
                for ix in result.get(key) or []:
                    if isinstance(ix, int) and 1 <= ix <= len(featured):
                        out.append(featured[ix - 1])
                return out or default
            reporting = [e for e in featured if e.get("type") in ("reporting", "analysis")]
            opinions = [e for e in featured if e.get("type") == "opinion"]
            picks = _by_indices("keyEventIndices", reporting[:3])
            _NARRATIVE_STATS["keyEventPicks"] += len(picks)
            distinct = _distinct_key_events(picks, featured)
            if len(distinct) < len(picks):
                _NARRATIVE_STATS["keyEventDupes"] += len(picks) - len(distinct)
                print(f"    · {cat['name']}: {len(picks) - len(distinct)} key-event pick(s) "
                      "folded — the same development reported twice")
            if len(distinct) < min(3, len(reporting)):
                # The model's remaining picks may still add distinct developments, so they
                # get a turn before the code's own highest-signal fallback.
                wt, docs = _corpus_wt(featured)
                have = {id(e) for e in distinct}
                for e in picks + reporting:
                    if id(e) in have:
                        continue
                    if all(_doc_sim(_doc_of(docs, e), _doc_of(docs, k), wt) < ARCHIVE_SIM_THRESHOLD
                           for k in distinct):
                        distinct.append(e)
                        have.add(id(e))
                    if len(distinct) >= min(3, len(reporting)):
                        break
            result["keyEvents"] = [
                {"title": _text_map(e["title"]),
                 "link": e.get("link", ""), "source": e.get("source", ""), "date": e.get("date", ""),
                 "type": e.get("type", "reporting"), "signal_score": e.get("signal_score", 5),
                 "signal_level": e.get("signal_level") or _level_from_score(e.get("signal_score", 5), e.get("tier")),
                 "source_weight": e.get("source_weight", 2), "effective_signal": e.get("effective_signal", 5),
                 "attestations": e.get("attestations", [])}
                for e in distinct
            ]
            result["keyOpinions"] = [
                {"quote": _text_map(e["title"]),
                 "link": e.get("link", ""), "source": e.get("source", ""), "date": e.get("date", ""),
                 "type": "opinion", "signal_score": e.get("signal_score", 5),
                 "signal_level": e.get("signal_level") or _level_from_score(e.get("signal_score", 5), e.get("tier")),
                 "source_weight": e.get("source_weight", 2), "effective_signal": e.get("effective_signal", 5)}
                for e in _by_indices("keyOpinionIndices", opinions[:2])
            ]
            result.pop("keyEventIndices", None)
            result.pop("keyOpinionIndices", None)
            
            # Update long-term memory: milestones + rolling weekly history
            milestones, added_ms = _add_milestones(
                prev_milestones, result.pop("milestoneUpdates", []) or [], featured)
            result["milestones"] = milestones[-15:]
            if added_ms:
                print(f"    + {added_ms} milestone(s) added to the timeline")
            
            wh_obj = result.get("weeklyHighlight", {})
            wh_en = wh_obj.get(WORK_LANG, "") if isinstance(wh_obj, dict) else str(wh_obj)
            today = datetime.now(timezone.utc)
            week_key = f"{today.isocalendar()[0]}-W{today.isocalendar()[1]:02d}"
            history = [h for h in prev_weekly_history if h.get("week") != week_key]
            if wh_en.strip():
                history.append({"week": week_key, "date": today.strftime("%Y-%m-%d"),
                    WORK_LANG: wh_en.strip()[:600]})
            history.sort(key=lambda h: (h.get("week") or "", h.get("date") or ""))
            result["weeklyHistory"] = history[-12:]
            
            narratives[sol_id] = result
            print(f"  ✓ {cat['name']}: narrative generated")
        else:
            # Fallback: create minimal narrative (keep long-term memory intact)
            fallback = _fallback_narrative(cat, events_sorted, prev_long_term)
            fallback["milestones"] = prev_milestones
            fallback["weeklyHistory"] = prev_weekly_history
            narratives[sol_id] = fallback
            print(f"  ⚠ {cat['name']}: fallback narrative")
    
    return narratives


def _add_milestones(prev_milestones, updates, featured):
    """Fold this run's milestone proposals into the timeline, index-gated.

    A proposal must name the numbered event it comes from, and that event must be
    initiative-tier. Asking nicely was not enough: judged against each tracker's own
    description, 70% of published milestones were day reports (the Iran-US *peace
    process* timeline led with "Iran fired drones at a US radar in Bahrain for the third
    time in five days"), and tightening the wording alone made the model stop proposing
    milestones at all (2026-11-29, one full daily: 0 additions). A reference the pipeline
    can check is the difference between a rule and a wish.

    Returns (milestones, added).
    """
    fresh, rejected = [], 0
    for mu in updates or []:
        if not isinstance(mu, dict):
            rejected += 1
            continue
        raw_idx = mu.get("index", mu.get("eventIndex", 0))
        try:
            idx = int(raw_idx)
        except (TypeError, ValueError):
            rejected += 1
            continue
        if idx < 1 or idx > len(featured):      # no negative indexing: a missing index
            rejected += 1                        # must not silently pick the last event
            continue
        ev = featured[idx - 1]
        if ev.get("tier") != "initiative":
            rejected += 1
            continue
        en = str(mu.get(WORK_LANG) or "").strip() or (ev.get("title") or "").strip()
        if not en:
            rejected += 1
            continue
        date = str(mu.get("date") or "")[:10] or (ev.get("date") or "")[:10]
        fresh.append({"date": date, WORK_LANG: en[:300]})
    if rejected:
        print(f"    \u26d4 {rejected} milestone proposal(s) discarded: no valid "
              "[initiative] event behind them")
    merged = _dedupe_milestones(list(prev_milestones) + fresh)
    return merged, len(merged) - len(_dedupe_milestones(list(prev_milestones)))


def _milestone_doc(m):
    """Token/entity profile of a milestone line, for the archive similarity rule."""
    blob = (m.get(WORK_LANG) or "").strip()
    # "Israel's security cabinet" and "Israel approved" name the same actor; as tokens
    # they share nothing, which hid a real duplicate in the Gaza timeline.
    ents = {re.sub(r"['’]s$|['’]$", "", e) for e in _event_entities(blob)}
    return {"toks": set(_event_tokens(blob)), "ents": ents, "wide": set(_event_tokens(blob)),
            "norm": _normalize_title(blob)}


MILESTONE_WINDOW_HOURS = 36      # a re-proposal arrives the next run, a day later
MILESTONE_SIM_THRESHOLD = 0.20   # words decide how much, entities decide whether at all
MILESTONE_SHARED_ENTITIES = 3    # measured: see _dedupe_milestones


def _dedupe_milestones(milestones):
    """One entry per turning point, oldest first.

    The model is asked for 0-2 milestone updates per run and it re-proposes the same
    turning point in near-identical words a day later, so the 15-item cap filled up with
    duplicates ("Iran fired drones at a US radar in Bahrain for the third time in five
    days." appeared twice) and pushed real history out of the memory that feeds the
    narrative prompt. Deduping here also cleans up memory written before the rule existed.

    Two rules, because one is not enough. The title rule catches verbatim repeats. The
    paraphrase rule ("Israel bombed a Hezbollah underground missile site in the Bekaa
    Valley" / "Israel struck a Hezbollah stronghold in the Bekaa Valley", same day) needs
    the archive similarity rule — but with a gate on how many actors the two lines have in
    common, inside a short window.

    Measured on the live timelines on 2026-11-30, after two runs both proposed the Gaza
    stabilisation-force decision a day apart:
      fold  "Israel's security cabinet approved a pilot deployment of the International
            Stabilization Force" / "Israel approved the initial pilot deployment of the
            International Stabilization Force to disarm Hamas" — 0.269 on words, sharing
            israel, international, stabilization, force (4 entities).
      keep  "Saudi Arabia and Syria signed a defense cooperation agreement" / "The Turkish
            Parliament approved the joint defense pact with Saudi Arabia and Pakistan" —
            0.204 on words, sharing only saudi, arabia (2 entities): the two agreements
            have different parties, so they are two turning points.
    A single shared entity used to be enough, which is why the threshold had to sit at
    0.35 — and at 0.35 the real duplicate (0.269) survived. Words alone are not enough
    either: without the entity gate the Kazakhstan and Saudi agreements score 0.63. Keep
    both gates and judge any change with tools/check-archive-dedupe.py.
    """
    docs = {id(m): _milestone_doc(m) for m in milestones}
    df = collections.Counter()
    for d in docs.values():
        df.update(d["toks"])
    n = max(len(docs), 1)

    def wt(term):
        return 1.0 / (1.0 + df[term] / n)

    kept = []
    for m in sorted(milestones, key=lambda x: (x.get("date") or "", x.get(WORK_LANG) or "")):
        en = (m.get(WORK_LANG) or "").strip()
        if not en:
            continue
        doc = docs[id(m)]
        dup = False
        for k, kdoc in kept:
            if _title_similarity(doc["norm"], _normalize_title(k[WORK_LANG])) >= 0.62:
                dup = True
                break
            if _hours_between(m.get("date"), k.get("date")) > MILESTONE_WINDOW_HOURS:
                continue
            if len(doc["ents"] & kdoc["ents"]) < MILESTONE_SHARED_ENTITIES:
                continue
            if _doc_sim(doc, kdoc, wt) >= MILESTONE_SIM_THRESHOLD:
                dup = True
                break
        if not dup:
            kept.append((dict(m), doc))
    return [k for k, _ in kept]


def _localize_memory(solutions, budget_s=240):
    """Give milestones and weekly history a line in each language the site publishes.

    This memory used to be pipeline-internal (English only, dropped from the publish
    view). It is shown to readers now, and a page whose timeline is written in a language its
    reader never chose is not a timeline.

    Bounded by wall-clock budget: a tracker carries up to 15 milestones and 12 weekly
    reviews, some 600 characters long, and one fast service has a 15 minute timeout.
    Newest entries go first, and anything left over is picked up by the next run
    (the same text is only ever translated once — the cache is keyed by language+text).
    """
    todo = []
    for sol in solutions:
        nar = sol.get("narrative") or {}
        items = sorted(list(nar.get("milestones") or []) + list(nar.get("weeklyHistory") or []),
                       key=lambda it: (it.get("date") or it.get("week") or ""), reverse=True)
        for item in items:
            en = (item.get(WORK_LANG) or "").strip() if isinstance(item, dict) else ""
            if en and not _translated_into(item):
                todo.append(en)
    todo = list(dict.fromkeys(todo))
    if not todo:
        return
    started = time.time()
    done = skipped = 0
    for chunk in (todo[i:i + 10] for i in range(0, len(todo), 10)):
        if done and time.time() - started > budget_s:
            print(f"  ⏳ Memory translation budget reached — {len(todo) - done} entries continue next run")
            break
        try:
            translated = _batch_translate_langs(chunk)
        except Exception as e:
            print(f"  ⚠ Could not translate long-term memory: {e}")
            break
        if not translated:
            skipped += len(chunk)
            continue
        for sol in solutions:
            nar = sol.get("narrative") or {}
            for item in list(nar.get("milestones") or []) + list(nar.get("weeklyHistory") or []):
                if not isinstance(item, dict) or _translated_into(item):
                    continue
                hit = translated.get((item.get(WORK_LANG) or "").strip())
                if hit and _fill_text(item, hit):
                    done += 1
    if skipped:
        print(f"  ⚠ {skipped} memory entries untranslated this run (model returned nothing) — retrying next run")
    if done:
        print(f"  🌐 Long-term memory localised: {done} milestone/week entries ({time.time() - started:.0f}s)")


def _memory_view(items, keys, limit):
    out = []
    for it in (items or [])[:limit]:
        if not isinstance(it, dict):
            continue
        row = {k: (it.get(k) or "") for k in keys}
        if not any(row.get(k) for k in _text_fields()):
            continue
        for k in _text_fields():
            if k in row:
                row[k] = str(row[k])[:600]
        out.append(row)
    return out


def _memory_by_solution(data):
    """Reader-facing long-term memory, newest first, for the per-solution archive."""
    out = {}
    for sol in data.get("solutions", []):
        nar = sol.get("narrative") or {}
        ms = sorted([m for m in (nar.get("milestones") or []) if isinstance(m, dict)],
                    key=lambda m: m.get("date") or "", reverse=True)
        wh = sorted([h for h in (nar.get("weeklyHistory") or []) if isinstance(h, dict)],
                    key=lambda h: (h.get("week") or "", h.get("date") or ""), reverse=True)
        out[sol["id"]] = {
            "milestones": _memory_view(_dedupe_milestones(ms), ("date",) + _text_fields(), 15),
            "weeklyHistory": _memory_view(wh, ("week", "date") + _text_fields(), 12),
        }
    return out


def _fallback_narrative(cat, events, prev_long_term):
    """Create minimal narrative when LLM fails."""
    top_event = events[0] if events else None
    reporting = [e for e in events if e.get("type") == "reporting"][:3]
    opinions = [e for e in events if e.get("type") == "opinion"][:2]
    
    lt = prev_long_term or f"The {cat['name']} process continues to evolve."

    return {
        "longTerm": _text_map(lt),
        "weeklyHighlight": _text_map(top_event["title"] if top_event else ""),
        "keyEvents": [
            {
                "title": _text_map(e["title"]),
                "link": e["link"], "source": e["source"], "date": e["date"],
                "type": e["type"], "signal_score": e["signal_score"],
                "signal_level": e.get("signal_level") or _level_from_score(e.get("signal_score"), e.get("tier")),
                "source_weight": e["source_weight"],
                "effective_signal": e["effective_signal"],
                "attestations": e.get("attestations", []),
            }
            for e in reporting
        ],
        "keyOpinions": [
            {
                "quote": _text_map(e["title"]),
                "link": e["link"], "source": e["source"], "date": e["date"],
                "type": "opinion", "signal_score": e["signal_score"],
                "signal_level": e.get("signal_level") or _level_from_score(e.get("signal_score"), e.get("tier")),
                "source_weight": e["source_weight"],
                "effective_signal": e["effective_signal"],
            }
            for e in opinions
        ],
        "shifts": [],
    }


# ═══════════════════════════════════════════════════════════════════════
# Phase 3: Shift Detection
# ═══════════════════════════════════════════════════════════════════════

def detect_shifts(current_solutions, previous_solutions):
    """Detect narrative shifts by comparing current vs previous data."""
    shifts = []
    now = datetime.now(timezone.utc).isoformat()
    
    prev_map = {s["id"]: s for s in previous_solutions}
    
    for cur in current_solutions:
        prev = prev_map.get(cur["id"])
        if not prev:
            continue
        
        # Phase changed — write natively in each language (no translation step)
        def _phase_text(phases, idx):
            """One rung of a tracker's ladder, in the site's languages. A ladder rung that names
            itself only in one language falls back to the working language, never to nothing."""
            raw = phases[idx] if idx < len(phases) else "?"
            if isinstance(raw, dict):
                return {WORK_LANG: raw.get(WORK_LANG, "?"),
                        **{l: raw.get(l, raw.get(WORK_LANG, "?")) for l in _target_langs()}}
            return _text_map(str(raw), {l: str(raw) for l in _target_langs()})
        # A facet has no rung to move between, and comparing them would raise on None: both
        # integers have to exist before a stage change can be reported at all.
        if (isinstance(cur.get("phaseIndex"), int) and isinstance(prev.get("phaseIndex"), int)
                and cur.get("phaseIndex") != prev.get("phaseIndex")):
            cp = _phase_text(cur["phases"], cur["phaseIndex"])
            pp = _phase_text(prev["phases"], prev["phaseIndex"])
            shift_desc = _connect("phase_change", pp, cp)
            shifts.append({
                "solutionId": cur["id"],
                # Structured fields: the UI renders this as a phase chip in its own
                # words. `desc` stays only so a browser holding an older app.js still
                # shows something - new frontends must not print it, a log sentence
                # translated into Hebrew is not editorial content.
                "type": "phase",
                "fromPhaseIndex": prev.get("phaseIndex"),
                "toPhaseIndex": cur.get("phaseIndex"),
                "phaseCount": len(cur.get("phases") or []),
                "from": pp,
                "to": cp,
                "desc": shift_desc,
                "direction": "positive" if cur["phaseIndex"] > prev["phaseIndex"] else "negative",
                "date": now,
            })
        
        # Direction flipped
        if cur.get("direction") != prev.get("direction"):
            dir_words = _ui_words("direction_words")
            if cur["direction"] == "advancing" and prev["direction"] in ("stalling", "stable"):
                p, c = dir_words[prev["direction"]], dir_words["advancing"]
                shifts.append({
                    "solutionId": cur["id"],
                    "desc": _connect("direction_improved", p, c),
                    "direction": "positive",
                    "date": now,
                })
            elif cur["direction"] == "stalling" and prev["direction"] in ("advancing", "stable"):
                p, c = dir_words[prev["direction"]], dir_words["stalling"]
                shifts.append({
                    "solutionId": cur["id"],
                    "desc": _connect("direction_worsened", p, c),
                    "direction": "negative",
                    "date": now,
                })
        
        # The biggest developments of the window, by level rather than by an unused
        # numeric band. "major" is the rubric the classifier now answers with; the >= 9
        # test is kept so rows written before the levels can still be recognised.
        for ev in cur.get("narrative", {}).get("keyEvents", []):
            if ev.get("signal_level") == "major" or ev.get("signal_score", 0) >= 9:
                # Check if this event was in previous data
                prev_titles = set()
                for e in prev.get("events", []):
                    t = e.get("text", "")
                    prev_titles.add(t[WORK_LANG] if isinstance(t, dict) else t)
                ev_title = ev.get("title", "")
                if isinstance(ev_title, dict):
                    ev_title = ev_title.get(WORK_LANG, "")
                if ev_title not in prev_titles:
                    ev_title_full = ev.get("title", {})
                    if isinstance(ev_title_full, str):
                        ev_title_full = _text_map(ev_title_full)
                    base = ev_title_full.get(WORK_LANG) or ev_title
                    shifts.append({
                        "solutionId": cur["id"],
                        # A title that arrived with only some languages filled falls back to the
                        # working language for the rest, so no published language is ever blank.
                        "desc": {WORK_LANG: base,
                                 **{l: (ev_title_full.get(l) or base) for l in _target_langs()}},
                        "direction": "negative" if ev.get("sentiment") == "negative" else "positive",
                        "date": ev.get("date", now),
                    })
    
    return shifts


# ═══════════════════════════════════════════════════════════════════════
# Utility Functions
# ═══════════════════════════════════════════════════════════════════════

def parse_date(date_str):
    try:
        return datetime.fromisoformat(date_str)
    except (ValueError, TypeError):
        try:
            return parsedate_to_datetime(date_str)
        except Exception:
            return datetime.now(timezone.utc)


def compute_direction(events):
    """Direction of a tracker, from the developments of the initiative itself.

    It used to be a sentiment count over every row in the bucket, and 75% of those rows
    were negative war reporting - so all seven trackers read "stalling" on every run and
    the momentum banner said the same thing whatever happened in the news.
    """
    if not events:
        return "stable"
    initiative = [e for e in events if e.get("tier") == "initiative"]
    trust_initiative = len(initiative) >= 3
    pool = initiative if trust_initiative else events
    pos = neg = 0.0
    for e in pool:
        weight = e.get("effective_signal") or e.get("signal_score") or 5
        if e.get("sentiment") == "positive":
            pos += weight
        elif e.get("sentiment") == "negative":
            neg += weight
    if pos + neg == 0:
        return "stable"
    ratio = pos / (pos + neg)
    # Wider dead zone when we are judging war coverage instead of the initiative.
    hi, lo = (0.62, 0.38) if trust_initiative else (0.70, 0.30)
    if ratio > hi:
        return "advancing"
    if ratio < lo:
        return "stalling"
    return "stable"


def _evidence_confidence(events):
    """How much the tracker's own evidence supports its story.

    This used to be `len(events) > 5`, which returned "high" for all seven trackers -
    including one whose six events were five-and-a-half off topic. Volume is not
    evidence: how many outlets confirm the developments, how many distinct outlets there
    are, and how much of the bucket is the initiative itself all matter more.
    """
    if not events:
        return "low"
    n = len(events)
    att = sum(1 for e in events if e.get("attestations"))
    sources = {e.get("source") for e in events if e.get("source")}
    initiative = sum(1 for e in events if e.get("tier") == "initiative")
    score = 0
    score += 2 if n >= 10 else (1 if n >= 4 else 0)
    score += 2 if len(sources) >= 5 else (1 if len(sources) >= 3 else 0)
    score += 2 if att and att / n >= 0.15 else (1 if att else 0)
    score += 2 if initiative / n >= 0.30 else (1 if initiative else 0)
    return "high" if score >= 6 else "medium" if score >= 3 else "low"


def _source_mix(events, top_n=5, lean_n=6):
    """Who actually stands behind a tracker's evidence (roadmap item 20).

    The card spoke with one anonymous voice: attestation was computed per event and shown
    as a small +N, while the thing a reader actually needs is the aggregate — how many
    distinct publishers a tracker's story rests on, how many of its developments a second
    publisher confirmed, how much of it is one outlet talking to itself, and what lean
    that evidence comes from. Twelve events from one outlet are not twelve reports.

    Counted over the whole archive of the solution (primary publisher plus attestations,
    de-duplicated by normalised name — `reprints` are the same publisher again and are
    not counted as a second voice).
    """
    counts = {}
    leans = {}
    attested = 0
    reported = 0
    for ev in events or []:
        publishers = []
        primary = (ev.get("source") or "").strip()
        if primary:
            publishers.append(primary)
        for att in ev.get("attestations") or []:
            name = (att.get("source") or "").strip()
            if name:
                publishers.append(name)
        seen = set()
        for name in publishers:
            n = _norm_name(name)
            if not n or n in seen:
                continue
            seen.add(n)
            counts[name] = counts.get(name, 0) + 1
            lean = ((_profile_for(name) or {}).get("lean")) or "unclassified"
            leans[lean] = leans.get(lean, 0) + 1
        if publishers:
            reported += 1
        if ev.get("attestations"):
            attested += 1
    if not counts:
        return None
    top = sorted(counts.items(), key=lambda kv: (-kv[1], _norm_name(kv[0])))[:top_n]
    biggest = top[0][1] if top else 0
    return {
        "publishers": len(counts),
        "reported": reported,
        "attested": attested,
        "topShare": int(round(100.0 * biggest / reported)) if reported else 0,
        "top": [{"name": n, "n": c} for n, c in top],
        "leans": sorted(({"lean": k, "n": v} for k, v in leans.items()),
                         key=lambda d: (-d["n"], d["lean"]))[:lean_n],
    }


def _developments_metric(events):
    return {"label": dict(_ui_words("developments_label")), "value": str(len(events))}


def _resolve_model():
    """Pick a model: AI_MODEL if set, else whatever this server reports, else say so plainly.

    Baking one person's model name into the code made the repository unusable anywhere else and
    failed silently when that model was not served.
    """
    global AI_MODEL
    if AI_MODEL:
        return AI_MODEL
    try:
        req = Request(f"{LLAMA_CPP_URL}/v1/models")
        if LLAMA_API_KEY:
            req.add_header("Authorization", f"Bearer {LLAMA_API_KEY}")
        with urlopen(req, timeout=20) as f:
            served = json.loads(f.read().decode())
        ids = [m.get("id") for m in served.get("data", []) if m.get("id")]
        if ids:
            AI_MODEL = ids[0]
            print(f"  🤖 AI_MODEL is not set — using the model this server reports: {AI_MODEL}")
            return AI_MODEL
    except Exception as e:
        print(f"  ⚠ could not list models from {LLAMA_CPP_URL}/v1/models: {e}")
    raise SystemExit(
        "No model configured. Set AI_MODEL in .env to a model your server serves, or point "
        "LLAMA_CPP_URL at a server that answers /v1/models.")


# Whether this endpoint knows `chat_template_kwargs`: llama.cpp and vLLM do, a strict OpenAI-shaped
# one has never heard of it and says so with a 400 naming the key. Decided by that answer rather
# than by a guess about the URL, and remembered for the rest of the run.
_TEMPLATE_KWARGS_OK = True


def _post_llm(body, timeout=180, retries=3, backoff=30):
    """POST to the AI endpoint with retry + backoff, and two rules for an endpoint that is not the
    llama.cpp server this engine grew up beside.

    The server is single-slot and shared with other clients (agent sessions); a busy server returns
    503 or refuses connections, and that is what the waiting is for.

    * `chat_template_kwargs` is a llama.cpp (and vLLM) extension, not part of the OpenAI schema. A
      strict endpoint refuses the whole request over a key it does not know: HTTP 400 "Unsupported
      parameter" / "Additional properties are not allowed". Before this was handled that sentence
      cost 30 s + 60 s of backoff per call, about 2.5 minutes per ask and some 25 minutes of a daily
      run, after which the run went on to publish a payload with no prose. So the field is sent only
      until the endpoint objects to it *by name*, and that answer is remembered.
    * A 4xx other than 429 is a decision about the request, not a busy server: wrong key, a model
      this endpoint does not serve, a body it will not take. Waiting fixes none of those, so it is
      reported once with what the endpoint actually said, and never retried.

    Returns parsed response dict or None.
    """
    global _TEMPLATE_KWARGS_OK
    _resolve_model()
    headers = {"Content-Type": "application/json"}
    if LLAMA_API_KEY:
        headers["Authorization"] = f"Bearer {LLAMA_API_KEY}"
    last_err = None
    attempt = 0
    while attempt < retries:
        sent = dict(body)
        if not _TEMPLATE_KWARGS_OK:
            sent.pop("chat_template_kwargs", None)
        try:
            req = Request(f"{LLAMA_CPP_URL}/v1/chat/completions", data=json.dumps(sent).encode(), headers=headers)
            with urlopen(req, timeout=timeout) as f:
                return json.loads(f.read().decode())
        except HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace").strip()[:300]
            except Exception:
                pass
            if e.code == 400 and "chat_template_kwargs" in sent and "chat_template_kwargs" in detail:
                _TEMPLATE_KWARGS_OK = False
                print("  \u21bb this endpoint does not know chat_template_kwargs (a llama.cpp "
                      "extension) \u2014 asking again without it, and for the rest of this run")
                continue                        # the same request, minus one key, no waiting
            if 400 <= e.code < 500 and e.code != 429:
                print(f"  \u274c the endpoint refused the request: HTTP {e.code} {detail or e.reason}")
                print("     Not retried: a 4xx answers about the request \u2014 a wrong key, a model "
                      "this endpoint does not serve, or a body it will not take.")
                return None
            last_err = f"HTTP {e.code} {detail or e.reason}"
        except Exception as e:
            last_err = str(e)
        attempt += 1
        if attempt < retries:
            wait = backoff * attempt
            print(f"  \u23f3 LLM busy/unreachable ({last_err}) \u2014 retry {attempt}/{retries - 1} in {wait}s")
            time.sleep(wait)
    print(f"  AI unavailable: {last_err}")
    return None


def _script_class():
    """A regex character class over the scripts of the languages this site publishes, e.g.
    [\u0590-\u05FF\u0600-\u06FF] built from the characters themselves. Empty brackets when the site
    publishes a language whose script the engine does not know — the repairs that need to recognise
    a script then stand down rather than guess at one."""
    return "[" + "".join(f"{chr(ord(lo))}-{chr(ord(hi))}"
                         for lo, hi in filter(None, (_script_range(l) for l in _langs()))) + "]"


def _repair_json(raw):
    """Fix a common model bug: an unescaped double quote used as an abbreviation mark inside a
    non-Latin string, e.g. צה"ל (IDF). A quote sitting between two characters of a script this site
    publishes is an apostrophe, not the end of a string. Which scripts count comes from the site's
    own language list, so a clone publishing Cyrillic gets its abbreviation marks repaired and a
    site publishing only Latin scripts has its text left alone."""
    cls = _script_class()
    if cls == "[]":
        return raw
    import re
    pat = re.compile("([%s])\"([%s])" % (cls[1:-1], cls[1:-1]))
    out = raw
    for _ in range(3):
        new = pat.sub(lambda m: m.group(1) + '\\' + '"' + m.group(2), out)
        if new == out:
            break
        out = new
    return out


def _safe_json(raw):
    """Parse a JSON object/array from LLM output, with targeted repair.
    Returns parsed value or None."""
    raw = raw.strip()
    if raw.startswith("```"):
        lines = raw.split("\n")
        raw = "\n".join(lines[1:-1]).strip() if len(lines) > 2 else "".join(lines[1:]).strip()
    candidates = [raw]
    first, last = raw.find("{"), raw.rfind("}")
    if first != -1 and last > first:
        candidates.append(raw[first:last+1])
    fb, fl = raw.find("["), raw.rfind("]")
    if fb != -1 and fl > fb:
        candidates.append(raw[fb:fl+1])
    for c in candidates:
        try:
            return json.loads(c)
        except json.JSONDecodeError:
            pass
        try:
            return json.loads(_repair_json(c))
        except json.JSONDecodeError:
            continue
    return None


def _llm_chat(messages, max_tokens=4000, temperature=0.0, timeout=180, raw_text=False,
              json_mode=False):
    # Classifying, clustering, phases, narratives and translation are loops of calls like this one, and
    # each can hold a stage for many minutes. The heartbeat has to survive that, so the loop that takes the
    # time pulses it — rate-limited, so a 700-item pass cannot rewrite the lock per item.
    _pulse_if_due()
    body = {
        "model": AI_MODEL, "messages": messages,
        "max_tokens": max_tokens, "temperature": temperature,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    if json_mode:
        # Grammar-level enforcement only. It buys valid syntax; it does not buy the
        # requested shape — measured on the narrative call, forcing json_object changed
        # nothing about which keys came back.
        body["response_format"] = {"type": "json_object"}
    response = _post_llm(body, timeout=timeout)
    if response is None:
        return None
    
    result_text = response.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
    if result_text.startswith("```"):
        lines = result_text.split("\n")
        result_text = "\n".join(lines[1:-1]).strip() if len(lines) > 2 else "".join(lines[1:]).strip()
    
    if raw_text:
        return result_text
    
    parsed = _safe_json(result_text)
    if parsed is not None:
        return parsed
    # Debug: preserve raw response on parse failure
    try:
        os.makedirs(STAGING_DIR, exist_ok=True)
        dbg = os.path.join(STAGING_DIR, f"llm_raw_{int(time.time())}.txt")
        with open(dbg, "w", encoding="utf-8") as f:
            f.write(result_text)
        print(f"  ⚠ LLM JSON parse failed — raw response saved to {dbg}")
    except Exception:
        pass
    return None


# ─── Translation helpers ─────────────────────────────────────────────
# Translation is the slow stage of a run: 27 texts took 102 s of a 129 s fast run
# (~3.8 s each) because fast mode re-sees events it has already translated. The
# cache therefore lives on disk between runs.
TRANSLATION_CACHE_FILE = os.path.join(_STATE_DIR, "translation-cache.json")
TRANSLATION_CACHE_MAX = 8000          # entries; oldest dropped first
_translation_cache = {}


def _tcache_key(lang, text):
    return f"{lang}:{hashlib.sha1((text or '').encode('utf-8')).hexdigest()[:16]}"


# What the cached translation of a line depends on, reduced to a hash.
#
# A cache entry is a decision: "this English line becomes this Hebrew line, under the rules in force when we
# asked". Nothing in the published payload carries a translation's *input*, so an entry cannot be re-derived
# from what the site publishes — the only way to know later whether a stored answer still reflects what the
# site asks is to record the asking. So an entry carries a fingerprint of the ask that produced it.
#
# Recording is not the same as acting on. Rewording one sentence of a translation prompt must not silently
# re-word a whole site: that is a larger editorial change than the one the operator asked for, and it costs an
# hour of model time. So a mismatched entry is kept, counted and reported, and the operator decides.
def _translation_config_fingerprint(lang):
    prom = dict((PROMPTS or {}).get("translation") or {})
    parts = {
        "system": prom.get("system"),
        "user": prom.get("user"),
        "rules": prom.get("rules") or [],
        "glossary": prom.get(lang + "_glossary") or {},
        "contract": TRANSLATION_CONTRACT,
        # the word lists that outlive any single prompt: what this site forbids, and with what
        "calque_repairs": (load_vocabulary().get("calque_repairs") or {}).get(lang) or [],
    }
    blob = json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]


# Counted at cache load and published in health.json. `stale` is a count of decisions made under an ask this
# site no longer has; `unlabelled` is decisions written before entries carried a label at all — which is every
# entry in every cache written before this change, and reporting them as unknown beats claiming they were made
# under today's rules.
TRANSLATION_CFG = {"fingerprints": {}, "stale": 0, "unlabelled": 0, "entries": 0}


def _cache_entry(text, lang):
    fp = TRANSLATION_CFG["fingerprints"].get(lang) or _translation_config_fingerprint(lang)
    return {"t": text, "c": fp}


def _cache_text(entry):
    """The answer stored under a key, whether the entry is labelled or a legacy bare string."""
    if isinstance(entry, str):
        return entry or None
    if isinstance(entry, dict):
        t = entry.get("t")
        return t if isinstance(t, str) and t else None
    return None


def _ensure_prompts():
    """The ask must be in memory before it can be fingerprinted.

    `--translations` answers about the cache before a run has loaded prompts.json, and fingerprinting an
    empty PROMPTS would label every entry as made under no rules at all.
    """
    global PROMPTS
    if PROMPTS is None:
        PROMPTS = load_prompts()


def _translation_cfg_survey():
    _ensure_prompts()
    langs = set(_target_langs())
    for k in _translation_cache:
        langs.add(k.split(":", 1)[0])
    for lang in langs:
        TRANSLATION_CFG["fingerprints"][lang] = _translation_config_fingerprint(lang)
    stale = unlabelled = 0
    for k, v in _translation_cache.items():
        if isinstance(v, str):
            unlabelled += 1
        elif v.get("c") != TRANSLATION_CFG["fingerprints"].get(k.split(":", 1)[0]):
            stale += 1
    TRANSLATION_CFG["stale"], TRANSLATION_CFG["unlabelled"] = stale, unlabelled
    TRANSLATION_CFG["entries"] = len(_translation_cache)


def _load_translation_cache():
    global _translation_cache
    try:
        with open(TRANSLATION_CACHE_FILE, encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            _translation_cache = {k: v for k, v in loaded.items()
                                  if isinstance(k, str) and ((isinstance(v, str) and v)
                                                             or isinstance(v, dict))}
            # A cached translation is a decision this site made in the past. If the site later
            # decides a word is wrong, the cache must not serve the old answer forever: entries
            # carrying a forbidden term are dropped and retranslated, so vocabulary.json governs
            # accumulated state and not only fresh output.
            # Deliberately driven by calque_repairs — terms that have a known better word — and not
            # by the prose bans in translation.rules. A ban with no replacement would evict,
            # retranslate into the same word, and evict again on every run forever.
            forbidden = [src for pairs in load_vocabulary()["calque_repairs"].values()
                         for src, _to in pairs]
            if forbidden:
                stale = [k for k, v in _translation_cache.items()
                         if any(w in (_cache_text(v) or "") for w in forbidden)]
                for k in stale:
                    del _translation_cache[k]
                if stale:
                    print(f"  ⚠ Translation cache: {len(stale)} "
                          f"{'entry' if len(stale) == 1 else 'entries'} dropped for carrying a term "
                          "this site forbids — retranslating")
            _translation_cfg_survey()
            extra = ""
            if TRANSLATION_CFG["stale"]:
                extra += (", %d made under a translation ask this site no longer has "
                          "(--translations --stale-config re-asks them)" % TRANSLATION_CFG["stale"])
            if TRANSLATION_CFG["unlabelled"]:
                extra += (", %d written before decisions were labelled, so made under unknown rules"
                          % TRANSLATION_CFG["unlabelled"])
            print(f"♻️ Translation cache: {len(_translation_cache)} entries loaded{extra}")
    except FileNotFoundError:
        pass
    except Exception as e:
        print(f"  ⚠ Translation cache unreadable ({e}) — starting empty")
        _translation_cache = {}


def _save_translation_cache():
    try:
        os.makedirs(_STATE_DIR, exist_ok=True)
        if len(_translation_cache) > TRANSLATION_CACHE_MAX:
            keep = list(_translation_cache.items())[-TRANSLATION_CACHE_MAX:]
            _translation_cache.clear()
            _translation_cache.update(keep)
        tmp = TRANSLATION_CACHE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_translation_cache, f, ensure_ascii=False)
        os.replace(tmp, TRANSLATION_CACHE_FILE)
    except Exception as e:
        print(f"  ⚠ Could not save translation cache: {e}")


def drop_translations(term=None, lang=None, stale_config=False, unlabelled=False,
                    apply_changes=False, out_json=None):
    """Forget the cached decisions matching a term, or a superseded translation ask.

    Emptying the cache is not how a site changes its vocabulary: re-asking every sentence changes wording
    nobody complained about. So the unit of repair is the term, and asking without `--drop` answers how
    many entries a term would touch before anything is removed — which is also how an operator sees, in
    advance, which published lines a new term list is about to change.

    `--unlabelled` selects the decisions that predate labelling altogether. Measured on the live deployment the
    day the label was introduced: 4486 cached decisions, 4448 of them written before any of them knew what rules
    made them — and there was no way to name those entries, let alone remove them, because `--stale-config` asks
    for decisions whose recorded rules no longer match, which a decision with no recorded rules can never
    satisfy. Unknown provenance is neither current nor superseded, so it gets its own selection.
    """
    _load_translation_cache()
    fps = ", ".join("%s=%s" % (l, TRANSLATION_CFG["fingerprints"][l])
                    for l in sorted(TRANSLATION_CFG["fingerprints"]))

    def _write_report(doomed_list, dropped=0):
        """The same answer as one object. A question that answered only in prose left a settings page
        with nothing to read, and `pt translations --json` with an empty stdout."""
        if not out_json:
            return
        report = {"engine": SCRIPT_VERSION, "translationContract": TRANSLATION_CONTRACT,
                  "entries": TRANSLATION_CFG["entries"], "staleConfig": TRANSLATION_CFG["stale"],
                  "unlabelled": TRANSLATION_CFG["unlabelled"],
                  "fingerprints": TRANSLATION_CFG["fingerprints"],
                  "selection": {"term": term or "", "lang": lang or "",
                                "staleConfig": bool(stale_config), "unlabelled": bool(unlabelled),
                                "drop": bool(apply_changes)},
                  "matched": len(doomed_list),
                  "selected": [{"key": k, "lang": k.split(":", 1)[0], "source": k.split(":", 1)[1],
                                "answer": _cache_text(_translation_cache[k]) or "",
                                "label": (_translation_cache[k].get("c")
                                          if isinstance(_translation_cache[k], dict) else None)}
                               for k in doomed_list[:500]],
                  "truncated": len(doomed_list) > 500, "dropped": dropped}
        try:
            where = os.path.dirname(os.path.abspath(out_json))
            if where:
                os.makedirs(where, exist_ok=True)
            with open(out_json, "w", encoding="utf-8") as f:
                json.dump(report, f, ensure_ascii=False, indent=1)
        except OSError as exc:
            print(f"  \u26a0 could not write the JSON report to {out_json}: {exc}")

    if not term and not stale_config and not unlabelled:
        _write_report([])
        print("%d cached translation decisions%s" % (TRANSLATION_CFG["entries"],
              (" (" + fps + ")") if fps else ""))
        if TRANSLATION_CFG["stale"] or TRANSLATION_CFG["unlabelled"]:
            print("  %d made under an ask this site no longer has, %d written before decisions were labelled"
                  % (TRANSLATION_CFG["stale"], TRANSLATION_CFG["unlabelled"]))
        print("  nothing selected: give --term <word>, --stale-config for the decisions made under an ask "
              "this site no longer has, or --unlabelled for the ones written before decisions were labelled")
        return 0
    needle = (term or "").lower()
    doomed = []
    for k, v in _translation_cache.items():
        lg = k.split(":", 1)[0]
        if lang and lg != lang:
            continue
        src, ans = k.split(":", 1)[1], _cache_text(v) or ""
        if unlabelled and isinstance(v, str):
            doomed.append(k)
        elif stale_config and not (isinstance(v, dict)
                                   and v.get("c") == TRANSLATION_CFG["fingerprints"].get(lg)):
            doomed.append(k)
        elif needle and (needle in src.lower() or needle in ans.lower()):
            doomed.append(k)
    _write_report(doomed)          # every entry the selection names, read before any of them is dropped

    scope = ("language " + lang) if lang else "every language"
    unl = sum(1 for k in doomed if isinstance(_translation_cache[k], str))
    asked = [", term %r" % term] if term else []
    if stale_config:
        asked.append(", stale ask")
    if unlabelled:
        asked.append(", unlabelled")
    print("%d of %d cached decisions match (%s%s)"
          % (len(doomed), TRANSLATION_CFG["entries"], scope, "".join(asked)))
    if stale_config and unl:
        print("  %d of them were written before decisions were labelled, so their rules are unknown and "
              "re-asking them is the only way to find out" % unl)
    if term and not doomed:
        print("  note: the cache stores what a reader was shown, not the English line it came from, so "
              "--term has to be asked in the language the term appeared in")
    for k in doomed[:15]:
        print("  [%s] %r -> %r" % (k.split(":", 1)[0], k.split(":", 1)[1][:58],
                                   (_cache_text(_translation_cache[k]) or "")[:42]))
    if len(doomed) > 15:
        print("  ... %d more" % (len(doomed) - 15))
    if not apply_changes:
        print("  nothing removed: add --drop to remove these %d entries" % len(doomed))
        return 0
    for k in doomed:
        del _translation_cache[k]
    if doomed and out_json:
        # re-stamp the report that was already written: these entries are leaving the cache, so
        # rebuilding it here would look up keys that no longer exist.
        try:
            r = json.load(open(out_json, encoding="utf-8"))
            r["dropped"] = len(doomed)
            with open(out_json, "w", encoding="utf-8") as f:
                json.dump(r, f, ensure_ascii=False, indent=1)
        except (OSError, ValueError) as exc:
            print(f"  ⚠ could not record the drop count in {out_json}: {exc}")
    if doomed:
        _save_translation_cache()
        print("  dropped %d; the next run re-asks those lines with the rules it has now" % len(doomed))
    return 0


_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)


def _word_tokens(text):
    """Words delimited by whitespace and punctuation, scripts intact: "קtaiב" is one token, "DW.com"
    is two. The carry-over policy is judged per token, because the measurement that produced it (audit
    56) found fusion inside a word, not across one."""
    return _TOKEN_RE.findall(text or "")


def _declared_ranges():
    """Script ranges of the languages the translator produces — the batch path's `declared`, shared so
    the fallback and the cache read are held to the same policy as the batch itself."""
    return [r for l in _target_langs() for r in ([_script_range(l)] if _script_range(l) else [])]


def _translation_line_ok(s, lang, orig, foreign, declared):
    """Whether one translated line may be cached or served — the carry-over-aware policy (W1).

    Measured on the live deployment the day it was written (audit 56, 2026-12-17): 80 unambiguous
    contaminated entries — CJK inside Hebrew/Arabic answers, Latin fragments fused into Hebrew or
    Arabic words — entered the cache through the unvalidated fallback, while the strict batch rule
    rejected the legitimate carry-over tokens beside them (IMEC, UKMTO, DW.com). The policy that
    separates them:

      * a token present in the original is legitimate, in whatever script it is written — the
        translator preserves what the source gave it;
      * a script fused into a word is contamination — no legitimate text fuses scripts;
      * a foreign-script token the original does not carry is contamination;
      * a token in another published language's script that the original does not carry is
        contamination — the model left part of the sentence in that language;
      * spaced Latin is legitimate: the ambiguous set the audit measured (outlet names, acronyms)
        was left alone on purpose, and an engine that guesses at a script rejects good text.

    Returns (ok, reason)."""
    if not s or not s.strip():
        return False, "empty"
    if s.strip() == (orig or "").strip():
        return False, "copy-of-original"
    rng = _script_range(lang)
    if rng and not any(rng[0] <= c <= rng[1] for c in s):
        return False, "no-target-script"
    others = [r for r in declared if r != rng]
    src = {t.lower() for t in _word_tokens(orig)}
    for tok in _word_tokens(s):
        if len(tok) < 2:
            continue                                # a digit, a single letter, punctuation: neutral
        classes = set()
        for c in tok:
            if rng and rng[0] <= c <= rng[1]:
                classes.add("own")
            elif any(lo <= c <= hi for lo, hi in foreign):
                classes.add("foreign")
            elif any(a <= c <= b for a, b in others):
                classes.add("other")
            elif ("a" <= c <= "z") or ("A" <= c <= "Z"):
                classes.add("latin")
        if len(classes) > 1:
            return False, "fused-script"            # e.g. קtaiב — no legitimate text fuses scripts
        if not classes or classes == {"own"} or classes == {"latin"}:
            continue                                # target script, or spaced Latin: legitimate
        if tok.lower() in src:
            continue                                # carry-over: the original carried it
        return False, ("foreign-script" if classes == {"foreign"} else "other-language-script")
    return True, ""


def _translate(text, lang):
    """One text into one target language, through the cache. The batch path is the normal one; this
    is what a line the batch got wrong falls back to, and what an ad-hoc text uses.

    W1: every answer is held to the same carry-over-aware policy before it is cached, a cache hit is
    held to it before it is served, and a failure is never a decision — a model failure or a rejected
    answer comes back empty (the shape the engine already reads as "not translated yet"), uncached
    and counted, so the next run asks again instead of serving the poison forever."""
    cache_key = _tcache_key(lang, text)
    cached = _cache_text(_translation_cache.get(cache_key))
    if cached:
        if _translation_line_ok(cached, lang, text, _foreign_ranges(), _declared_ranges())[0]:
            return cached
        _TRANSLATION_STATS["cacheRejected"] += 1
        _translation_cache.pop(cache_key, None)      # a poisoned decision stops being servable
    name = _lang_name(lang)
    prompt = f"Translate this to {name}. Output ONLY the translation, no other text:\n\n{text}"
    result = _llm_chat([
        {"role": "system", "content": "You are a translator. Output ONLY the translated text."},
        {"role": "user", "content": prompt}
    ], max_tokens=500, timeout=60, raw_text=True)
    if not isinstance(result, str) or not result.strip():
        _TRANSLATION_STATS["fallbackEmpty"] += 1
        return ""                                    # a failure is never cached: the line retries
    if not _translation_line_ok(result, lang, text, _foreign_ranges(), _declared_ranges())[0]:
        _TRANSLATION_STATS["fallbackRejected"] += 1
        return ""
    _translation_cache[cache_key] = _cache_entry(result, lang)
    return result


def _translate_map(text):
    """One text translated one call per language. Only reached when the batch path missed a text;
    for a site that publishes one language it costs nothing and returns the English alone."""
    return _text_map(text, {l: _translate(text, l) for l in _target_langs()})



# ── W3: the working-language field carries the engine's own language ─────────
# Measured on a live deployment (2026-12-16): two rows from Hebrew-language
# feeds carried Hebrew in the `en` field, because event text is built from the raw headline,
# and the frontend's script guard for the working language performs no check. The site added
# five native-language feeds the same day, which made this a daily path, not an edge case.
# The engine writes in WORK_LANG and keeps that field internally, even on a site that
# publishes no English: a headline whose script is not English's is normalised here, before
# classification and clustering, in one batched ask per chunk (a handful per day). An
# English-titled article costs nothing. A title the ask did not clean keeps its original —
# an article is never lost to a translation failure — and the counters in health.json say
# how often that happened.

_HEADLINE_STATS = {"normalized": 0, "kept": 0}
_HEADLINE_FOREIGN_RATIO = 1.0 / 3.0   # a title a third foreign script is not an English headline
_HEADLINE_LATIN_RATIO = 0.5           # a normalised answer must read as English: half its letters Latin


def _headline_script_counts(title):
    """Letter counts as Latin or not. The headline check asks one question — does this title
    read as an English headline, i.e. is it mostly Latin script — so the buckets are Latin and
    everything-else, and no language code appears in the engine: the reader's languages are the
    site's to declare in site.json, not the engine's to guess. Digits and punctuation are not
    letters."""
    latin = 0
    other = 0
    for ch in title or "":
        if not ch.isalpha():
            continue
        o = ord(ch)
        if ("a" <= ch <= "z") or ("A" <= ch <= "Z") or 0x00C0 <= o <= 0x024F:
            latin += 1
        else:
            other += 1
    return {"latin": latin, "other": other}


def _headline_needs_work(title):
    """True when the headline does not read as an English one: no Latin letters at all, or
    foreign letters making up more than a third of its letters. A brand name inside a Hebrew
    headline is a third of letters at most; a Hebrew headline is not."""
    counts = _headline_script_counts(title)
    total = sum(counts.values())
    if total == 0:
        return False
    latin = counts.get("latin", 0)
    return latin == 0 or (total - latin) / total >= _HEADLINE_FOREIGN_RATIO


def _normalised_headline_ok(s, orig):
    """The normalised answer must be a real English line: non-empty, not a copy, and reading
    as English — at least half its letters Latin. Carry-over tokens (IMEC, DW.com) are Latin,
    so they survive; a kept foreign phrase drops the ratio and the original title stays."""
    if not isinstance(s, str) or not s.strip() or s.strip() == (orig or "").strip():
        return False
    counts = _headline_script_counts(s)
    total = sum(counts.values())
    return total > 0 and counts.get("latin", 0) / total >= _HEADLINE_LATIN_RATIO


def _normalise_work_lang_titles(articles):
    """W3: one batched ask per chunk of foreign-script headlines, into WORK_LANG. Mutates the
    in-memory article list only — the corpus and the saved stage keep the item as it arrived."""
    todo = [(i, a.get("title", "")) for i, a in enumerate(articles)
            if _headline_needs_work(a.get("title", ""))]
    if not todo:
        return
    groups, cur, cur_chars = [], [], 0
    for i, t in todo:
        n = len(t)
        if cur and (len(cur) >= 30 or cur_chars + n > 2000):
            groups.append(cur)
            cur, cur_chars = [], 0
        cur.append((i, t))
        cur_chars += n
    if cur:
        groups.append(cur)
    for group in groups:
        payload = json.dumps([t for _, t in group], ensure_ascii=False)
        result = _llm_chat([
            {"role": "system", "content": "You are a translator. Output ONLY a JSON object with one "
                                          "key, \"translations\": an array of translated strings, nothing else."},
            {"role": "user", "content": f"Translate each of these news headlines into {WORK_LANG} "
                                        f"naturally, keeping names and acronyms as they are used there. "
                                        f"The array must hold exactly {len(group)} strings, in the same "
                                        f"order as the input.\n\n{payload}"}
        ], max_tokens=2000, timeout=120)
        answers = None
        if isinstance(result, list):
            answers = [str(x) for x in result]
        elif isinstance(result, dict) and isinstance(result.get("translations"), list):
            answers = [str(x) for x in result["translations"]]
        if not answers or len(answers) != len(group):
            _HEADLINE_STATS["kept"] += len(group)
            continue
        for (i, orig), ans in zip(group, answers):
            if _normalised_headline_ok(ans, orig):
                articles[i]["title"] = ans.strip()
                _HEADLINE_STATS["normalized"] += 1
            else:
                _HEADLINE_STATS["kept"] += 1
    print(f"  \U0001f310 Headlines: {_HEADLINE_STATS['normalized']} normalised to {WORK_LANG}, "
          f"{_HEADLINE_STATS['kept']} kept their original script")


# What the batch translation stage actually managed, published in the health report.
# Measured on 56 real published texts (11.5 KB) on 2026-11-30: every chunk came back
# complete (56/56 Hebrew, 56/56 Arabic), so the "chunk returned 6 of 10 lines" failure
# mode is gone since chunks were bounded by characters as well as by count. Forcing
# JSON grammar for this call changed nothing about completeness and took the same time,
# but it made the model write Hebrew abbreviations with a double quote (ארצ"הב, כטב"ם)
# instead of the geresh the prompt asks for — so json_mode is deliberately NOT used here.
# The counters exist so a regression in any of that is visible in /health.json.
_ARCHIVE_MERGE = {}
_ARCHIVE_PUBLISH = {}
_TRANSLATION_STATS = {"batches": 0, "pairs": 0, "batchShort": 0,
                      "lineRejected": 0, "singleFallbacks": 0,
                      "cacheRejected": 0, "fallbackRejected": 0, "fallbackEmpty": 0}


# ── the translation ask ───────────────────────────────────────────
# Which languages, and which words, belong to the site. How to write a sentence belongs to the
# mechanism. The built-in rules below say nothing about which loanword is wrong in which language or
# how an institution is named there — a deployment that cares (and its reader should) puts that in
# prompts.json -> translation.rules. Measured with tools/ab-translate.py over 25 published lines:
# with no ban list in the prompt, 4 of 25 came back as loanword calques (the words for rhetoric,
# friction, polarization); with the site's ban list either in its rules or in its term list, 0 of
# 25, and glossary compliance was identical (15 of 20 trigger terms used) in every assembly. So the
# ban list is load-bearing, and where it sits is the site's choice.
_TRANSLATE_RULES_GENERIC = """- Output ONLY the JSON object, nothing else
- Do not translate word for word. Rewrite each line the way a native journalist writing in the
  target language would write it: natural word order, common words, short active clauses.
  Restructure the sentence as needed; only the meaning must stay exact.
- Preserve the exact meaning - never guess, never add. If the English is awkward, make the
  translation clear, not awkward.
- Use each language's usual local forms for the names of people, places and organizations. Keep
  abbreviations that are used as-is in that language.
- Inside string values, NEVER use unescaped double quotes; use the target language's own
  punctuation. Never mix an unrelated script into the text.
- Where the term list below applies, use it exactly."""

_TRANSLATE_SYSTEM_GENERIC = ("You are a professional translator turning news copy from English into "
                             "{targets}. Output ONLY JSON objects.")

_TRANSLATE_USER_DEFAULT = ("Translate each English news line to {targets}.\n\n"
                           "Input (JSON array): {input_json}\n\n{shape}\n\nRules:\n{rules}\n"
                           "{glossaries}")


def _translate_cfg():
    return (PROMPTS or {}).get("translation") or {}


def _translation_targets():
    """The target languages named for the model: "Hebrew and Arabic"."""
    names = [_lang_name(l) for l in _target_langs()]
    if len(names) <= 2:
        return " and ".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _translation_target_phrase():
    """The same list as the user ask addresses it. With exactly two it says BOTH, because that is the
    word this deployment's ask has always carried and the one measured with tools/ab-translate.py —
    a two-language site's ask therefore stays byte-for-byte the measured one. Three or more get
    plain English."""
    names = [_lang_name(l) for l in _target_langs()]
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return "BOTH " + " and ".join(names)
    return "all of: " + ", ".join(names)


_COUNT_WORDS = {1: "one", 2: "two", 3: "three"}


def _translation_shape():
    """The output contract, in the language codes the parser accepts: one array per target. The
    count is spelled out for one to three targets so a two-language site's ask keeps the exact
    wording it was measured with, and phrased neutrally beyond that."""
    arrays = ", ".join('"%s": ["...", "..."]' % l for l in _target_langs())
    how = ("exactly %s keys" % _COUNT_WORDS[len(_target_langs())]
           if len(_target_langs()) in _COUNT_WORDS else "exactly these keys")
    return ("Output ONLY a JSON object with %s, each a JSON array of translations "
            "in the SAME order as the input:\n{%s}" % (how, arrays))


def _translation_glossary_block():
    """Each target language's term list, from prompts.json -> translation.<lang>_glossary, joined in
    the site's language order exactly as the ask always joined them. A language the site publishes
    but never names terms for is reported rather than left silent: an unlabelled gap in the middle
    of a prompt reads like an accident, and it is a decision."""
    cfg = _translate_cfg()
    blocks, missing = [], []
    for lang in _target_langs():
        text = cfg.get(f"{lang}_glossary") or ""
        blocks.append(text)
        if not text.strip():
            missing.append(_lang_name(lang))
    if missing:
        print(f"  \⚠ prompts.json names no terms for {', '.join(missing)} — the translator is "
              "asked for that language with no vocabulary of its own")
    return "\n".join(blocks)


def _translation_system():
    return _translate_cfg().get("system") or _TRANSLATE_SYSTEM_GENERIC.format(
        targets=_translation_targets())


def _translation_rules():
    return (_translate_cfg().get("rules") or _TRANSLATE_RULES_GENERIC).strip()


def _translation_prompt(input_json, glossaries):
    """Assemble the batch translation ask.

    A site may replace the whole ask with `translation.user`. Placeholders there are filled by plain
    substitution rather than str.format, because the ask contains literal JSON braces. And a template
    that lost `{input_json}` would translate nothing at all, so it is checked, not trusted.
    """
    cfg = _translate_cfg()
    fields = {"input_json": input_json, "targets": _translation_target_phrase(),
              "shape": _translation_shape(), "rules": _translation_rules(),
              "glossaries": glossaries}
    # An ask written before {glossaries} named each list per language ({he_glossary}); those
    # placeholders still work, they simply cannot show the translator a language the site added
    # afterwards, which is why a template with neither gets a warning below.
    for lang in _target_langs():
        fields[f"{lang}_glossary"] = cfg.get(f"{lang}_glossary") or ""
    tpl = cfg.get("user")
    if tpl and "{input_json}" not in tpl:
        print("  ⚠ prompts.json translation.user has no {input_json} — the texts would never reach "
              "the translator. Falling back to the built-in ask.")
        tpl = None
    elif tpl:
        named = [f"{{{l}_glossary}}" for l in _target_langs() if f"{{{l}_glossary}}" in tpl]
        if "{glossaries}" not in tpl and not named:
            print("  ⚠ prompts.json translation.user shows no term list — this site's vocabulary "
                  "will not be seen by the translator")
    if not tpl:
        tpl = _TRANSLATE_USER_DEFAULT
    for key, val in fields.items():
        tpl = tpl.replace("{" + key + "}", val)
    return tpl



def _batch_translate_langs(texts):
    """Translate English texts into every language this site publishes, in ONE LLM call per chunk
    that answers for all of them at once. That shape was measured, not assumed: one ask covering both
    languages beat one ask per language, and bounding a chunk by characters as well as by count is
    what stopped the model returning six lines for ten (see the counters below and audit 27).

    Returns {text: text_map}, and a text map carries exactly the languages this site publishes.
    """
    if not texts:
        return {}
    unique = list(dict.fromkeys(texts))
    langs = _target_langs()
    if not langs:
        # Three lines that are the whole of 0-4: a site publishing one language asks the translator
        # for nothing at all — no cache read, no batch, no counter, no foreign-language field.
        return {t: _text_map(t) for t in unique}
    # The policy the batch answers are held to is the policy a cache hit is held to as well: an
    # entry poisoned by an older version stops being servable the moment it is read (W1).
    foreign = _foreign_ranges()
    declared = [r for l in langs for r in ([_script_range(l)] if _script_range(l) else [])]

    # Cache first: the same English line recurs run after run (fast mode merges events it translated
    # days ago) and every miss costs ~3.8 s of LLM time.
    out = {}
    todo = []
    for t in unique:
        cached = {}
        for l in langs:
            val = _cache_text(_translation_cache.get(_tcache_key(l, t)))
            if val:
                if not _translation_line_ok(val, l, t, foreign, declared)[0]:
                    _TRANSLATION_STATS["cacheRejected"] += 1
                    _translation_cache.pop(_tcache_key(l, t), None)
                    val = ""
            cached[l] = val
        if all(cached.values()):
            out[t] = _text_map(t, cached)
        else:
            todo.append(t)
    if out:
        print(f"  \u267b\ufe0f Translation cache: {len(out)}/{len(unique)} reused, {len(todo)} to translate")
    if not todo:
        return out
    # The vocabulary of a subject is part of a deployment's editorial policy, not part of the
    # mechanism: it lives in the gitignored prompts.json (see prompts.example.json and CONFIG.md).
    glossaries = _translation_glossary_block()

    # A chunk is bounded by count *and* by characters. The model returns every language for every
    # line, so ten 600-character weekly reviews are a ~12 KB completion — that is where batch
    # translation starts dropping entries and taking minutes.
    def _group(items, max_items=10, max_chars=3000):
        groups, cur, cur_chars = [], [], 0
        for t in items:
            n = len(t)
            if cur and (len(cur) >= max_items or cur_chars + n > max_chars):
                groups.append(cur)
                cur, cur_chars = [], 0
            cur.append(t)
            cur_chars += n
        if cur:
            groups.append(cur)
        return groups

    for chunk in _group(todo):
        input_json = json.dumps(chunk, ensure_ascii=False)
        _TRANSLATION_STATS["batches"] += 1

        prompt = _translation_prompt(input_json, glossaries)
        msgs = [{"role": "system", "content": _translation_system()},
                {"role": "user", "content": prompt}]
        result = _llm_chat(msgs, max_tokens=3000, timeout=120)
        if not isinstance(result, dict):
            time.sleep(10)
            result = _llm_chat(msgs, max_tokens=3000, timeout=120)

        lines = {l: [""] * len(chunk) for l in langs}
        if isinstance(result, dict):
            for l in langs:
                if isinstance(result.get(l), list):
                    lines[l] = [str(x) for x in result[l][:len(chunk)]]

        for i, orig in enumerate(chunk):
            _TRANSLATION_STATS["pairs"] += 1
            # Counted before the fallbacks, so it still means what its name says: the batch answer
            # itself left a line out. A later single-call fallback is counted by singleFallbacks.
            if not all((lines[l][i] if i < len(lines[l]) else "").strip() for l in langs):
                _TRANSLATION_STATS["batchShort"] += 1
            got = {}
            for l in langs:
                line = (lines[l][i] if i < len(lines[l]) else "").strip()
                if _translation_line_ok(line, l, orig, foreign, declared)[0]:
                    got[l] = line
                    _translation_cache[_tcache_key(l, orig)] = _cache_entry(line, l)
                else:
                    _TRANSLATION_STATS["lineRejected"] += 1
                    _TRANSLATION_STATS["singleFallbacks"] += 1
                    # _translate validates before it caches and never caches a failure: a degraded
                    # line comes back empty — the shape the engine reads as "not translated yet" —
                    # and the counters in health.json say how often that happened.
                    got[l] = _translate(orig, l)
            out[orig] = _text_map(orig, got)

    return out



def _validate_and_fix_data(data):
    """Final validation pass: fix any remaining data quality issues before writing.
    - Strip JSON array strings from text fields
    - Ensure no English text in he/ar fields (set to empty if detected)
    - Ensure all text fields are dicts (not plain strings)"""
    import re as _re

    def _fix_json_array(text):
        """If text is a JSON array string like [\"a\", \"b\"], extract first element."""
        if not isinstance(text, str):
            return text
        t = text.strip()
        if t.startswith('[') and t.endswith(']'):
            try:
                arr = json.loads(t)
                if isinstance(arr, list) and arr:
                    return next((s for s in arr if isinstance(s, str) and s.strip()), "")
            except (json.JSONDecodeError, ValueError):
                pass
            # Fallback: find first '\", \"' separator
            inner = t[1:-1].strip()
            sep = inner.find('", "')
            if sep > 0:
                return inner[:sep].strip('"').strip()
            return inner.strip('"').strip()
        return text

    # Two helpers here checked for Hebrew and Arabic characters and were never called by anything.
    # Dead code that names a language is worse than dead code in general: it reads like a rule the
    # validator has, when it does not.

    def _repair_terms(obj):
        """Term enforcement for one text map. The model reaches for a loanword calque where the site
        has its own word; the glossary asks for the site's word and vocabulary.json names both, so
        the replacement is the enforcement half of the same decision. Kept apart from _fix_trilingual
        because some fields need the words fixed without the working-language fallback."""
        if not isinstance(obj, dict):
            return obj
        for lang in _target_langs():
            if obj.get(lang):
                for src, dst in load_vocabulary()["calque_repairs"].get(lang, []):
                    obj[lang] = obj[lang].replace(src, dst)
        return obj

    def _fix_trilingual(obj):
        """Fix one text map: strip JSON-array debris, enforce the site's terms. A language the
        translator never filled keeps the working language as fallback — the frontend guard
        (hasScriptText) is what stops it reaching a reader as a bare English sentence."""
        if not isinstance(obj, dict):
            return obj
        for key in _text_fields():
            if key in obj and isinstance(obj[key], str):
                obj[key] = _fix_json_array(obj[key])
        _repair_terms(obj)
        base = str(obj.get(WORK_LANG) or "").strip()
        if base:
            for lang in _target_langs():
                if not str(obj.get(lang) or "").strip():
                    obj[lang] = obj[WORK_LANG]
        return obj

    for sol in data.get('solutions', []):
        # Fix solution name — ensure trilingual dict with valid translations
        name = sol.get('name')
        if isinstance(name, str):
            # Plain string → use category name if available, else wrap
            sol['name'] = _text_map(name)
        elif isinstance(name, dict):
            sol['name'] = _fix_trilingual(name)

        # A phase label is a reader-facing word that survives runs (a kept phase is not regenerated),
        # so a calque that entered once stays on the page. The shape is flat — {en, he, ar} per phase,
        # which is what the phases prompt emits and what the live payload carries — and terms are
        # enforced without the English-as-fallback copy: an English label on a Hebrew page is worse
        # than no label.
        for ph in sol.get('phases') or []:
            if isinstance(ph, dict):
                _repair_terms(ph)

        # Fix events
        for ev in sol.get('events', []):
            text = ev.get('text', '')
            if isinstance(text, str):
                # Plain string → convert to trilingual dict
                ev['text'] = _text_map(text)
            elif isinstance(text, dict):
                ev['text'] = _fix_trilingual(text)

        # Fix narrative
        narr = sol.get('narrative', {})
        if not isinstance(narr, dict):
            continue

        for key in ['longTerm', 'weeklyHighlight']:
            if key in narr and isinstance(narr[key], str) and narr[key].strip():
                # A bare English string here means a Hebrew page renders English prose.
                narr[key] = _text_map(narr[key].strip())
            if key in narr and isinstance(narr[key], dict):
                narr[key] = _fix_trilingual(narr[key])

        for ev in narr.get('keyEvents', []):
            if isinstance(ev.get('title'), dict):
                ev['title'] = _fix_trilingual(ev['title'])

        for op in narr.get('keyOpinions', []):
            if isinstance(op.get('quote'), dict):
                op['quote'] = _fix_trilingual(op['quote'])

        for sh in narr.get('shifts', []):
            if isinstance(sh.get('desc'), dict):
                sh['desc'] = _fix_trilingual(sh['desc'])


# Whether a stored text still needs work is one question with one answer now: _text_needs_work.
# It used to be asked three different ways in three functions, each with its own pair of language
# literals, which is how a language could be missing from one check and not the others.



def _translate_narrative_fields(solutions):
    """Localise the narrative fields the model wrote in the working language: longTerm,
    weeklyHighlight, key-event titles, key-opinion quotes and shift descriptions.
    Runs after build_output, and does nothing at all on a site that publishes one language."""
    if not _target_langs():
        return
    texts_to_translate = []  # (text, apply) so one batch answer can be spread back out

    for sol in solutions:
        narr = sol.get("narrative", {})
        if not narr:
            continue

        # longTerm
        lt = narr.get("longTerm", {})
        if isinstance(lt, str) and lt.strip():
            narr["longTerm"] = lt = _text_map(lt.strip())
        if _text_needs_work(lt):
            texts_to_translate.append((lt[WORK_LANG], lambda t, obj=lt: _fill_text(obj, t)))

        # weeklyHighlight
        wh = narr.get("weeklyHighlight", {})
        if isinstance(wh, str) and wh.strip():
            narr["weeklyHighlight"] = wh = _text_map(wh.strip())
        if _text_needs_work(wh):
            texts_to_translate.append((wh[WORK_LANG], lambda t, obj=wh: _fill_text(obj, t)))

        # keyEvents titles
        for ev in narr.get("keyEvents", []):
            title = ev.get("title", {})
            if _text_needs_work(title):
                texts_to_translate.append((title[WORK_LANG], lambda t, obj=title: _fill_text(obj, t)))

        # keyOpinions quotes
        for op in narr.get("keyOpinions", []):
            quote = op.get("quote", {})
            if _text_needs_work(quote):
                texts_to_translate.append((quote[WORK_LANG], lambda t, obj=quote: _fill_text(obj, t)))

        # shifts descriptions
        for sh in narr.get("shifts", []):
            desc = sh.get("desc", {})
            if _text_needs_work(desc):
                texts_to_translate.append((desc[WORK_LANG], lambda t, obj=desc: _fill_text(obj, t)))

    if not texts_to_translate:
        return

    unique_texts = list(dict.fromkeys(t[0] for t in texts_to_translate))
    print(f"  → Localising {len(unique_texts)} narrative fields into "
          f"{' and '.join(_lang_name(l) for l in _target_langs())}...")
    translated = _batch_translate_langs(unique_texts)
    for text_en, apply in texts_to_translate:
        if text_en in translated:
            apply(translated[text_en])


def _translate_events_to_trilingual(events, solution_names, max_events_per_solution=None):
    """Put solution names and event texts into text maps in the site's languages, translating every
    text that still lacks one of them in batches rather than one call per text. If
    max_events_per_solution is set, only that many per solution are translated (for UI display).
    On a one-language site this still turns bare strings into maps, and asks the model for nothing."""
    texts_to_translate = set()

    # Solution names
    for s in solution_names:
        if isinstance(s, str):
            texts_to_translate.add(s)
        elif isinstance(s, dict) and _text_needs_work(s):
            texts_to_translate.add(s[WORK_LANG])

    # Events — every text still missing one of the site's languages, or repeating the working
    # language inside one. A flat list carries no grouping, so the caller normally passes
    # {sol_id: [events]}.
    if isinstance(events, dict):
        for sol_id, ev_list in events.items():
            limited = ev_list[:max_events_per_solution] if max_events_per_solution else ev_list
            for ev in limited:
                t = ev.get("text", "")
                if isinstance(t, str) and t:
                    texts_to_translate.add(t)
                elif isinstance(t, dict) and _text_needs_work(t):
                    texts_to_translate.add(t.get(WORK_LANG, ""))
    else:
        # Flat list — translate all (legacy path)
        for ev in events:
            t = ev.get("text", "")
            if isinstance(t, str) and t:
                texts_to_translate.add(t)
            elif isinstance(t, dict) and _text_needs_work(t):
                texts_to_translate.add(t.get(WORK_LANG, ""))

    texts_to_translate.discard("")
    if not texts_to_translate:
        print("  → Nothing to localise (every text already carries the site's languages, or is empty)")
        return

    texts_list = list(texts_to_translate)
    print(f"  → Localising {len(texts_list)} unique texts into "
          f"{' and '.join(_lang_name(l) for l in _target_langs())} (batch)...")
    translated = _batch_translate_langs(texts_list)

    # Apply to solution names
    for i, s in enumerate(solution_names):
        if isinstance(s, str) and s in translated:
            solution_names[i] = translated[s]
        elif isinstance(s, dict) and s.get(WORK_LANG) in translated:
            solution_names[i] = translated[s[WORK_LANG]]

    # Apply to events
    if isinstance(events, dict):
        event_list = []
        for ev_list in events.values():
            event_list.extend(ev_list)
    else:
        event_list = events
    for ev in event_list:
        if not isinstance(ev, dict):
            continue
        t = ev.get("text", "")
        if isinstance(t, str) and t in translated:
            ev["text"] = translated[t]
        elif isinstance(t, str) and t:
            ev["text"] = _translate_map(t)
        elif isinstance(t, dict) and t.get(WORK_LANG) in translated:
            ev["text"] = translated[t[WORK_LANG]]


# The phase answer is one number per tracker, and every wrong number moves a card on the
# site to a stage its own description says it never reached. Nothing used to check it.
_PHASE_STATS = {"calls": 0, "repaired": 0, "kept": 0, "rejected": 0, "missing": 0}


def _validate_phases(obj, allowed):
    """Keep only phase numbers that name a real tracker and a real stage of it.

    allowed: {solution_id: highest phase index}. Returns (answer, problems).
    """
    problems = []
    if not isinstance(obj, dict):
        return {}, ["the answer is not a JSON object"]
    raw = obj.get("phases")
    if not isinstance(raw, dict):
        return {}, ["the answer has no 'phases' object"]
    clean = {}
    for sol_id, value in raw.items():
        if sol_id not in allowed:
            problems.append(f"{sol_id} is not a tracker this site publishes")
            continue
        try:
            idx = int(value)
        except (TypeError, ValueError):
            problems.append(f"{sol_id}: {value!r} is not a phase number")
            continue
        if not 0 <= idx <= allowed[sol_id]:
            problems.append(f"{sol_id}: phase {idx} is outside 0..{allowed[sol_id]}")
            continue
        clean[sol_id] = idx
    return clean, problems


def determine_phases_ai(solution_events, cat_map):
    blocks = []
    for sol_id, events in solution_events.items():
        cat = cat_map.get(sol_id)
        if not cat:
            continue
        phases = cat.get("phases", [])
        if not phases or _frame_of(cat) == "facet":
            continue        # no ladder to place the week on; an answer would be fiction
        recent = sorted(events, key=lambda e: e["date"], reverse=True)[:8]
        _extract_text = lambda e: e.get('text', {}).get(WORK_LANG, '') if isinstance(e.get('text'), dict) else e.get('text', '')
        event_lines = "\n".join(f"    - [{str(e['date'])[:10]}] [{e['sentiment']}] {_extract_text(e)}" for e in recent)
        phase_names = "\n".join(f"  {i}: {p.get(WORK_LANG, p) if isinstance(p, dict) else p}" for i, p in enumerate(phases))
        blocks.append(
            f"<solution id=\"{sol_id}\">\n  Name: {cat['name']}\n  Phases:\n{phase_names}\n"
            f"  Recent events:\n{event_lines}\n</solution>"
        )
    if not blocks:
        return None
    
    prompt = PROMPTS["phases"]["user"].format(SOLUTIONS_TEXT="\n\n".join(blocks))
    allowed = {}
    for sol_id, events in solution_events.items():
        cat = cat_map.get(sol_id)
        if cat and cat.get("phases") and _frame_of(cat) == "process":
            allowed[sol_id] = len(cat["phases"]) - 1
    messages = [
        {"role": "system", "content": PROMPTS["phases"]["system"]},
        {"role": "user", "content": prompt},
    ]
    budget = min(4000, max(400, 120 * len(blocks)))
    _PHASE_STATS["calls"] += 1
    result = _llm_chat(messages, max_tokens=budget, timeout=180, json_mode=True)
    phases, problems = _validate_phases(result, allowed)
    if problems:
        _PHASE_STATS["repaired"] += 1
        print(f"  ⚠ phase answer needed a repair ({'; '.join(problems[:3])}) — asking once more")
        retry = messages + [
            {"role": "assistant", "content": json.dumps(result, ensure_ascii=False)[:1200]},
            {"role": "user", "content": "That answer cannot be used: " + "; ".join(problems)
             + '. Answer again as {"phases": {"<tracker-id>": <0-based phase index>}} with only '
               "the ids listed above."},
        ]
        phases2, problems2 = _validate_phases(_llm_chat(retry, max_tokens=budget, timeout=180,
                                                       json_mode=True), allowed)
        if len(phases2) > len(phases):
            phases, problems = phases2, problems2
    _PHASE_STATS["kept"] += len(phases)
    _PHASE_STATS["rejected"] += max(0, len((result or {}).get("phases") or {}) - len(phases))
    _PHASE_STATS["missing"] += max(0, len(allowed) - len(phases))
    if problems:
        print(f"  ⚠ {len(problems)} phase answer(s) still unusable: {'; '.join(problems[:4])}")
    for sol_id in allowed:
        if sol_id not in phases:
            print(f"  · {sol_id}: the model named no phase, keeping the one already published")
    return phases or None


def research_category(cat, articles):
    sample = [a["title"] for a in articles[:15]]
    articles_text = "\n".join(f"  - {t}" for t in sample)
    
    prompt = PROMPTS["research"]["user"].format(
        CATEGORY_ID=cat['id'], CATEGORY_NAME=cat['name'],
        CATEGORY_DESCRIPTION=cat.get('description', 'N/A'),
        CATEGORY_PHASES=', '.join(cat.get('phases', [])),
        CATEGORY_KEYWORDS=', '.join(cat.get('keywords', [])),
        ARTICLES_TEXT=articles_text
    )
    return _llm_chat([
        {"role": "system", "content": PROMPTS["research"]["system"]},
        {"role": "user", "content": prompt}
    ], max_tokens=2000, timeout=180)


def research_all_categories(articles, cat_map):
    results = []
    cat_ids = list(cat_map.keys())
    print(f"  Researching {len(cat_ids)} categories...")
    for i, cid in enumerate(cat_ids):
        cat = cat_map[cid]
        print(f"  [{i+1}/{len(cat_ids)}] Researching: {cat['name']}...")
        researched = research_category(cat, articles)
        if researched:
            results.append({
                "id": cid, "icon": cat.get("icon", "📌"), "name": cat["name"],
                "description": researched["description"],
                "phases": researched["phases"], "keywords": researched["keywords"],
                "core": cat.get("core", False),
            })
        else:
            results.append(cat.copy())
    return results


# ═══════════════════════════════════════════════════════════════════════
# Build Output Data (with narrative pipeline)
# ═══════════════════════════════════════════════════════════════════════

def build_output(clustered_events, cat_map, narratives, ai_phases=None, stakeholders=None):
    """Build final JSON with narrative structure.
    
    clustered_events: dict {solution_id: [clustered_event, ...]}
    narratives: dict {solution_id: narrative_obj}
    """
    now = datetime.now(timezone.utc)
    
    solutions = []
    counts = {"advancing": 0, "stable": 0, "stalling": 0}
    active_solutions = []
    
    for sol_id in cat_map:
        events = clustered_events.get(sol_id, [])
        if not events:
            continue
        active_solutions.append(sol_id)
        
        direction = compute_direction(events)
        phase_index = ai_phases.get(sol_id, 0) if ai_phases else 0
        counts[direction] += 1
        
        cat = cat_map.get(sol_id)
        if not cat:
            continue
        
        # Build events list from clustered events
        events_list = []
        for ev in events:
            events_list.append({
                "date": ev["date"],
                "text": ev.get("text", ev["title"]),
                "sentiment": ev.get("sentiment", "neutral"),
                "source": ev["source"],
                "link": ev["link"],
                "snippet": ev.get("snippet", ""),
                "ai_risk": ev.get("risk", 5),
                "type": ev.get("type", "reporting"),
                "signal_score": ev.get("signal_score", 5),
                "signal_level": ev.get("signal_level") or _level_from_score(ev.get("signal_score", 5), ev.get("tier")),
                "source_weight": ev.get("source_weight", 2),
                "effective_signal": ev.get("effective_signal", 0),
                "tier": ev.get("tier") if ev.get("tier") in ("initiative", "context") else "context",
                "attestations": ev.get("attestations", []),
                "cross_attestation_bonus": ev.get("cross_attestation_bonus", False),
                "cluster_size": ev.get("cluster_size", 1),
            })
        
        # Narrative
        narrative = narratives.get(sol_id)
        if not narrative:
            narrative = _fallback_narrative(cat, events, "")
        
        # Summary = most significant event title
        summary = events[0]["title"] if events else ""
        
        frame = _frame_of(cat)
        # A facet publishes no ladder at all, and therefore no rung. A process with no ladder of its
        # own gets the engine's generic one — and its rung is clamped into that ladder: an unwritten
        # clamp used to compute min(0, -1) == -1, which printed the LAST rung of the ladder and told
        # the narrative model the tracker sat on its final stage.
        ladder = [] if frame == "facet" else (cat.get("phases") or _ui_words("default_phases"))
        rung = None if frame == "facet" else min(max(phase_index, 0), len(ladder) - 1)
        cross_listed = _cross_list(events_list, sol_id, cat_map, _build_keyword_map(cat_map))

        solutions.append({
            "id": sol_id,
            "icon": cat.get("icon", "📌"),
            "name": cat["name"],
            "frame": frame,
            "phases": ladder,
            "phaseIndex": rung,
            "direction": direction,
            "keyMetric": _developments_metric(events),
            "summary": summary,
            # The summary event stays in the list. Dropping it here looked like a display
            # detail, but `summary` is not read by the frontend at all: every run quietly
            # deleted one event per solution from the archive (97 -> 96 -> 95 ...).
            "events": events_list,
            # Tier counts belong to the data, not only to the publish view: the admin panel
            # and the test environment read app/data.json directly.
            "initiativeCount": sum(1 for ev in events_list if ev.get("tier") == "initiative"),
            "contextCount": sum(1 for ev in events_list if ev.get("tier") != "initiative"),
            "narrative": narrative,
            "confidence": _evidence_confidence(events),
            "core": cat.get("core", False),
            "crossListed": cross_listed,
            "stakeholders": stakeholders.get(sol_id, []) if stakeholders else [],
        })

    # Localise solution names and recent event texts into the site's languages
    # Pass events grouped by solution so only recent ones are translated
    events_by_solution = {s["id"]: s.get("events", []) for s in solutions}
    sol_names = [s["name"] for s in solutions]
    _translate_events_to_trilingual(events_by_solution, sol_names)
    for i, s in enumerate(solutions):
        s["name"] = sol_names[i]

    # Sort by effective_signal total, keep top 8
    def signal_total(s):
        return sum(e.get("effective_signal", 0) for e in s.get("events", []))
    solutions.sort(key=signal_total, reverse=True)
    solutions = solutions[:8]
    
    active_ids = set(s["id"] for s in solutions)
    active_solutions = [sid for sid in active_solutions if sid in active_ids]
    
    # Overall momentum
    m_dir, m_label, momentum_summary = _momentum(counts, active=len(active_solutions))
    return {
        "meta": _site_meta(),
        "solutions": solutions,
        "activeSolutions": active_solutions,
        "overallMomentum": {
            "direction": m_dir,
            "label": m_label,
            "summary": momentum_summary,
        },
        "lastUpdated": now.isoformat(),
        "source": "ai-analyzer-prod",
        "aiVersion": SCRIPT_VERSION,
        "feedCount": len(load_rss_feeds()),
    }


# ═══════════════════════════════════════════════════════════════════════
# Upload to Cloudflare KV
# ═══════════════════════════════════════════════════════════════════════

# Fields the frontend never reads. They stay in app/data.json (that file is the
# pipeline's long-term memory — milestones and weeklyHistory feed the narrative
# prompt) but are not shipped to every visitor.
_DROP_EVENT = ("snippet", "cluster_size", "ai_risk", "source_weight")
_DROP_NARRATIVE = ("milestones", "weeklyHistory")
_DROP_ITEM = ("source_weight",)          # inside narrative.keyEvents/keyOpinions
_DROP_ATTESTATION = ("signal_score", "signal_level", "source_weight")

# How much of the event history rides inside data.json.
RECENT_EVENTS_INLINE = 40         # activity-feed items shipped inline
EVENTS_INLINE_PER_SOLUTION = 2    # floor for app.js cached before the split


def _event_sort_key(ev):
    return (ev.get("date") or "", ev.get("effective_signal", 0) or 0)


def _slim_for_publish(data):
    """Deep copy of `data` keeping only the fields the frontend consumes."""
    slim = json.loads(json.dumps(data, ensure_ascii=False))
    for sol in slim.get("solutions", []):
        narr = sol.get("narrative") or {}
        for key in _DROP_NARRATIVE:
            narr.pop(key, None)
        for name in ("keyEvents", "keyOpinions"):
            for item in narr.get(name, []) or []:
                for key in _DROP_ITEM:
                    item.pop(key, None)
        for ev in sol.get("events", []) or []:
            for key in _DROP_EVENT:
                ev.pop(key, None)
            for att in ev.get("attestations", []) or []:
                for key in _DROP_ATTESTATION:
                    att.pop(key, None)
    return slim


def _signal_counts(events):
    """How many major / notable / minor developments a tracker actually has.

    Published rather than a count of rows, because that is what tells a reader whether a quiet
    tracker is quiet because nothing happened or because nothing important happened — and it
    gives the card order something honest to sort on once the 1-10 mush is gone.
    """
    out = {lv: 0 for lv in SIGNAL_LEVELS}
    for ev in events:
        out[_signal_of(ev, ev.get("tier"))] += 1
    return out


def _publish_view(data, cat_map=None):
    """Split what gets published: data.json keeps only what the first screen needs,
    each solution's full event history becomes a separate KV key.

    data.json used to ship every event of every solution — 110 KB, 58.8% of the
    payload — while the activity feed listed four of them and nothing else ever
    did. Returns (payload, archives) where `archives` maps solution id -> that
    solution's full slim event list, uploaded as events/<id>.json and served by
    functions/events/[id].json.js on demand.
    """
    # Before the slim copy: `_slim_for_publish` drops `snippet` from every row, and the snippet is
    # half of what a facet is recognised by. Cross-listing the rows first means the archive the
    # reader opens, and the counts below, are decided on the same text the classifier is handed.
    if cat_map:
        kw_map = _build_keyword_map(cat_map)
        for sol in data.get("solutions", []):
            _cross_list(sol.get("events") or [], sol["id"], cat_map, kw_map)

    payload = _slim_for_publish(data)
    archives = {}
    recent = []
    memory = _memory_by_solution(data)
    for sol in payload.get("solutions", []):
        evs = sorted(sol.get("events") or [], key=_event_sort_key, reverse=True)
        for ev in evs:
            _fix_event_publishers(ev)   # archive rows written before the label fix
            _fix_event_snippet(ev)      # rows whose snippet was a redirect blob
            _fix_event_title(ev)        # rows with URL debris or a doubled outlet name
            # Rows written before the three levels existed carry only a 1-10 number. Repair
            # them here so the archive and the card can render a level for every row, and so
            # the counts below read the level rather than re-deriving it row by row.
            _signal_of(ev, ev.get("tier"))
        # Computed over the full archive, before the inline trim below, and before the
        # archive object is built: the levels are written into the rows as they are counted.
        mix = _source_mix(evs)
        sig = _signal_counts(evs)
        for ev in evs:
            ev["solutionId"] = sol["id"]     # the feed labels each item by solution
        sol["eventCount"] = len(evs)
        if evs:
            # What a reader downloads, and what functions/s/[id].js turns into HTML, is capped —
            # ARCHIVE_RETENTION_DAYS keeps more in the pipeline's memory than any page should carry.
            # The cap is never silent: the file says how many rows it holds and how many it shows,
            # health counts the trackers it trimmed, and the page says "newest N of M".
            # Newest first, decided here rather than trusted from the caller. The merge paths sort
            # the archive, but a cap that means "the newest rows" has to sort: measured with an
            # ascending input, slicing the head published the 20 oldest rows and dropped the week a
            # reader came for. Cheap insurance against a caller that forgets.
            ordered = sorted(evs, key=lambda e: e.get("date", ""), reverse=True)
            shown = ordered[:max(1, ARCHIVE_PUBLISH_ROWS)]
            mem = memory.get(sol["id"]) or {}
            archives[sol["id"]] = {"events": shown,
                                   "total": len(evs),
                                   "milestones": mem.get("milestones", []),
                                   "weeklyHistory": mem.get("weeklyHistory", [])}
        initiative = sum(1 for ev in evs if ev.get("tier") == "initiative")
        sol["initiativeCount"] = initiative
        sol["contextCount"] = len(evs) - initiative
        sol["sourceMix"] = mix
        sol["signalCounts"] = sig
        # Over the archive, not this window: the card says how many of the rows in the archive
        # a second facet also has a right to read, and names the facets it shares most with.
        sol["crossListed"] = sum(1 for ev in evs if ev.get("also_in"))
        sol["sharedWith"] = _shared_with(evs, sol["id"])
        if sol.get("keyMetric"):
            sol["keyMetric"]["value"] = str(len(evs))
        # Compat floor: an app.js copy cached before this change still builds its
        # feed from solutions[].events.
        sol["events"] = evs[:EVENTS_INLINE_PER_SOLUTION]
        recent.extend(evs)
    recent.sort(key=_event_sort_key, reverse=True)
    payload["recentEvents"] = recent[:RECENT_EVENTS_INLINE]
    payload["recentEventsTotal"] = len(recent)
    return payload, archives


def _kv_get(key):
    """Read one value from the peace-data namespace (None on any failure)."""
    import urllib.request, urllib.parse
    if not CLOUDFLARE_KV_NAMESPACE_ID:
        return None
    url = (f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT}"
           f"/storage/kv/namespaces/{CLOUDFLARE_KV_NAMESPACE_ID}"
           f"/values/{urllib.parse.quote(key, safe='')}")
    try:
        req = urllib.request.Request(url, method="GET")
        req.add_header("Authorization", f"Bearer {CLOUDFLARE_TOKEN}")
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read().decode("utf-8")
    except Exception:
        return None


def _kv_put(key, body, max_retries=3):
    """PUT one value into the peace-data KV namespace. Returns True on success."""
    import urllib.request, urllib.parse
    if not CLOUDFLARE_KV_NAMESPACE_ID:
        print("  ⚠ CLOUDFLARE_KV_NAMESPACE_ID is not set — nothing can be published")
        return False
    url = (f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT}"
           f"/storage/kv/namespaces/{CLOUDFLARE_KV_NAMESPACE_ID}"
           f"/values/{urllib.parse.quote(key, safe='')}")
    for attempt in range(1, max_retries + 1):
        req = urllib.request.Request(url, data=body, method="PUT")
        req.add_header("Authorization", f"Bearer {CLOUDFLARE_TOKEN}")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                out = json.loads(resp.read())
                if out.get("success"):
                    return True
                print(f"  ⚠ KV put '{key}' failed (attempt {attempt}/{max_retries}): {out.get('errors', [])}")
        except Exception as e:
            print(f"  ⚠ KV put '{key}' failed (attempt {attempt}/{max_retries}): {e}")
        if attempt < max_retries:
            wait_time = 5 * attempt  # 5s, 10s
            print(f"  ⏳ Retrying in {wait_time}s...")
            time.sleep(wait_time)
    return False


def upload_to_cloudflare(data, health=None, cat_map=None):
    """Publish the split payload — event archives first, then data.json, whose
    `eventsFiles` flag only says True when every archive really landed. The
    payload is built from `data` in memory, never read back off disk, so a stale
    local file can never be published.
    """
    if not CLOUDFLARE_TOKEN or not CLOUDFLARE_ACCOUNT:
        print("\n⚠ CLOUDFLARE_API_TOKEN / CLOUDFLARE_ACCOUNT_ID not set")
        return False

    payload, archives = _publish_view(data, cat_map)

    # Counted from what is about to be published, not from the state before the publish view ran:
    # cross-listing is decided at this boundary, over the whole archive, and a counter taken earlier
    # would report this run's handful of new rows instead of the rows a reader can open.
    if health is not None:
        health["frames"] = _frame_stats(data)

    # Snapshot first: a run that publishes something broken (bad JSON, an emptied
    # solution list, a partial publish) then has a last-good copy for
    # functions/data.json.js to answer with, instead of a 503 and a blank page.
    snapshot = False
    previous = _kv_get("data.json")
    if previous and previous.lstrip().startswith("{"):
        snapshot = _kv_put("data.json.prev", previous.encode("utf-8"), max_retries=2)
        print(f"  📌 KV snapshot: data.json -> data.json.prev ({len(previous) // 1024} KB)"
              if snapshot else "  ⚠ KV snapshot failed — no fallback for this publish")
    if health is not None:
        health["snapshot"] = snapshot
        if not snapshot:
            health.setdefault("warnings", []).append("no-kv-snapshot")

    ok, arch_bytes = 0, 0
    trimmed = 0
    for sid, arc in archives.items():
        evs = arc["events"] if isinstance(arc, dict) else arc
        total = arc.get("total", len(evs)) if isinstance(arc, dict) else len(evs)
        if total > len(evs):
            trimmed += 1
        body = json.dumps({"solutionId": sid, "total": total, "shown": len(evs), "events": evs,
                           "milestones": (arc.get("milestones") if isinstance(arc, dict) else []) or [],
                           "weeklyHistory": (arc.get("weeklyHistory") if isinstance(arc, dict) else []) or []},
                          ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        arch_bytes += len(body)
        if _kv_put(f"events/{sid}.json", body):
            ok += 1
    global _ARCHIVE_PUBLISH
    _ARCHIVE_PUBLISH = {"trackers": len(archives), "rows": sum(len(a["events"]) for a in archives.values()),
                        "capRows": ARCHIVE_PUBLISH_ROWS, "trimmed": trimmed,
                        "retentionDays": ARCHIVE_RETENTION_DAYS}
    if health is not None:
        # The report is built before anything is published, so these numbers — which only exist
        # once the archive files are actually assembled — have to be written back into it. Health is
        # the last thing published, so there is still time: this is the one stat that arrives late
        # on purpose. (Measured: without this line health.archive was {} on a fast run, because the
        # daily-only merge stats were the only ones present when the report was built.)
        health["archive"] = {**_ARCHIVE_MERGE, **_ARCHIVE_PUBLISH}
    payload["eventsFiles"] = ok == len(archives)
    if not payload["eventsFiles"]:
        print(f"  ⚠ {len(archives) - ok} event file(s) failed — the UI hides archive layers for this publish")

    content = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if os.path.exists(DATA_JSON_FILE):
        print(f"  📦 publishing {len(content) // 1024} KB + {ok}/{len(archives)} event files "
              f"({arch_bytes // 1024} KB)  (local data.json is {os.path.getsize(DATA_JSON_FILE) // 1024} KB)")
    published = _kv_put("data.json", content)

    # health.json last, so it describes a publish that really happened.
    if health is not None:
        health["published"] = published
        health["archives"] = {"expected": len(archives), "written": ok}
        if not published:
            health.setdefault("warnings", []).append("data.json-put-failed")
        if ok != len(archives):
            health.setdefault("warnings", []).append(f"{len(archives) - ok} event files failed")
        _kv_put("health.json", json.dumps(health, ensure_ascii=False,
                                          separators=(",", ":")).encode("utf-8"), max_retries=2)
    return published


# ═══════════════════════════════════════════════════════════════════════
# Merge with Existing Data
# ═══════════════════════════════════════════════════════════════════════

def _ev_plain_text(ev):
    """The working-language text of a stored event, falling back to whichever published language
    it does carry (older entries may only have `title`). This text is what event resolution compares,
    so a comparison across languages is a comparison of two different texts — better empty than
    silently merged, and the fallback exists only for entries written before this field was filled."""
    t = ev.get("text", "")
    if isinstance(t, dict):
        return t.get(WORK_LANG) or next((t[l] for l in _target_langs() if t.get(l)), "")
    return t or ev.get("title") or ""


def _ev_doc(ev):
    """Token profile of a stored event — two sets, because they answer different questions.

    `toks` is the headline alone. When another outlet re-phrases a development it keeps the
    headline's substance and swaps the blurb: the Gaza stabilisation-force decision scored
    0.58 on headlines and 0.40 once the blurbs were included, so the blurb was hiding the
    match and four copies of one cabinet decision stayed in the archive.
    `wide` is headline+snippet, which catches a headline too short or too generic to decide
    on its own. `_doc_sim` takes whichever measure matches better.
    """
    raw = _ev_plain_text(ev)
    snip = ev.get("snippet") or ""
    blob = f"{raw} . {snip[:200]}"
    return {"toks": set(_event_tokens(raw)), "wide": set(_event_tokens(blob)),
            "ents": _event_entities(blob), "norm": _normalize_title(raw)}


def _hours_between(d1, d2):
    a, b = _parse_event_date(d1), _parse_event_date(d2)
    if not a or not b:
        return 0.0
    return abs((a - b).total_seconds()) / 3600


def _weighted_jaccard(ta, tb, wt):
    if not ta or not tb:
        return 0.0
    inter = ta & tb
    if not inter:
        return 0.0
    return sum(wt(t) for t in inter) / sum(wt(t) for t in ta | tb)


def _doc_sim(a, b, wt):
    """Same similarity rule as cluster_events, applied to stored events.

    Whichever of the two measures matches better wins — headline alone, or headline plus
    snippet — because the failure modes are opposites: blurbs dilute a re-phrased match
    (see _ev_doc), while a terse headline can only be resolved by its body. The entity gate
    still halves the score when the two rows name no entity in common.
    """
    ta, tb = a["toks"], b["toks"]
    if not ta or not tb:
        return 0.0
    if _title_similarity(a["norm"], b["norm"]) >= 0.8:
        return 1.0
    small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if len(small) >= 4 and small <= big:
        return 1.0
    score = max(_weighted_jaccard(ta, tb, wt),
                _weighted_jaccard(a.get("wide") or ta, b.get("wide") or tb, wt))
    if a["ents"] and b["ents"] and not (a["ents"] & b["ents"]):
        score *= 0.5
    return score


def _absorb_event(host, incoming, source_profiles=None):
    """Fold a repeat report of an event that is already in the archive into it.

    This is where cross-source confirmation comes from: before this, two outlets
    describing one development were two events, so 6 of 199 published events had an
    attestation and the feature the UI was built for never fired.
    """
    src = incoming.get("source", "")
    known = lambda: {_norm_name(x) for x in ([host.get("source", "")] +
                                            [a.get("source", "") for a in host.get("attestations", [])])}
    if src:
        if _norm_name(src) not in known():
            host.setdefault("attestations", []).append({
                "source": src,
                "link": incoming.get("link", ""),
                "signal_score": incoming.get("signal_score", 5),
                "source_weight": incoming.get("source_weight", 2),
            })
        else:
            host.setdefault("reprints", []).append({"source": src, "link": incoming.get("link", "")})
    # Keep whatever confirmation the absorbed report had already gathered.
    for att in incoming.get("attestations", []) or []:
        if att.get("source") and _norm_name(att.get("source")) not in known():
            host.setdefault("attestations", []).append(dict(att))
    for rep in incoming.get("reprints", []) or []:
        if rep.get("link"):
            host.setdefault("reprints", []).append(dict(rep))
    # A development labelled 'initiative' by any report is initiative content.
    if incoming.get("tier") == "initiative" and host.get("tier") != "initiative":
        host["tier"] = "initiative"
    if (incoming.get("effective_signal") or 0) > (host.get("effective_signal") or 0):
        for key in ("signal_score", "effective_signal", "sentiment", "type", "signal_level"):
            if key in incoming:
                host[key] = incoming[key]
    # Keep the earliest coverage — that is when the development happened.
    inc_date, host_date = incoming.get("date") or "", host.get("date") or ""
    if inc_date and host_date and inc_date < host_date:
        host["date"] = inc_date
    host["cluster_size"] = (host.get("cluster_size") or 1) + 1
    leans = set()
    for name in [host.get("source", "")] + [a.get("source", "") for a in host.get("attestations", [])]:
        sp = _profile_for(name, source_profiles)
        if sp:
            leans.add(sp.get("lean", "unknown"))
    if len(leans) >= 2 and not host.get("cross_attestation_bonus"):
        host["cross_attestation_bonus"] = True
        host["effective_signal"] = round((host.get("effective_signal") or 0) + 2, 1)


ARCHIVE_SIM_THRESHOLD = 0.55      # stricter than clustering: a false merge deletes an event
PARAPHRASE_SIM = 0.45             # W2: character n-gram bar for a retelling; measured in the gap
                                  # between same-story (0.47+) and unrelated (p99 0.29) pairs
ARCHIVE_DEDUP_WINDOW_HOURS = 24 * 8
ARCHIVE_DEDUP_MAX_PASSES = 4
LLM_PARAPHRASE_FOLD = 0          # W7: off by default — the fold deletes rows, so it wakes up
                                 # only after tools/measure-paraphrase-fold.py measures the
                                 # false-merge rate against the live archive and it comes back clean
LLM_PARAPHRASE_WINDOW_HOURS = 72  # W7: candidate-group window (a live site: ~36 groups/day)
LLM_PARAPHRASE_MIN_SHARED = 2     # W7: rare entities two rows must share to be candidates (~9/day)
# The lower tier, measured on the live archive of 2026-12-02 (427 rows, 7 trackers). One wave of
# settler church arsons put ~30 rows on one tracker and almost no pair of them reached 0.55: the
# phrasings differ in verb and word order, and IDF works against a flood because the flood itself
# makes every church word common in that tracker's own week. Those pairs sit between 0.40 and 0.52.
# With ARCHIVE_GATE_WORDS = 2 (ARCHIVE_GATE_SIM 0.40) the whole archive goes 427 -> 392 rows, and the
# annexation tracker 86 -> 77. Reading every one of those 9 folds: five are re-phrasings of one
# attack ("3 West Bank churches attacked by settlers overnight; Huckabee decries 'Israeli
# terrorists'" and "Settlers torch West Bank churches, monastery; Huckabee urges arrest"), which is
# exactly what the plain rule misses. Four are not phrasings at all: "Vatican condemns Israeli
# settler attacks on West Bank churches" folded "Switzerland condemns 'all forms' of violence", and
# "Israel condemns extremist settler attacks targeting churches" folded the attack itself.
# The tier costs the difference between *an event* and *a statement about it*, and between two
# states' statements — which words cannot tell apart, because both rows say "churches" and
# "attacks". The signal that would decide it is who acted, and the archive does not store actors:
# a row carries a publisher, not a subject. So the tier is shipped off (ARCHIVE_GATE_WORDS = 0):
# the mechanism and the measurement are here for a site whose editor wants the trade, and this
# deployment does not take it. Judge any change with `python tools/check-archive-dedupe.py`.
ARCHIVE_GATE_SIM = 0.40
ARCHIVE_GATE_WORDS = 0
# The lower tier needs shared story words, and a statement about an event shares them with the
# event: "three churches set ablaze" and "a bishop condemns the arson" are both about churches and
# both carry the tracker's own vocabulary. The verdict already separates them, so the tier that
# trades precision for coverage does not also trade away the initiative/context line. This is a
# rule and not a tuning knob for the same reason a context verdict cannot be major: what counts as
# the process and what counts as its background is decided once, in the classifier, and a site
# turning up a folding threshold is not re-deciding it.
ARCHIVE_GATE_TIERS = True
# How long the pipeline keeps an event row in its own memory, and how many rows per tracker it
# publishes. --daily classifies a MAX_AGE_DAYS window; before these existed, that window was also
# the archive, so every night the published history lost everything older than it. Measured on the
# 2026-12-02 daily: 427 published rows became 151, and one tracker's history went from eight days
# to six. A fetch window is a fetch, not a memory — see engine/docs/invariants.md.
ARCHIVE_RETENTION_DAYS = 45
# The published archive is what a reader's browser downloads and what functions/s/[id].js renders
# into HTML, so it is capped even though the local memory keeps more. 200 newest rows per tracker is
# roughly today's largest archive times four; the cap is reported in health, never silent.
ARCHIVE_PUBLISH_ROWS = 200
# A row may only join a group if it also resembles every row already in it, as a fraction of the
# similarity threshold. 0 turns the guard off and returns to comparing merged token bags alone.
ARCHIVE_CHAIN_FLOOR = 0.6


def _archive_terms(keywords):
    """This tracker's own vocabulary, as matched tokens. None when there is no config to ask.

    Only single-word keywords count. Measured on the 20-point plan archive: its keyword list contains
    the phrase "stabilization force", and treating that as generic vocabulary refused the pair
    "Israel greenlights Gaza stabilization force" / "Israel approves 'initial pilot' deployment of
    Gaza stabilization force" — one decision, two outlets. A multi-word keyword names a *thing*, and
    naming the same thing in two rows is evidence. A single-word keyword ("gaza", "settler",
    "annexation") is what every row of that tracker contains, and resolves nothing.
    """
    if not keywords:
        return None
    terms = set()
    for kw in keywords:
        if len(str(kw).split()) != 1:
            continue
        for tok in _event_tokens(kw):
            if len(tok) >= 4:
                terms.add(tok)
    return terms or None


def _story_tokens(doc, terms):
    """The words that carry one development, as opposed to the words a tracker always contains.

    Excluded: proper nouns, which belong to `ents` where the entity gate already weighs them, and
    anything matching this tracker's own keyword list — compared on a five-character stem, because
    "settlements" and "settlement", "settlers" and "settler" are one term in different numbers.
    """
    if terms is None:
        return set()
    keep = set()
    for tok in doc["toks"]:
        if len(tok) < 4 or tok in doc["ents"]:
            continue
        if any(tok.startswith(t[:5]) or t.startswith(tok[:5]) for t in terms):
            continue
        keep.add(tok)
    return keep


def _group_doc(idxs, docs):
    """The combined identity of everything folded into one archive row.

    Phrasings chain: "Israel approves 'pilot' deployment of Gaza stabilisation force"
    matches the survivor at 0.58, while "Israel says it will accept international force in
    Gaza" only matches at 0.43 against that survivor's headline — but clears the bar
    against the pair of headlines taken together. A row that carries the token sets of
    everything it absorbed is what folds five reports of one decision into one row instead
    of three.
    """
    return {"toks": set().union(*[docs[i]["toks"] for i in idxs]),
            "wide": set().union(*[docs[i].get("wide") or docs[i]["toks"] for i in idxs]),
            "ents": set().union(*[docs[i]["ents"] for i in idxs]),
            "norm": docs[idxs[0]]["norm"]}


def _docs_alike(ga, gb, docs, wt, threshold, terms=None, tiers=None):
    """May these two groups be folded into one development?

    The group comparison merges token bags, which is what lets one development swallow a *different*
    one printed the same day. Measured on the live archive of 2026-12-01 at a threshold of 0.45:
    "Board of Peace briefs Trump on Gaza plan progress" and "Israel approves pilot entry of foreign
    forces into Gaza to disarm Hamas" are two happenings; the compound headline "Board of Peace
    officials brief Trump as Israel approves deployment of foreign forces" is similar to each of them,
    and a merged token bag lets it bridge the two into one row.

    So the merged bags must be similar **and** no member of one group may be unrelated to a member of
    the other: a cross-pair under ARCHIVE_CHAIN_FLOOR x threshold says the two groups hold rows that
    are not the same development, however alike their combined vocabulary looks.
    """
    sim = _doc_sim(_group_doc(ga, docs), _group_doc(gb, docs), wt)
    bar = threshold
    if sim < threshold:
        # The lower tier, which needs evidence the plain tier does not: shared story words.
        gate, need = ARCHIVE_GATE_SIM, ARCHIVE_GATE_WORDS
        if terms is None or need <= 0 or gate <= 0 or sim < gate:
            return False
        if ARCHIVE_GATE_TIERS and tiers:
            ta = tiers.get(min(ga))
            tb = tiers.get(min(gb))
            if ta and tb and ta != tb:
                return False
        group_a, group_b = _group_doc(ga, docs), _group_doc(gb, docs)
        if len(_story_tokens(group_a, terms) & _story_tokens(group_b, terms)) < need:
            return False
        bar = gate
    floor = bar * ARCHIVE_CHAIN_FLOOR
    if floor <= 0:
        return True
    for i in ga:
        for j in gb:
            if _doc_sim(docs[i], docs[j], wt) < floor:
                return False
    return True


def _dedupe_events(events, source_profiles=None, threshold=None, window_hours=None, kw_terms=None):
    """Resolve one development once per archive, oldest coverage as the survivor.

    Two properties this has to have, both learned from the live archive:
    - **fold every pair a pass can fold.** One story, thirty outlets: on 2026-12-01 the annexation
      tracker published 42 rows for one wave of settler church arsons and its reactions, and the
      archive rule folding one pair per pass could undo four of them per run. A pass now takes every
      pair it accepts — a group joins one fold per pass, so chains still wait for the re-weighted
      sweep that follows.
    - **iterate to a fixed point.** IDF weights are computed over the rows in front of them, so
      duplicate phrasings drag each other's weight down; once the first fold removes them, the same
      rule finds pairs the first pass missed (measured: passes of 3 then 0 on the Gaza tracker).
      One pass is not enough.
    - **merge groups, not rows**, so an absorbed phrasing keeps counting towards the survivor (see
      _group_doc) — but only when no member of one group is unrelated to a member of the other, which
      is what a merged token bag hides (see _docs_alike).
    - **let a lower bar apply only when the shared words are the story** (see ARCHIVE_GATE_SIM): with
      `kw_terms`, this tracker's own keyword list, words that every row of this tracker would contain
      stop counting as evidence, and a pair at 0.40 may fold when it shares two words outside that
      vocabulary. Without `kw_terms` the lower tier is off — guessing which words are generic to a
      subject the code does not know is how false merges get made.

    The threshold stays at 0.55 for a reason: at 0.50 the rule merged "Kazakhstan's
    pharmaceutical ambitions could shape Israel's next chapter in the Abraham Accords"
    with "Kazakhstan seeks higher oil output capacity estimate ahead of 2027 OPEC+ quota"
    — one word shared, two different developments. Judge any change with
    `python tools/check-archive-dedupe.py`.
    """
    if len(events) < 2:
        return events, 0
    # Read the site's numbers at call time. A default argument is evaluated once, at import, so
    # `site.json tuning` would move the constant and this function would keep working to the old
    # one — the trap `tools/check-tuning.py` now looks for by name.
    if threshold is None:
        threshold = ARCHIVE_SIM_THRESHOLD
    if window_hours is None:
        window_hours = ARCHIVE_DEDUP_WINDOW_HOURS
    terms = _archive_terms(kw_terms)
    docs = [_ev_doc(e) for e in events]
    tiers = {i: (e.get("tier") or "initiative") for i, e in enumerate(events)}
    groups = [[i] for i in sorted(range(len(events)),
                                 key=lambda i: events[i].get("date") or "")]
    merged = 0
    for _ in range(ARCHIVE_DEDUP_MAX_PASSES):
        keys = sorted(range(len(groups)),
                      key=lambda k: min(events[i].get("date") or "" for i in groups[k]))
        df = collections.Counter()
        for k in keys:
            df.update(_group_doc(groups[k], docs)["toks"])
        n = max(len(keys), 1)

        def wt(term, _df=df, _n=n):
            return 1.0 / (1.0 + _df[term] / _n)

        used = set()
        folded_any = False
        for a in range(len(keys)):
            for b in range(a + 1, len(keys)):
                ka, kb = keys[a], keys[b]
                if ka in used or kb in used:
                    continue
                dates = [events[i].get("date") or "" for i in groups[ka] + groups[kb]]
                if _hours_between(min(dates), max(dates)) > window_hours:
                    continue
                if not _docs_alike(groups[ka], groups[kb], docs, wt, threshold,
                                   terms=terms, tiers=tiers):
                    continue
                # A group joins one fold per pass. Chains are what the next re-weighted sweep is
                # for: A~B and B~C may be true while A~C is not, and folding all three in one pass
                # would decide by the order the pairs were enumerated.
                used.update((ka, kb))
                host = events[groups[ka][0]]
                for j in groups[kb]:
                    _absorb_event(host, events[j], source_profiles)
                    merged += 1
                groups[ka].extend(groups[kb])
                groups[kb] = []
                folded_any = True
        if not folded_any:
            break
        groups = [g for g in groups if g]
    kept = [events[g[0]] for g in groups]
    kept.sort(key=lambda e: e.get("date") or "", reverse=True)
    return kept, merged


def _carry_quiet_solutions(data, existing, cat_map=None):
    """Solutions with nothing new this week ride forward into the new payload (daily only), so their
    long-term memory — milestones, weekly history, longTerm — survives the weekly overwrite. They stay
    out of activeSolutions, so a reader does not see a tracker with no news, but the history is not
    deleted with the week. Their frame is restated from config on the way, like everything else that
    is carried rather than built.
    """
    new_ids = {s["id"] for s in data["solutions"]}
    carried = []
    for old_sol in existing.get("solutions", []):
        if old_sol["id"] in new_ids:
            continue
        row = dict(old_sol)
        row["events"] = []
        _apply_frame(row, (cat_map or {}).get(old_sol["id"]))
        data["solutions"].append(row)
        carried.append(old_sol["id"])
    return carried


# ── W7: LLM-confirmed folding of word-divergent retellings ────────────────
# The token rule folds reprints that share words (W2's character pass, the archive's
# _dedupe_events). Measured on a live archive (2026-12-17): the duplication that
# remains is the word-divergent kind — one development retold with different wording, a G20 speech
# carried as 18 rows over three days — which no word-overlap bar catches without also catching
# topic chains ("West Bank" split into west+bank chains 15 unrelated rows). So W7 asks the model
# once per candidate group whether the headlines are one discrete event, and folds only a clear yes.
#
# It is OFF by default (LLM_PARAPHRASE_FOLD = 0). The fold deletes rows, so it wakes up only after
# tools/measure-paraphrase-fold.py measures the false-merge rate against the live archive and it
# comes back clean. Two guards keep it conservative even when on: mixed reporting+opinion groups are
# reactions, not retellings, and stay put (audit 33); and a group folds only on "same", never maybe.

def _paraphrase_candidate_groups(events, window_hours=None, min_shared=None):
    """Candidate story groups the token rule left apart: events inside the window that share
    enough rare entities. "Rare" is an entity not common across this bucket, so a topic word every
    row carries does not chain a group together. Returns lists of event indices, each 2+."""
    window_hours = LLM_PARAPHRASE_WINDOW_HOURS if window_hours is None else window_hours
    min_shared = LLM_PARAPHRASE_MIN_SHARED if min_shared is None else min_shared
    n = len(events)
    if n < 2:
        return []
    ents = [_event_entities(f"{_ev_plain_text(ev)} {ev.get('snippet') or ''}") for ev in events]
    df = collections.Counter()
    for e in ents:
        df.update(e)
    common = {w for w, v in df.items() if v > max(2, 0.25 * n)}
    rare = [{w for w in e if w not in common} for e in ents]

    def _dt(ev):
        try:
            return datetime.fromisoformat(str(ev.get("date") or "").replace("Z", "+00:00"))
        except Exception:
            return None
    dates = [_dt(ev) for ev in events]

    parent = list(range(n))
    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for i in range(n):
        for j in range(i + 1, n):
            if dates[i] and dates[j]:
                if abs((dates[i] - dates[j]).total_seconds()) / 3600 > window_hours:
                    continue
            if len(rare[i] & rare[j]) >= min_shared:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[rj] = ri
    buckets = collections.defaultdict(list)
    for i in range(n):
        buckets[find(i)].append(i)
    return [g for g in buckets.values() if len(g) >= 2]


def _llm_confirm_paraphrase(group):
    """One ask per group: are these headlines one discrete event? True only on a clear yes —
    the high bar is the point, because a false merge deletes an event."""
    titles = [t for t in (_ev_plain_text(ev) for ev in group) if t]
    if len(titles) < 2:
        return False
    listing = "\n".join(f"- {t}" for t in titles)
    msgs = [
        {"role": "system", "content": "You decide whether news headlines describe the same discrete "
                                      "event. Answer with one JSON object and nothing else."},
        {"role": "user", "content": "These headlines may or may not be one event. Headlines about the "
                                    "same topic, place or person are NOT automatically the same event. "
                                    "Reply {\"same\": true} only if every headline describes the one "
                                    "discrete development; {\"same\": false} if they are different "
                                    "events or a mix of them.\n\n" + listing},
    ]
    result = _llm_chat(msgs, max_tokens=200, timeout=60)
    if isinstance(result, dict):
        return result.get("same") is True
    return False


def _llm_paraphrase_pass(events, source_profiles=None):
    """W7: fold the word-divergent retellings the token rule misses. Returns (events, folded).
    Off by default (LLM_PARAPHRASE_FOLD); when off, events are returned untouched and no model is
    asked. The oldest row of a confirmed group survives and absorbs the rest (_absorb_event), so
    attestations and coverage are kept, not lost."""
    if not LLM_PARAPHRASE_FOLD:
        return events, 0
    groups = _paraphrase_candidate_groups(events)
    if not groups:
        return events, 0
    folded = 0
    drop = set()
    for group in groups:
        gev = [events[i] for i in group]
        if {ev.get("type") for ev in gev} & {"opinion", "analysis"}:
            continue                              # reactions stay put (audit 33)
        if not _llm_confirm_paraphrase(gev):
            continue
        gev_sorted = sorted(gev, key=lambda ev: ev.get("date") or "")
        host = gev_sorted[0]
        for ev in gev_sorted[1:]:
            if id(ev) in drop:
                continue
            _absorb_event(host, ev, source_profiles)
            drop.add(id(ev))
            folded += 1
    if not folded:
        return events, 0
    return [ev for ev in events if id(ev) not in drop], folded


def _merge_daily_archive(data, existing, kw_terms=None, source_profiles=None, now=None):
    """Put the archive back into a daily run.

    --daily fetches a MAX_AGE_DAYS window, classifies it and writes what it found. That made the
    window the archive: every night the published history lost every row older than seven days.
    Measured on the 2026-12-02 run, the seven trackers went 427 rows -> 151, and the annexation
    tracker's history went from six days of dates to five. Readers open an archive page and find
    yesterday's news gone, and `functions/s/<id>` — which a crawler indexes by date — loses rows
    overnight. `engine/docs/invariants.md` says `events[]` is the archive and the payload is a view
    of it; a fetch window is not a memory.

    So the window's rows are merged into what is already published, resolved by the same rule the
    archive uses (the same development re-fetched on a later day must not become two rows), and
    then anything older than ARCHIVE_RETENTION_DAYS is dropped. Bounded growth, not amnesia.
    """
    if not existing or not existing.get("solutions"):
        return data
    by_id = {s.get("id"): s for s in existing.get("solutions", []) if s.get("id")}
    stats = {"carried": 0, "folded": 0, "expired": 0, "solutions": 0}
    for sol in data.get("solutions", []):
        prev = by_id.get(sol.get("id"))
        if not prev:
            continue
        carry = [e for e in (prev.get("events") or []) if isinstance(e, dict)]
        if not carry:
            continue
        before = len(sol.get("events") or [])
        sol["events"] = list(sol.get("events") or []) + carry
        sol["events"], folded = _dedupe_events(sol["events"], source_profiles,
                                               kw_terms=(kw_terms or {}).get(sol.get("id")))
        sol["events"], w7fold = _llm_paraphrase_pass(sol["events"], source_profiles)
        folded += w7fold
        stats["carried"] += len(sol["events"]) - before + folded
        stats["folded"] += folded
        stats["solutions"] += 1
        sol["initiativeCount"] = sum(1 for ev in sol["events"] if ev.get("tier") == "initiative")
        sol["contextCount"] = len(sol["events"]) - sol["initiativeCount"]

    # Expiry, across every solution in the payload — including a quiet tracker that
    # _carry_quiet_solutions copied whole, whose rows are by definition older.
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=ARCHIVE_RETENTION_DAYS)).strftime("%Y-%m-%d")
    for sol in data.get("solutions", []):
        keep = []
        for ev in sol.get("events") or []:
            if (ev.get("date") or "")[:10] >= cutoff:
                keep.append(ev)
            else:
                stats["expired"] += 1
        sol["events"] = sorted(keep, key=lambda e: e.get("date", ""), reverse=True)
        sol["keyMetric"] = _developments_metric(sol["events"])
        # Recomputed after expiry, not before: a card that says "12 developments" over 9 rows is a
        # card nobody trusts, and the counts used to be written while the doomed rows were still in
        # the list.
        sol["initiativeCount"] = sum(1 for ev in sol["events"] if ev.get("tier") == "initiative")
        sol["contextCount"] = len(sol["events"]) - sol["initiativeCount"]
    if stats["carried"] or stats["expired"]:
        print(f"  \u231b archive merged back into the daily payload: {stats['carried']} row(s) carried "
              f"from the published archive ({stats['folded']} folded as re-reports), "
              f"{stats['expired']} older than ARCHIVE_RETENTION_DAYS = {ARCHIVE_RETENTION_DAYS} dropped")
    global _ARCHIVE_MERGE
    _ARCHIVE_MERGE = stats
    return data


def _merge_with_existing(data, existing, ai_phases=None, narratives=None, stakeholders=None,
                         source_profiles=None, cat_map=None, kw_terms=None):
    """Merge new events into existing solutions, preserving narrative.longTerm."""
    
    # Merge events. This used to dedupe on the exact English headline, which meant the
    # same development reported by five outlets in five phrasings became five events -
    # 9% of the published archive was repeat rows and the real number on the card was
    # unknowable. Now: append, then resolve with the same rule clustering uses.
    merged_total = 0
    for sol in existing.get("solutions", []):
        sol_id = sol["id"]
        for new_sol in data["solutions"]:
            if new_sol["id"] == sol_id:
                sol["events"].extend(new_sol.get("events", []))
        sol["events"], merged = _dedupe_events(sol.get("events", []), source_profiles,
                                               kw_terms=(kw_terms or {}).get(sol_id))
        sol["events"], w7fold = _llm_paraphrase_pass(sol["events"], source_profiles)
        merged += w7fold
        merged_total += merged
        sol["initiativeCount"] = sum(1 for ev in sol["events"] if ev.get("tier") == "initiative")
        sol["contextCount"] = len(sol["events"]) - sol["initiativeCount"]
    if merged_total:
        print(f"  🔗 Event resolution on merge: {merged_total} repeat report(s) folded into existing events")
    
    # Add new solutions
    existing_ids = {s["id"] for s in existing["solutions"]}
    for new_sol in data["solutions"]:
        if new_sol["id"] not in existing_ids:
            existing["solutions"].append(new_sol)
    
    # Update phases, directions, narratives
    for sol in existing["solutions"]:
        sol["events"].sort(key=lambda e: e.get("date", ""), reverse=True)
        
        _apply_frame(sol, (cat_map or {}).get(sol["id"]))

        if ai_phases and sol["id"] in ai_phases and sol.get("frame") != "facet":
            sol["phaseIndex"] = min(ai_phases[sol["id"]], len(sol["phases"]) - 1)
        
        sol["direction"] = compute_direction(sol["events"])
        sol["keyMetric"] = _developments_metric(sol["events"])
        # summary: extract English text if trilingual dict
        if sol["events"]:
            _sev = sol["events"][0]
            _st = _sev.get("text", "")
            sol["summary"] = _st[WORK_LANG] if isinstance(_st, dict) else _st
            # (was: sol["events"] = sol["events"][1:]) — same archive-eating bug as in the
            # build path: the summary is not rendered, so the popped event was simply lost.
        
        # Use the freshly generated narrative when available; only keep the
        # existing one (fast mode without --narrative) when nothing was generated.
        existing_narrative = sol.get("narrative")
        if narratives and sol["id"] in narratives:
            new_narrative = narratives[sol["id"]]
            if not new_narrative.get("longTerm") and existing_narrative:
                # Generated narrative missing longTerm — keep the old one
                new_narrative["longTerm"] = existing_narrative.get("longTerm")
            sol["narrative"] = new_narrative
        elif existing_narrative:
            # Fast mode: keep existing narrative intact
            sol["narrative"] = existing_narrative
        
        sol["confidence"] = _evidence_confidence(sol["events"])
        if stakeholders and sol["id"] in stakeholders:
            sol["stakeholders"] = stakeholders[sol["id"]]
    
    # Recompute momentum
    all_solutions = existing["solutions"]
    active_ids = [s["id"] for s in all_solutions if s.get("events")]
    existing["activeSolutions"] = active_ids
    
    counts = {"advancing": 0, "stable": 0, "stalling": 0}
    for s in all_solutions:
        counts[s["direction"]] += 1
    
    # Keep top 8 active solutions; keep inactive ones (carried-over long-term
    # memory, no events this week) so they aren't dropped between daily runs.
    active_sols = [s for s in all_solutions if s.get("events")]
    inactive_sols = [s for s in all_solutions if not s.get("events")]
    active_sols.sort(key=lambda s: len(s.get("events", [])), reverse=True)
    existing["solutions"] = active_sols[:8] + inactive_sols
    existing["activeSolutions"] = [s["id"] for s in active_sols[:8]]
    
    m_dir, m_label, momentum_summary = _momentum(counts)
    existing["overallMomentum"] = {
        "direction": m_dir, "label": m_label,
        "summary": momentum_summary,
    }
    existing["meta"] = _site_meta()      # identity travels with the data, never in the renderer
    existing["lastUpdated"] = datetime.now(timezone.utc).isoformat()
    existing["source"] = "ai-analyzer-prod"
    existing["aiVersion"] = SCRIPT_VERSION
    existing["feedCount"] = data.get("feedCount") or len(load_rss_feeds())
    return existing


def _save_stage(name, data):
    """Save an intermediate pipeline stage to staging/ for debugging."""
    path = os.path.join(STAGING_DIR, f"{name}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    print(f"  💾 Staged → {os.path.relpath(path)}")


def _load_existing_data():
    if not os.path.exists(DATA_JSON_FILE):
        return None
    target = DATA_JSON_FILE
    try:
        with open(target, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _print_summary(data, articles_count, elapsed):
    print(f"\n✓ Done in {elapsed:.1f}s")
    print(f"  {articles_count} articles → {len(data['solutions'])} solutions")
    print(f"  Momentum: {data['overallMomentum']['label']}")
    for sol in data["solutions"]:
        d = "🟢" if sol["direction"] == "advancing" else "🟤" if sol["direction"] == "stalling" else "🟡"
        rung = sol.get("phaseIndex")
        if isinstance(rung, int) and sol.get("phases"):
            phase_raw = sol["phases"][rung]
            phase = phase_raw.get(WORK_LANG, str(phase_raw)) if isinstance(phase_raw, dict) else phase_raw
        else:
            phase = "(facet — no stages)"
        has_narrative = "📖" if sol.get("narrative") else ""
        name = sol['name'].get(WORK_LANG, str(sol['name'])) if isinstance(sol['name'], dict) else sol['name']
        print(f"  {sol['icon']} {name:35s} {sol['direction']:10s} {d} {sol['keyMetric']['value']} events → {phase} {has_narrative}")


# Global reference for fallback classifier
all_kws = {}
source_profiles = {}


def main():
    import argparse
    parser = argparse.ArgumentParser(description="papertrail — a news tracker that publishes a page")
    parser.add_argument("--fast", action="store_true", help="Hourly fast run")
    parser.add_argument("--daily", action="store_true", help="Daily full run")
    parser.add_argument("--narrative", action="store_true", help="Force narrative rewrite")
    parser.add_argument("--categories", type=str, nargs="*", help="Inject custom categories")
    parser.add_argument("--skip-upload", action="store_true", help="Skip Cloudflare deploy")
    parser.add_argument("--translations-out", metavar="FILE",
                        help="with --translations: write the same answer as JSON, including every entry the "
                             "selection names")
    parser.add_argument("--dry-run", action="store_true", help="Print output JSON")
    parser.add_argument("--fetch-only", action="store_true", help="Only fetch RSS, skip AI")
    parser.add_argument("--review-taxonomy", action="store_true", help="Propose taxonomy")
    parser.add_argument("--research-categories", action="store_true", help="Research categories")
    parser.add_argument("--apply-research", action="store_true", help="Apply research to categories.json")
    parser.add_argument("--status", action="store_true", help="Show lock/update status")
    parser.add_argument("--probe-feeds", metavar="FILE", help="fetch one candidate feed set and report what it gives; nothing is classified, published or remembered")
    parser.add_argument("--probe-json", metavar="FILE", help="where to write the probe report")
    parser.add_argument("--corpus-status", action="store_true",
                      help="what the shared corpus holds, and what each feed last did")
    parser.add_argument("--settings", action="store_true",
                      help="print who this site is, which knobs exist, which are set and what the "
                           "engine made of site.json; nothing is locked, asked or written")
    parser.add_argument("--translations", action="store_true",
                        help="ask the translation cache what it holds, or drop the entries matching a term; "
                             "takes no lock, asks no model, runs no pipeline")
    parser.add_argument("--term", metavar="WORD", help="with --translations: cached decisions whose source "
                                                       "or answer contains this word")
    parser.add_argument("--lang", metavar="CODE", help="with --translations: one published language only")
    parser.add_argument("--stale-config", action="store_true",
                        help="with --translations: the decisions made under an ask this site no longer has")
    parser.add_argument("--unlabelled", action="store_true",
                        help="with --translations: the decisions written before entries carried a label, so "
                             "their rules are unknown — neither current nor superseded, and selectable only "
                             "here")
    parser.add_argument("--drop", action="store_true",
                        help="with --translations: actually remove what matched. Without it nothing is "
                             "removed, so a term can be asked about before it is acted on")
    parser.add_argument("--settings-out", metavar="FILE",
                      help="where to write the settings report as JSON, so a settings page can read it "
                           "without untangling the run's own preamble from stdout")
    parser.add_argument("--find-feeds", metavar="FILE", help="read a JSON list of publisher pages and report the feeds those pages advertise")
    parser.add_argument("--find-feeds-out", metavar="FILE", help="where to write the candidates file (a JSON list of [name, url] rows, ready for --probe-feeds)")
    parser.add_argument("--propose-categories-from", metavar="REPORT", help="propose the trackers a new site should follow, from a probe report")
    parser.add_argument("--subject", metavar="TEXT", help="what the new site is about, for the proposal ask")
    parser.add_argument("--categories-out", metavar="FILE", help="where to write the proposed categories.json")
    args = parser.parse_args()

    if args.find_feeds:
        found = find_feeds(args.find_feeds, out_json=args.find_feeds_out)
        if found is None:
            sys.exit(2)
        if not found["feeds"]:
            print("\n\u274c none of those pages advertised or hinted at a feed", file=sys.stderr)
            sys.exit(5)
        sys.exit(0)

    if args.propose_categories_from:
        if not args.subject:
            print("\u274c --propose-categories-from needs --subject", file=sys.stderr)
            sys.exit(2)
        got = propose_trackers_from_probe(args.propose_categories_from, args.subject,
                                          args.categories_out)
        sys.exit(0 if got else 4)

    # A probe is asked before a site exists, so it must not need one: no lock, no payload, no
    # seen-store. It answers one question and leaves.
    _note_unread_env()

    if args.corpus_status:
        sys.exit(cmd_corpus_status())

    if args.translations:
        # A question about one cache file: like --settings and --status it takes no site lock, opens no
        # corpus and never joins the endpoint queue.
        sys.exit(drop_translations(term=args.term, lang=args.lang, stale_config=args.stale_config,
                                   unlabelled=args.unlabelled,
                                   apply_changes=args.drop, out_json=args.translations_out))

    if args.settings:
        sys.exit(cmd_settings(args.settings_out))

    if args.probe_feeds:
        report = probe_feeds(args.probe_feeds, out_json=args.probe_json)
        if report is None:
            sys.exit(2)
        if not report["answered"]:
            print("\n\u274c none of these feeds gave a single item \u2014 there is no evidence base to build a site on.", file=sys.stderr)
            sys.exit(3)
        sys.exit(0)
    
    # ── Status mode ──
    if args.status:
        if os.path.exists(LOCK_FILE):
            with open(LOCK_FILE, "r", encoding="utf-8") as f:
                lock_data = json.load(f)
            age = int(time.time() - lock_data.get("heartbeat_at", 0))
            alive, _pid_i, _stage, _age = _lock_holder_state(lock_data)
            if alive is False:
                state = ("⚠️ the process behind this lock is GONE — nothing is running. The next run "
                         "takes the lock at once rather than waiting for the stale window.")
            elif age > LOCK_STALE_THRESHOLD:
                state = ("⚠️ STALE (no heartbeat inside the window, but the process still answers) "
                         "— it is working, slowly")
            else:
                state = "✓ active"
            if alive is None:
                state += " — note: the lock holds no pid, so liveness could not be checked"
            print(f"Lock: {lock_data.get('mode','?')} | PID: {lock_data.get('pid','?')} | "
                  f"Stage: {lock_data.get('stage','?')} | Last heartbeat: {age}s ago {state}")
        else:
            print("No lock file — no update running")
        if ENDPOINT_LOCK_OFF:
            print("Endpoint queue: switched off (PT_ENDPOINT_LOCK=off)")
        else:
            lines = endpoint_status_lines()
            if lines:
                print("Endpoint queue (this checkout):")
                print("\n".join(lines))
            else:
                print("Endpoint queue: free")
        return
    
    global all_kws, source_profiles
    
    cat_map, all_ids, core_ids, all_kws = load_categories()
    print(f"\U0001f4c5 Loaded {len(all_ids)} categories ({len(core_ids)} core)")
    
    stakeholders = load_stakeholders()
    if stakeholders:
        print(f"\U0001f464 Loaded {len(stakeholders)} stakeholder groups")
    
    source_profiles = load_source_profiles()
    if source_profiles:
        print(f"\U0001f4c4 Loaded {len(source_profiles)} source profiles")
    
    global PROMPTS
    PROMPTS = load_prompts()

    _load_translation_cache()
    _load_seen_store()
    
    # ── Research mode ──
    if args.research_categories:
        print("\n🔬 Researching categories...")
        articles = fetch_all_feeds(age_hours=None)
        if not articles:
            return
        researched = research_all_categories(articles, cat_map)
        
        print("\n--- RESEARCH RESULTS ---")
        for r in researched:
            old = cat_map.get(r["id"], {})
            changed = old.get("description") != r["description"] or old.get("phases") != r["phases"]
            status = "🔄" if changed else "✓"
            print(f"\n  {status} {r['icon']} {r['name']}")
            if old.get("description") != r["description"]:
                print(f"     desc: {old.get('description', 'N/A')}")
                print(f"    →    {r['description']}")
            if old.get("phases") != r["phases"]:
                old_p = [p.get(WORK_LANG, p) if isinstance(p, dict) else p for p in old.get('phases', [])]
                new_p = [p.get(WORK_LANG, p) if isinstance(p, dict) else p for p in r.get('phases', [])]
                print(f"     phases: {', '.join(old_p)}")
                print(f"    →      {', '.join(new_p)}")
        
        if args.apply_research:
            with open(CATEGORIES_FILE, "w", encoding="utf-8") as f:
                json.dump(researched, f, indent=2, ensure_ascii=False)
            print(f"\n✓ Applied to {CATEGORIES_FILE}")
        else:
            preview = CATEGORIES_FILE.replace(".json", "-researched.json")
            with open(preview, "w", encoding="utf-8") as f:
                json.dump(researched, f, indent=2, ensure_ascii=False)
            print(f"\n✓ Preview saved to {preview}")
        return
    
    # Determine mode
    if args.fast:
        mode = "fast"
        age_hours = FAST_AGE_HOURS
    elif args.daily or (not args.fast):
        mode = "daily"
        age_hours = None
    else:
        mode = "fast"
        age_hours = FAST_AGE_HOURS
    
    _who = (load_site().get("name") or {}).get(WORK_LANG) or "unnamed site"
    print(f"\n{'🚀' if mode == 'daily' else '⚡'} papertrail · {_who} · {mode.upper()} mode\n")
    
    # ── Acquire lock (fast waits for daily) ──
    if not acquire_lock(mode):
        return  # fast skipped — daily is running
    
    # Inject custom categories
    if args.categories:
        print("✨ Injecting custom categories:")
        for cat in args.categories:
            parts = cat.split(":", 2)
            if len(parts) >= 2:
                cat_id, name = parts[0], parts[1]
                desc = parts[2] if len(parts) == 3 else f"{name} news"
                inject_category(cat_map, cat_id, name, desc)
            all_ids = list(cat_map.keys())
            all_kws = {c["id"]: c.get("keywords", []) for c in cat_map.values() if c.get("keywords")}
    
    start = time.time()
    
    # Load existing data (long-term memory for the narrative; NOT handed to the
    # classifier - see the note at _make_classifier_prompt).
    existing_data = _load_existing_data()

    # 1. Fetch RSS
    _write_heartbeat(os.getpid(), mode, "fetching_rss")
    if age_hours is not None:
        print(f"  [fast] fetching last {age_hours}h")
    else:
        print(f"  [daily] fetching last {MAX_AGE_DAYS}d")
    articles = fetch_all_feeds(age_hours=age_hours, skip_seen=(age_hours is not None))
    if not articles:
        print("No articles found.")
        # An empty fetch is a result, and the last run's report must not be left standing as if it were
        # this one's: a night of 429s would otherwise read as a quiet news day in the one file that is
        # supposed to tell those apart.
        _empty_fetch_health(mode, start, args.skip_upload, fetch_only=args.fetch_only)
        release_lock(mode)
        return
    _save_stage("articles", articles)
    print(f"  → {len(articles)} articles fetched")
    
    # 2. Build classifier prompt
    # No solution_contexts here on purpose: feeding each tracker its own recent
    # headlines makes a mislabelled bucket recruit more of the same (measured - the
    # "Two-State Solution" bucket filled with 11 stories about a UN rapporteur stuck
    # at a Costa Rica airport, and replaying those through the classifier with context
    # reproduced the same wrong category 8 times out of 8).
    system_prompt, valid_ids = _make_classifier_prompt(cat_map)
    
    # Taxonomy review mode
    if args.review_taxonomy:
        core_cats = [c for c in cat_map.values() if c.get("core", False)]
        print(f"\n🔍 Proposing taxonomy from {len(articles)} articles...")
        taxonomy = propose_taxonomy(articles, core_cats=core_cats)
        if taxonomy and "categories" in taxonomy:
            with open(TAXONOMY_FILE, "w", encoding="utf-8") as f:
                json.dump(taxonomy, f, indent=2, ensure_ascii=False)
            print(f"\n✓ Taxonomy saved to {TAXONOMY_FILE}")
            for cat in taxonomy["categories"]:
                print(f"  {cat.get('icon', '📌')} {cat['id']:25s} → {cat['name']}")
        return
    
    # 2.6 One model, several sites: join the queue before anything asks it a question. Fetching is
    # already done and is not covered by the queue, because fetch touches no model and would make
    # every site wait for the slowest publisher. --fetch-only makes no model call at all.
    if not args.fetch_only and not acquire_endpoint_lock(mode):
        _stopped_run_health(mode, start, articles, args.skip_upload)
        release_lock(mode)
        sys.exit(3)

    # 2.7 W3: the working-language field carries the engine's own language even on a site that
    # reads feeds in other languages. One batched ask per chunk of foreign-script headlines;
    # an English-titled article costs nothing. After the queue: this asks the model.
    if not args.fetch_only:
        _normalise_work_lang_titles(articles)

    # 3. AI Classification
    _write_heartbeat(os.getpid(), mode, "classifying")
    if args.fetch_only:
        classified_pairs = keyword_classify(articles, all_kws)
        ai_refusals = 0
        kw_fallback = len(classified_pairs)
    else:
        classified_pairs, ai_refusals, kw_fallback, llm_answered = classify_articles(
            articles, system_prompt, valid_ids, source_profiles)
        # "no pairs" is not "no AI": on a quiet window the model legitimately drops every
        # article. Falling back on that reading re-inserted keyword verdicts we had just
        # removed, and published classificationMethod="keyword-fallback" - which also puts
        # the "AI is falling back" warning banner on the live site for no reason.
        if not classified_pairs and llm_answered == 0:
            print("  ⚠ AI produced no verdicts at all, using keyword fallback")
            classified_pairs = keyword_classify(articles, all_kws)
            ai_refusals = 0
            kw_fallback = len(classified_pairs)
    # Save classified pairs (serializable form)
    _save_stage("classified", [{"article": a, "classification": c} for a, c in classified_pairs])
    # Record verdicts in both modes: a daily reads a 7-day window and a fast run re-reads
    # the last 6 h of it, so without this the articles a daily already judged got judged
    # again hours later. --fetch-only is excluded: keyword verdicts are advisory and must
    # stay retryable.
    if not args.fetch_only:
        marked = _mark_seen(articles)
        _save_seen_store()
        print(f"  ♻️ Seen store: {marked} articles recorded ({len(_seen)} total)")
    
    # 4. Event Clustering
    _write_heartbeat(os.getpid(), mode, "clustering")
    all_clustered, clustered_by_solution = cluster_events(classified_pairs, source_profiles=source_profiles)
    _save_stage("clustered", [{"solution": s, "events": len(e)} for s, e in clustered_by_solution.items()])

    # 4.5 One development, one row. Clustering only merges reports that arrive within six
    # hours of each other, so the same development published by three outlets across one
    # day became three rows — measured on the live archive, 4 of 43 rows in the 20-point
    # plan were the stabilisation-force approval, and 3 of 53 in the Iran-US tracker were
    # repeats. Archive resolution (stricter 0.55 rule, 8-day window, entity gate) folds the
    # losers into the survivor as attestations, which is also where cross-source
    # confirmation comes from. It used to run only on the fast merge path, so the daily
    # build re-introduced the duplicates on every overwrite.
    resolved = 0
    for cid in list(clustered_by_solution):
        clustered_by_solution[cid], merged = _dedupe_events(clustered_by_solution[cid],
                                                            source_profiles=source_profiles,
                                                            kw_terms=all_kws.get(cid))
        resolved += merged
    if resolved:
        print(f"  \U0001f517 Archive resolution after clustering: {resolved} repeat report(s) "
              f"folded into the survivor")
    
    # 5. AI Phase Determination (daily only)
    _write_heartbeat(os.getpid(), mode, "phases")
    ai_phases = None
    if mode == "daily" and not args.fetch_only:
        solution_events_for_ai = {cid: [] for cid in cat_map}
        for article, classification in classified_pairs:
            sol = classification.get("solution", "regional")
            solution_events_for_ai.setdefault(sol, []).append({
                "date": article["date"], "text": article["title"],
                "sentiment": classification.get("sentiment", "neutral"),
            })
        print("\n🧠 Determining phases via AI...")
        ai_phases = determine_phases_ai(solution_events_for_ai, cat_map)
        if ai_phases:
            print(f"  ✓ Phases for {len(ai_phases)} solutions")
            _save_stage("phases", ai_phases)
    
    # 6. Narrative Generation (daily or --narrative flag)
    _write_heartbeat(os.getpid(), mode, "narratives")
    narratives = {}
    if args.fetch_only:

        # --fetch-only is the emergency path: the keyword prior wrote the verdicts and there may

        # be no model to ask at all. Asking it for 400 words of prose anyway used to burn two

        # minutes of retries and then crash in the narrative code. The narratives a full run wrote

        # are carried over untouched, which is what "no model" was ever supposed to mean.

        print("\n\u23ed Skipping every model stage: --fetch-only asked for the keyword pass "

              "and nothing else. The narratives and stages a full run wrote carry over as they are.")

    elif mode == "daily" or args.narrative:

        narratives = generate_narratives(clustered_by_solution, cat_map, existing_data, force_narrative=args.narrative)
        if narratives:
            _save_stage("narratives", narratives)
    else:
        print("\n⏩ Skipping narrative generation (fast mode)")
    
    # 7. Build output
    data = build_output(clustered_by_solution, cat_map, narratives, ai_phases, stakeholders)
    
    # 7.5 Carry over solutions with no events this week (daily only) so their
    # long-term memory (milestones, weekly history, longTerm) survives the
    # weekly overwrite. They stay out of activeSolutions (hidden from the UI).
    if mode == "daily" and existing_data:
        _carry_quiet_solutions(data, existing_data, cat_map)
        data = _merge_daily_archive(data, existing_data, kw_terms=all_kws,
                                    source_profiles=source_profiles)
    
    # 8. Shift Detection (daily only)
    if mode == "daily" and existing_data:
        print("\n🔍 Detecting shifts...")
        shifts = detect_shifts(data["solutions"], existing_data.get("solutions", []))
        if shifts:
            print(f"  ✓ {len(shifts)} shifts detected")
            # Append shifts to relevant solutions
            for shift in shifts:
                for sol in data["solutions"]:
                    if sol["id"] == shift["solutionId"]:
                        sol.setdefault("narrative", {})
                        sol["narrative"].setdefault("shifts", []).append(shift)
                        break
    
    # 9. Merge or overwrite
    if mode == "fast" and existing_data:
        print(f"→ Merging {len(classified_pairs)} events into existing data")
        data = _merge_with_existing(data, existing_data, ai_phases=ai_phases, narratives=narratives,
                                    stakeholders=stakeholders, source_profiles=source_profiles,
                                    cat_map=cat_map, kw_terms=all_kws)

    _write_heartbeat(os.getpid(), mode, "translating")
    # 9.5 Translate untranslated text fields
    # In fast mode, only translate NEW events (not the entire merged dataset)
    # In daily mode, translate everything
    if mode == "fast":
        # Only translate the newly classified events
        new_events_by_sol = {}
        for article, classification in classified_pairs:
            sol_id = classification.get("solution", "regional")
            new_events_by_sol.setdefault(sol_id, [])
            # The event text is already in the classified pair
            new_events_by_sol[sol_id].append(article)
        _translate_events_to_trilingual(new_events_by_sol, [], max_events_per_solution=None)
        # Also translate solution names if missing
        sol_names = [s["name"] for s in data["solutions"]]
    else:
        # Daily: translate all events
        events_by_sol = {s["id"]: s.get("events", []) for s in data["solutions"]}
        sol_names = [s["name"] for s in data["solutions"]]
        _translate_events_to_trilingual(events_by_sol, sol_names)
    for i, s in enumerate(data["solutions"]):
        s["name"] = sol_names[i]

    # Translate narrative fields that may be missing he/ar (both modes)
    # Fast mode: fixes stale narrative fields from previous daily runs
    # Daily mode: translates newly generated narratives
    _translate_narrative_fields(data["solutions"])
    # Milestones and weekly history are published now (in the per-solution archive),
    # so they need the reader's language, not just the pipeline's English.
    _localize_memory(data["solutions"], budget_s=(900 if mode == "daily" else 240))
    _save_translation_cache()
    # That was the last question this run asks the model. Give the queue back before writing and
    # uploading, so a neighbour can start while we are still pushing bytes to KV.
    release_endpoint_lock()

    # AI health metadata — honestly report partial keyword fallback when LLM is busy/down
    if args.fetch_only:
        classification_method = "keyword-fallback"
    elif kw_fallback == 0:
        classification_method = "ai"
    elif kw_fallback < len(classified_pairs):
        classification_method = "ai-partial-fallback"
    else:
        classification_method = "keyword-fallback"
    _classified_by = {}
    for _a, _c in classified_pairs:
        _k = _c.get("classified_by", "llm")
        _classified_by[_k] = _classified_by.get(_k, 0) + 1
    data["aiHealth"] = {
        "refusals": ai_refusals,
        "totalClassified": len(classified_pairs),
        "classifiedBy": _classified_by,
        "refusalRate": round(ai_refusals / max(len(articles), 1) * 100, 1),
        "keywordFallback": kw_fallback,
        "lastRun": datetime.now(timezone.utc).isoformat(),
        "classificationMethod": classification_method,
        "status": "healthy" if (ai_refusals == 0 and kw_fallback == 0) else "warning" if kw_fallback / max(len(articles), 1) < 0.5 else "degraded",
    }
    
    # Validate: fix any remaining English-in-he fields and JSON array strings
    _validate_and_fix_data(data)

    # Save final output to staging for inspection
    _save_stage("output", data)
    
    # Dry run
    if args.dry_run:
        print("\n--- data.json ---")
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return
    
    # Write local files
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(DATA_JSON_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    print(f"\n✓ Written to {DATA_JSON_FILE}")
    
    # Upload to KV
    _write_heartbeat(os.getpid(), mode, "uploading")
    health = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "scriptVersion": SCRIPT_VERSION,
        "durationSec": round(time.time() - start, 1),
        "classificationMethod": classification_method,
        "counts": {
            "articles": len(articles),
            "relevant": len(classified_pairs),
            "dropped": max(len(articles) - len(classified_pairs), 0),
            "refusals": ai_refusals,
            "keywordFallback": kw_fallback,
            "prefiltered": _CLASSIFY_STATS.get("prefiltered", 0),
            "llmJudged": _CLASSIFY_STATS.get("forLlm", 0),
            "keywordHints": _CLASSIFY_STATS.get("hints", 0),
            "solutions": len(data.get("solutions", [])),
            "events": sum(len(s.get("events") or []) for s in data.get("solutions", [])),
        },
        "feeds": {"total": _FETCH_STATS.get("feeds", 0), "failing": _FEED_ERRORS[:20]},
        "narratives": dict(_NARRATIVE_STATS),
        "phases": dict(_PHASE_STATS),
        "translation": dict(list(_TRANSLATION_STATS.items()) + [
            ("cacheEntries", TRANSLATION_CFG["entries"]),
            ("cacheStaleConfig", TRANSLATION_CFG["stale"]),
            ("cacheUnlabelled", TRANSLATION_CFG["unlabelled"]),
            ("translationContract", TRANSLATION_CONTRACT)]),
        "headlines": dict(_HEADLINE_STATS),
        "archive": {**{k: v for k, v in _ARCHIVE_MERGE.items()}, **_ARCHIVE_PUBLISH},
        "frames": _frame_stats(data),
        "corpus": _corpus_health(),
        "endpoint": _endpoint_health_block(),
        "environment": {"unread": list(_UNREAD_ENV)},
        "staleAfterHours": STALE_AFTER_HOURS,   # a daily runs every 24 h; past this something is broken
        "warnings": [],
    }
    if _FEED_ERRORS:
        health["warnings"].append(f"{len(_FEED_ERRORS)} feeds failed to fetch")
    if _CORPUS_STATS["error"]:
        health["warnings"].append(f"the corpus is unusable: {_CORPUS_STATS['error']}")
    _ages = _corpus_body_ages()
    if _ages.get("stale"):
        health["warnings"].append(
            f"{len(_ages['stale'])} feed(s) have not returned a body in {_ages['staleDays']}+ days "
            f"— their items are replayed from the corpus: "
            + ", ".join(f"{r['name']} ({r['days']}d)" for r in _ages["stale"][:8]))
    if _ENDPOINT_STATS["disabled"]:
        health["warnings"].append(
            "the endpoint queue is off, so this run asked the model without checking whether a "
            "neighbour site was already there")
    if _ENDPOINT_STATS.get("otherCheckouts") and not ENDPOINT_LOCK_DIR:
        health["warnings"].append(
            f"{len(_ENDPOINT_STATS['otherCheckouts'])} other checkout(s) of this engine are asking the "
            "same AI endpoint with their own queue; set PT_ENDPOINT_LOCK_DIR on every checkout so they "
            "take turns properly")
    if _UNREAD_ENV:
        health["warnings"].append(
            f"{len(_UNREAD_ENV)} environment variable(s) this engine does not read: "
            + ", ".join(_UNREAD_ENV)
            + " — this checkout's engine is older than whatever set them")
    if ai_refusals:
        health["warnings"].append(f"{ai_refusals} LLM refusals")
    if classification_method != "ai":
        health["warnings"].append(f"classification: {classification_method}")
    _nar = _NARRATIVE_STATS
    if _nar["selectCalls"]:
        if _nar["selectDefaulted"]:
            health["warnings"].append(
                f"{_nar['selectDefaulted']} tracker(s) showed the site's own default key events "
                "because the model did not answer the selection contract")
        if _nar["proseFailed"]:
            health["warnings"].append(
                f"{_nar['proseFailed']} tracker(s) kept their previous narrative: the model's "
                "answer was unusable twice in a row")
        if _nar["weeklyUndated"]:
            health["warnings"].append(
                f"{_nar['weeklyUndated']} weekly report(s) name no date as YYYY-MM-DD")
    if _PHASE_STATS["rejected"]:
        health["warnings"].append(
            f"{_PHASE_STATS['rejected']} phase answer(s) rejected as out of range or unknown")
    if _TRANSLATION_STATS["batches"] and _TRANSLATION_STATS["singleFallbacks"]:
        # Each fallback is one LLM call for one line: slower, and without the batch's
        # context. Worth a warning when it stops being rare.
        health["warnings"].append(
            f"{_TRANSLATION_STATS['singleFallbacks']} of "
            f"{2 * _TRANSLATION_STATS['pairs']} translation line(s) fell back to a "
            "one-line call")
    if (_TRANSLATION_STATS["fallbackRejected"] or _TRANSLATION_STATS["cacheRejected"]
            or _TRANSLATION_STATS["fallbackEmpty"]):
        # W1: the policy is loud about what it refused, because a refused line is a reader seeing
        # the working language, and a poisoned cache entry that stopped being served is a memory
        # hole somebody should look at.
        health["warnings"].append(
            f"{_TRANSLATION_STATS['fallbackRejected']} fallback answer(s) and "
            f"{_TRANSLATION_STATS['cacheRejected']} cache hit(s) failed the translation policy and "
            f"were not served; {_TRANSLATION_STATS['fallbackEmpty']} model failure(s) were left "
            "uncached so the next run asks again")
    if _HEADLINE_STATS["kept"]:
        # W3: a headline the normalisation ask did not clean keeps its original script — a
        # reader may see a foreign-language headline, and the operator should know it is not
        # a frontend bug but a line the ask did not answer.
        health["warnings"].append(
            f"{_HEADLINE_STATS['kept']} headline(s) in a non-English script kept their original: "
            "the normalisation ask did not return a clean line for them")
    for sol in data.get("solutions", []):
        if not (sol.get("events") or []):
            health["warnings"].append(f"{sol['id']}: no events")

    if not args.skip_upload:
        print(f"\n🚀 Uploading data.json to Cloudflare KV...")
        upload_to_cloudflare(data, health, cat_map)
    else:
        print(f"\nℹ Upload skipped.")

    if health is not None:
        # The report belongs to the run, not to the upload. Every kind of run leaves one beside the
        # payload: a run that uploaded, a run told to skip the upload (which is every local run, and the
        # first run of every new site), and a run that stopped at the model queue. An operator of a new
        # site reads this file before there is any KV to read, and it is the only place that says
        # whether the run in front of them published anything at all.
        if args.skip_upload:
            health["published"] = False
            health["uploadSkipped"] = True
            health.setdefault("warnings", []).append(
                "the upload was skipped, so nothing reached KV; this payload is local only")
            try:
                with open(DATA_JSON_FILE, "r", encoding="utf-8") as f:
                    health["stillPublishedAt"] = (json.load(f) or {}).get("lastUpdated")
            except Exception:
                health["stillPublishedAt"] = None
        _write_local_health(health)

    elapsed = time.time() - start
    _save_translation_cache()
    _print_summary(data, len(classified_pairs), elapsed)
    
    # ── Release lock ──
    release_lock(mode)


if __name__ == "__main__":
    main()
