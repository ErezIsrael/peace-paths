#!/usr/bin/env python3
"""Do several sites sharing one AI endpoint actually take turns?

M4's claim is narrow and testable: a site that wants the model waits for the site already using it,
and stops rather than crowds in when its wait budget runs out. No model is involved anywhere here —
the endpoint is a URL nobody answers, and what is under test is the queue around it.

  A. two real processes, one endpoint: one holds, the other waits, and neither loses track of who is
     holding or what stage the holder is at;
  B. the wait budget: a site with nothing left to wait returns False. It does not crowd in;
  C. a holder that has gone quiet is dead rather than busy, and is named when it is taken over;
  D. switching the queue off is reported by the run and by health.json;
  E. the key is the host: `/v1` and the root of the same server share a queue, another port does not;
  F. main() really joins the queue — after the fetch, before the first model call — and gives it back
     after the last question, and the stop path releases the site's own lock;
  G. a stopped run publishes nothing: the local payload is not touched, and health says what stopped;
  H. `pt doctor` states the queue, and names a neighbour standing in front of this site;
  I. more than one checkout on one machine can share one queue, and a neighbour is named;
  J. a claim left by a dead process is taken over at once, not waited for;
  K. the site's own lock answers the same question — is that process running?;
  L. and the check itself touched none of this checkout's runtime files: a fixture that writes a live
     site's run report or lock stops being a fixture.

The wait budget is `endpoint_wait_minutes` (site.json → tuning), so B proves the knob moves behaviour
and not a symbol. The poll interval is an engine constant and is shortened here on purpose: the budget
is the decision, looking more often is not.

Run: python tools/check-endpoint-lock.py
"""
import ast
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

TMP = tempfile.mkdtemp(prefix="pt-endpoint-check-")
# Not a fixed name. Two batteries on one machine both ran this check at once, and the first line of
# the other run was rmtree(TMP): it deleted a running check's queue and hint directories, after which
# the neighbour row could not find the breadcrumb it was looking for and reported a defect that was
# only ever interference. A check that writes scratch must name it per process.
# Every engine child and every in-process engine import in this file points at this scratch site.
# It is not tidiness: measured on two deployments, the section that builds a stopped-run report wrote
# that fixture into the **live site's** `app/health.json` (42 invented articles, an endpoint URL on a
# port this check chose, a neighbour named `neighbour-site`), and the General settings page then
# presented it as this machine's last run. An endpoint child that pulsed its heartbeat also left the
# deployment's site lock pointing at an exited pid, which the next real update then waited behind.
SCRATCH_SITE = os.path.join(TMP, "site")
# The fetch corpus belongs to the checkout and is shared by every site in it, so an engine child left on the
# default writes into it. Measured in a fresh clone of the engine: `None -> (0, 1)` — no corpus existed, and
# this check made one, with a single row, for the scratch site's feed on port 9 that answered nothing. That
# row is not a fixture article: it is the record of a failed fetch, which is precisely what the pipeline is
# supposed to keep, and the engine was right to write it. So the fix is not to relax the rule about the row;
# it is to point the corpus somewhere else, because a check gets to decide nothing about what a checkout
# remembers about its sources. (In the engine checkout the same check looked clean all along — the dead feed
# was already a row there, so nothing new appeared. A bug that only shows in a fresh clone is still a bug.)
SCRATCH_CORPUS = os.path.join(TMP, "corpus.sqlite")
os.environ["PT_CORPUS"] = SCRATCH_CORPUS
# The queue directory a planted .env names, and the breadcrumb directory. Both live with the check: a
# check that plants a holder in the machine-level queue used by real sites steals an update slot from
# them, which is exactly what one did before this file was pointed at its own scratch site.
SHARED_QUEUE = os.path.join(TMP, "shared-queue")
HINTS = os.path.join(TMP, "hints")
fails = []


def ok(label, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {label}" + (f" — {detail}" if detail else ""))
    if not cond:
        fails.append(label)


def free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def load_module(url):
    """The engine, pointed at an endpoint nobody answers.

    PT_DOTENV=off because this checkout has a real .env, and load_dotenv(override=True) means that file
    would otherwise move the queue directory, the endpoint and the model out from under this check. A
    checker that measures whatever the machine happens to be configured to do is not measuring.
    """
    os.environ["LLAMA_CPP_URL"] = url
    import importlib.util
    saved_dotenv = os.environ.get("PT_DOTENV")
    os.environ["PT_DOTENV"] = "off"
    try:
        spec = importlib.util.spec_from_file_location("pt_ep_" + str(len(sys.modules)),
                                                      os.path.join(ROOT, "ai-analyze-prod.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
    finally:
        # Not leaving PT_DOTENV in this process's environment matters: later sections ask the *real*
        # CLI what it reads, and a switch set here would answer for them. One check measured that the
        # plant went to the wrong folder for exactly this reason.
        if saved_dotenv is None:
            os.environ.pop("PT_DOTENV", None)
        else:
            os.environ["PT_DOTENV"] = saved_dotenv
    mod.LLAMA_CPP_URL = url
    return mod


CHILD = '''
import importlib.util, json, os, sys, time
url, hold, wait, poll = sys.argv[1], float(sys.argv[2]), int(sys.argv[3]), float(sys.argv[4])
os.environ["LLAMA_CPP_URL"] = url
spec = importlib.util.spec_from_file_location("m", sys.argv[5])
m = importlib.util.module_from_spec(spec); sys.modules["m"] = m; spec.loader.exec_module(m)
m.LLAMA_CPP_URL = url
print("QUEUE=%s" % m.endpoint_lock_path(), flush=True)
m.ENDPOINT_WAIT_MINUTES = wait
m.ENDPOINT_POLL_SECONDS = poll
got = m.acquire_endpoint_lock("fast")
print("ACQUIRED=%s" % got, flush=True)
if got:
    for stage in ("classifying", "translating"):
        m.endpoint_heartbeat(stage)
        time.sleep(hold / 2.0)
    seen = m._endpoint_read(m.endpoint_lock_path()) or {}
    print("STAGE=%s" % seen.get("stage"), flush=True)
    m.release_endpoint_lock()
# A process that holds the endpoint is not necessarily a site run, so it must not have created a site
# lock. The engine used to pulse both claims from one function and left a dead lock in a live deployment.
print("SITELOCK=%s exists=%s" % (m.LOCK_FILE, os.path.exists(m.LOCK_FILE)), flush=True)
st = m._ENDPOINT_STATS
print("TOOK=%s" % json.dumps(st.get("tookOverFrom") or {}), flush=True)
print("STATS=%s" % json.dumps({"waited": st["waitedSeconds"], "contended": st["contended"],
                               "timedOut": st["timedOut"], "queued": st["queued"],
                               "disabled": st["disabled"], "heldByUs": bool(m._ENDPOINT_LOCK_PATH)}),
      flush=True)
'''


def run_child(script, *argv, env=None, drop=(), keep_dotenv=False, timeout=120):
    e = dict(os.environ)
    e.pop("PT_ENDPOINT_LOCK", None)
    if keep_dotenv:
        e.pop("PT_DOTENV", None)      # this run reads this checkout's .env, like a real deployment run
    else:
        e["PT_DOTENV"] = "off"        # see load_module: this checkout's .env is not an input to this check
    for k in drop:
        e.pop(k, None)
    if env:
        e.update(env)
    return subprocess.run([sys.executable, script] + list(argv), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", cwd=ROOT,
                          timeout=timeout, env=e)


def make_scratch_site():
    """A site this check can run against: small, honest about being fake, and the only thing any engine
    child here is allowed to write into. The feed is on a port nothing listens on, so a run that reaches
    the fetch has nothing to fetch."""
    os.makedirs(os.path.join(SCRATCH_SITE, "app"), exist_ok=True)
    json.dump({"slug": "endpoint-check", "name": {"en": "Endpoint check"},
               "base_url": "https://endpoint-check.pages.dev", "languages": ["en"],
               "default_language": "en", "schema_version": 1},
              io.open(os.path.join(SCRATCH_SITE, "site.json"), "w", encoding="utf-8"))
    json.dump([{"id": "endpoint-check-tracker", "name": "Endpoint check tracker",
                "description": "a tracker that exists so a run has something to classify into",
                "keywords": ["endpoint", "check"], "phases": ["started", "stalled"], "core": True}],
              io.open(os.path.join(SCRATCH_SITE, "categories.json"), "w", encoding="utf-8"))
    json.dump([["endpoint-check-dead-feed", "http://127.0.0.1:9/no-such-feed.xml", 3,
                "Endpoint Check Feed"]],
              io.open(os.path.join(SCRATCH_SITE, "rss-feeds.json"), "w", encoding="utf-8"))
    # A payload worth protecting: section G asserts a stopped run leaves the local payload alone, and
    # that assertion is worth nothing if there is no payload where the engine looks for one.
    json.dump({"lastUpdated": "2026-01-01T00:00:00+00:00", "solutions": [],
               "meta": {"slug": "endpoint-check"}},
              io.open(os.path.join(SCRATCH_SITE, "app", "data.json"), "w", encoding="utf-8"))
    # The site's own .env, written by this check. The engine reads .env from the site directory, so a
    # check that wants to measure "a file outranks a shell" has to own the file; measuring it against
    # this checkout's real .env would move a real queue directory and steal a real site's turn.
    io.open(os.path.join(SCRATCH_SITE, ".env"), "w", encoding="utf-8").write(
        f"PT_ENDPOINT_LOCK_DIR={SHARED_QUEUE}{chr(10)}PT_ENDPOINT_HINT_DIR={HINTS}{chr(10)}")
    return SCRATCH_SITE


def new_site_dir(name):
    """A fresh copy of the scratch site, for a child whose own writes must be attributable to it alone."""
    dest = os.path.join(TMP, name)
    os.makedirs(os.path.join(dest, "app"), exist_ok=True)
    for rel in ("site.json", "categories.json", "rss-feeds.json", os.path.join("app", "data.json")):
        src = os.path.join(SCRATCH_SITE, rel.replace("/", os.sep))
        shutil.copyfile(src, os.path.join(dest, rel.replace("/", os.sep)))
    return dest


RUNTIME_FILES = ("app/health.json", "app/data.json", os.path.join(".locks", "ai-update.lock"),
                 os.path.join(".state", "seen.json"), os.path.join(".state", "translation-cache.json"))


def watch_runtime():
    """A fingerprint of this checkout's runtime state, taken before anything runs."""
    seen = {}
    for rel in RUNTIME_FILES:
        p = os.path.join(ROOT, rel.replace("/", os.sep))
        try:
            st = os.stat(p)
            seen[rel] = (st.st_mtime_ns, st.st_size)
        except OSError:
            seen[rel] = None
    return seen


def corpus_rows():
    """Rows in this checkout's fetch corpus, counted by this check's own connection.

    The corpus belongs to the checkout and is shared by every site in it, so opening it during a check is
    legitimate — growing it with fixture items is not. A fingerprint of the file would fail on an open or
    a PRAGMA and pass on real contamination, so the rows are what gets compared.
    """
    db = os.path.join(ROOT, "corpus", "articles.sqlite")
    if not os.path.exists(db):
        return None
    import sqlite3
    try:
        con = sqlite3.connect(db)
        try:
            return tuple(con.execute(f"select count(*) from {t}").fetchone()[0]
                         for t in ("articles", "feeds") if con.execute(
                             "select name from sqlite_master where type='table' and name=?",
                             (t,)).fetchone())
        finally:
            con.close()
    except sqlite3.Error:
        return "unreadable"


def stats_of(out):
    for line in out.splitlines():
        if line.startswith("STATS="):
            return json.loads(line[6:])
    return {}


def queue_of(out):
    for line in out.splitlines():
        if line.startswith("QUEUE="):
            return line[6:].strip()
    return ""


def queue_dir_is_honest(path, here):
    """Is this endpoint queue directory where the queue is supposed to live?

    The rule this enforces is about sharing one model: a site *of this checkout* (one whose pipeline lives
    one level up, under `sites/<slug>`) must not take a private queue for a model its siblings are also
    asking — that is what `PT_ENDPOINT_LOCK_DIR` is for. But a **vendored** site under `sites/` is not a
    site of this checkout: it carries its own pipeline copy and its own `ENGINE.lock`, so it is a checkout
    exactly like a site repository standing beside the engine, and a per-checkout queue is the correct
    default for it. Path shape alone cannot tell those two apart; the pin file can.
    """
    if not path:
        return False
    qdir = os.path.dirname(path)              # the `.locks` directory itself
    checkout = os.path.dirname(qdir)          # the directory whose pipeline took that queue
    if os.sep + "sites" + os.sep not in os.path.normpath(qdir):
        return True
    return os.path.exists(os.path.join(checkout, "ENGINE.lock"))


def main():
    shutil.rmtree(TMP, ignore_errors=True)
    os.makedirs(TMP, exist_ok=True)
    make_scratch_site()
    os.environ["PT_SITE_DIR"] = SCRATCH_SITE
    watched = watch_runtime()
    rows_before = corpus_rows()
    child = os.path.join(TMP, "child.py")
    io.open(child, "w", encoding="utf-8").write(CHILD)

    # An endpoint nobody answers, on a port nobody else is using: the queue is keyed by host, so this
    # run's lock file cannot collide with the checkout's own deployment run.
    port = free_port()
    url = f"http://127.0.0.1:{port}/v1"
    mod = load_module(url)
    path = mod.endpoint_lock_path()
    print(f"\nA. two processes, one endpoint: the second waits its turn")
    # The rule is about *per-site* queues, not about one fixed location: an operator running several
    # checkouts on one machine sets PT_ENDPOINT_LOCK_DIR and the queue then lives with the machine. The
    # check names which of the two it is looking at, because a checker that quietly passes off a
    # deployment's own .env is a checker that changes meaning between machines.
    shared_dir = getattr(mod, "ENDPOINT_LOCK_DIR", "") or ""
    expect = (os.path.normcase(mod.ENDPOINT_LOCK_DIR) if shared_dir
              else os.path.normcase(os.path.join(mod._SCRIPT_DIR, ".locks")))
    ok("the queue file lives with the engine, or with the machine when the operator said so — never with one site",
       bool(path) and os.path.normcase(os.path.dirname(path)) == expect
       and queue_dir_is_honest(path, ROOT),
       (os.path.relpath(path, ROOT) if path else "no path")
       + (f" \u2014 PT_ENDPOINT_LOCK_DIR is set here, so the queue is the machine's"
          if shared_dir else " \u2014 the checkout's own .locks, which is the default"))

    # The rule above must not be a path-shape guess, or it forbids exactly the site the engine ships as an
    # example. Fixture in this run's own scratch: a queue under `sites/beta/.locks` is wrong while that
    # directory is a site of the checkout, and becomes right the moment it declares a pin of its own.
    fx = os.path.join(TMP, "checkout")
    qpath = os.path.join(fx, "sites", "beta", ".locks", "ai-endpoint-abc.lock")
    os.makedirs(os.path.dirname(qpath), exist_ok=True)
    plain = queue_dir_is_honest(qpath, fx)
    io.open(os.path.join(fx, "sites", "beta", "ENGINE.lock"), "w", encoding="utf-8").write("{}\n")
    pinned = queue_dir_is_honest(qpath, fx)
    ok("and the `sites/` queue rule is not a path-shape guess: it changes when that directory declares a pin",
       plain is False and pinned is True,
       json.dumps({"a site of the checkout": plain, "a pinned checkout": pinned}))

    a = subprocess.Popen([sys.executable, child, url, "4", "5", "1",
                          os.path.join(ROOT, "ai-analyze-prod.py")],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace", cwd=ROOT,
                         env=dict(os.environ, PT_DOTENV="off",
                                  PT_SITE_DIR=new_site_dir("child-a")))
    time.sleep(1.5)                      # let A take the queue and start holding it
    exists = os.path.exists(path)
    holder = mod._endpoint_read(path) or {}
    b = run_child(child, url, "1", "5", "1", os.path.join(ROOT, "ai-analyze-prod.py"),
                  env={"PT_SITE_DIR": new_site_dir("child-b")})
    aout, _ = a.communicate(timeout=120)
    both = aout + "\n" + b.stdout

    ok("the first process took the queue and the file appeared",
       "ACQUIRED=True" in aout and exists, path and os.path.basename(path))
    ok("the second process saw who was holding it, and said so out loud",
       "the AI endpoint is busy" in b.stdout and "pid" in b.stdout and "stage" in b.stdout,
       next((l.strip() for l in b.stdout.splitlines() if "busy" in l), "no waiting line"))
    ok("the second process waited instead of crowding in, then got the queue",
       "ACQUIRED=True" in b.stdout and "ours after waiting" in b.stdout,
       next((l.strip() for l in b.stdout.splitlines() if "ours after waiting" in l), "no handover line"))
    sb = stats_of(b.stdout)
    ok("and it recorded that it was blocked, and for how long",
       sb.get("contended") and sb.get("waited", 0) >= 1 and not sb.get("timedOut"),
       json.dumps(sb))
    ok("the holder reports which stage it is at, so the waiter can say something useful",
       holder.get("stage") in ("classifying", "translating") and "STAGE=translating" in aout,
       f"seen while held: {holder.get('stage')!r}")
    hold_line = next((l for l in aout.splitlines() if l.startswith("SITELOCK=")), "")
    ok("and holding the endpoint wrote no site lock anywhere — not in this checkout, not anywhere",
       "exists=False" in hold_line and os.sep + ".locks" in hold_line,
       hold_line.replace(SCRATCH_SITE, "<scratch>")[:170] or "no sitelock line")
    ok("when both are finished nothing is left holding the queue",
       not os.path.exists(path), "file gone" if not os.path.exists(path) else "still there")

    print("\nB. the wait budget is a decision, and it is configuration")
    default_wait = mod.ENDPOINT_WAIT_MINUTES
    # The holder has to be a process that is actually running. "Busy" and "gone" are different states in
    # the engine now, and a planted pid that never existed measures the wrong one — a check that passes
    # off a nonexistent pid is a check that stops meaning anything when the engine learns to tell.
    holderB = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(240)"])
    planted = {"url": url, "site": "neighbour-site", "pid": holderB.pid, "mode": "fast",
               "stage": "narratives", "started_at": time.time() - 30,
               "heartbeat_at": time.time()}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    json.dump(planted, io.open(path, "w", encoding="utf-8"))
    mod.ENDPOINT_POLL_SECONDS = 1
    mod._apply_tuning({"tuning": {"endpoint_wait_minutes": 0}})
    started = time.time()
    got_zero = mod.acquire_endpoint_lock("fast")
    spent = time.time() - started
    ok("a site whose budget is zero returns False rather than joining the crowd",
       got_zero is False and mod._ENDPOINT_STATS["timedOut"],
       f"returned {got_zero} after {spent:.1f}s, default would be {default_wait} min")
    ok("and it names the neighbour it stopped behind",
       (mod._ENDPOINT_STATS.get("blockedBy") or {}).get("site") == "neighbour-site",
       json.dumps(mod._ENDPOINT_STATS.get("blockedBy")))
    ok("the knob moved the behaviour, not just a constant",
       spent < 30 and default_wait > 0,
       f"ENDPOINT_WAIT_MINUTES was {default_wait}, tuning said 0, the wait cost {spent:.1f}s")
    mod._ENDPOINT_LOCK_PATH = ""                     # we never held it; do not delete the plant
    print("\nC. a holder that went quiet is dead, not busy")
    stale = dict(planted, started_at=time.time() - 3600, heartbeat_at=time.time() - 2400)
    json.dump(stale, io.open(path, "w", encoding="utf-8"))
    buf = io.StringIO()
    saved, sys.stdout = sys.stdout, buf
    try:
        took = mod.acquire_endpoint_lock("fast")
    finally:
        sys.stdout = saved
    said = buf.getvalue()
    ok("the queue is taken over, and the dead holder is named in the takeover",
       took is True and (mod._ENDPOINT_STATS.get("tookOverFrom") or {}).get("site") == "neighbour-site",
       json.dumps(mod._ENDPOINT_STATS.get("tookOverFrom")))
    ok("and the takeover is not silence: the line says how long it had been quiet and what it was doing",
       "quiet for" in said and "narratives" in said,
       next((l.strip() for l in said.splitlines() if "quiet for" in l), "no takeover line")[:140])
    mod.release_endpoint_lock()
    holderB.terminate()
    try:
        holderB.wait(timeout=5)
    except subprocess.TimeoutExpired:
        holderB.kill()

    print("\nD. an operator can switch the queue off, and the site has to say so")
    off = run_child(child, url, "1", "5", "1", os.path.join(ROOT, "ai-analyze-prod.py"),
                    env={"PT_ENDPOINT_LOCK": "off"})
    so = stats_of(off.stdout)
    ok("with PT_ENDPOINT_LOCK=off the run continues without a queue",
       "ACQUIRED=True" in off.stdout and so.get("queued") is False and so.get("disabled") is True,
       json.dumps(so))
    ok("and it says, on the same output an operator reads, that it is off",
       "switched off" in off.stdout,
       next((l.strip() for l in off.stdout.splitlines() if "switched off" in l), "no line"))

    print("\nE. the queue is keyed by the machine, not by the URL spelling")
    here = os.path.basename(mod.endpoint_lock_path())
    mod.LLAMA_CPP_URL = f"http://127.0.0.1:{port}"
    bare = os.path.basename(mod.endpoint_lock_path())
    mod.LLAMA_CPP_URL = f"http://127.0.0.1:{free_port()}"
    other = os.path.basename(mod.endpoint_lock_path())
    ok("http://host:port and http://host:port/v1 share one queue",
       here == bare and here.startswith("ai-endpoint-"), f"{here} == {bare}")
    ok("a different port is a different machine's worth of model, so a different queue",
       other != here, f"{here} != {other}")

    print("\nF. main() joins the queue at the right moment and leaves it at the right one")
    src = io.open(os.path.join(ROOT, "ai-analyze-prod.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    fn = next((n for n in tree.body
               if isinstance(n, ast.FunctionDef) and n.name == "main"), None)
    calls = {}
    for node in ast.walk(fn or ast.Module(body=[])):
        if isinstance(node, ast.Call):
            f = node.func
            name = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")
            calls.setdefault(name, min(calls.get(name, 10 ** 9), node.lineno))

    def line(name):
        return calls.get(name, -1)

    ok("the model stages are preceded by the queue",
       0 < line("acquire_endpoint_lock") < line("classify_articles"),
       f"acquire at {line('acquire_endpoint_lock')}, first model call at {line('classify_articles')}")
    ok("and the queue is joined after the fetch, not before it",
       line("fetch_all_feeds") < line("acquire_endpoint_lock"),
       f"fetch at {line('fetch_all_feeds')}, queue at {line('acquire_endpoint_lock')}")
    ok("the queue is given back only after the last stage that asks the model",
       line("release_endpoint_lock") > max(line("_translate_narrative_fields"),
                                           line("_localize_memory")),
       f"last model stage at {max(line('_translate_narrative_fields'), line('_localize_memory'))}, "
       f"released at {line('release_endpoint_lock')}")
    ok("a run that never asks the model does not join the queue",
       fn is not None and "fetch_only" in ast.get_source_segment(
           src, next((n.test for n in ast.walk(fn)
                      if isinstance(n, ast.If) and "acquire_endpoint_lock" in
                      (ast.get_source_segment(src, n) or "")), None) or ast.Name(id="")),
       "the acquire is guarded by args.fetch_only, so --fetch-only runs make no neighbour wait")
    guard = None
    for node in ast.walk(fn or ast.Module(body=[])):
        if isinstance(node, ast.If) and "acquire_endpoint_lock" in ast.get_source_segment(src, node):
            guard = node
            break
    body = ast.get_source_segment(src, guard) if guard else ""
    ok("the path that stops because of a busy endpoint releases the site's own lock and leaves",
       "_stopped_run_health" in body and "release_lock" in body and "sys.exit" in body,
       " ".join(body.split())[:150] if body else "no stop path found")

    print("\nG. a run stopped by a busy endpoint publishes nothing and says what happened")
    payload = mod.DATA_JSON_FILE
    before = (os.path.getmtime(payload), os.path.getsize(payload)) if os.path.exists(payload) else None
    mod._ENDPOINT_STATS["waitedSeconds"] = 480
    mod._ENDPOINT_STATS["blockedBy"] = {"site": "neighbour-site", "stage": "translating"}
    buf = io.StringIO()
    saved, sys.stdout = sys.stdout, buf
    try:
        health = mod._stopped_run_health("fast", time.time() - 500, [{"title": "x"}] * 42,
                                        skip_upload=True)
    finally:
        sys.stdout = saved
    out = buf.getvalue()
    after = (os.path.getmtime(payload), os.path.getsize(payload)) if os.path.exists(payload) else None
    ok("the stop is stated in words an operator can act on",
       "stopped" in out and "neighbour-site" in out and "translating" in out,
       next((l.strip() for l in out.splitlines() if "stopped" in l), "no stop line")[:130])
    ok("and it says plainly that nothing was published and why nothing is lost",
       "nothing was published" in out and "corpus" in out,
       " ".join(l.strip() for l in out.splitlines() if "published" in l)[:150])
    ok("the local payload was not touched by a run that stopped",
       before == after, f"{before} -> {after}")
    ok("health records the stop, not a publish",
       health.get("published") is False and "stopped" in health and health.get("counts", {}).get("articles") == 42,
       json.dumps({k: health.get(k) for k in ("published", "stillPublishedAt", "classificationMethod")}))
    ok("and the health block carries the endpoint queue's own account of the wait",
       (health.get("endpoint") or {}).get("waitedSeconds") == 480
       and (health.get("endpoint") or {}).get("contended") is True,
       json.dumps({k: health["endpoint"].get(k) for k in ("waitedSeconds", "contended", "queued")}))
    ok("a stopped run still counts in health's warnings",
       any("neighbour-site" in w for w in health.get("warnings", [])),
       json.dumps(health.get("warnings")[:2]))

    print("\n--status names whoever is at the model right now")
    json.dump(dict(planted, heartbeat_at=time.time()), io.open(path, "w", encoding="utf-8"))
    st = subprocess.run([sys.executable, os.path.join(ROOT, "ai-analyze-prod.py"), "--status"],
                        capture_output=True, text=True, encoding="utf-8", errors="replace",
                        cwd=ROOT, timeout=120,
                        # every engine child in this file gets the same policy: no .env. Two children
                        # reading two different configs queue in two different folders, and the check
                        # then measures a coincidence. Measured: with one child reading this checkout's
                        # .env, the plant landed in .locks and --status looked in the shared directory.
                        env=dict(os.environ, LLAMA_CPP_URL=url, PT_DOTENV="off"))
    ok("--status prints the holder, its stage and how long it has been held",
       "neighbour-site" in st.stdout and "narratives" in st.stdout,
       next((l.strip() for l in st.stdout.splitlines() if "neighbour-site" in l),
            "not reported").replace("\n", " ")[:150])
    try:
        os.remove(path)
    except OSError:
        pass

    print("\nH. pt doctor tells an operator what the queue is doing")
    doc = subprocess.run([sys.executable, os.path.join(ROOT, "pt.py"), "doctor"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace",
                         cwd=ROOT, timeout=180)
    # Doctor sends "no site.json anywhere" to stderr and exits 2, which is right for a fatal answer and
    # wrong for a check that reads only stdout. Read both.
    doc_out = (doc.stdout or "") + (doc.stderr or "")
    seen_url, skip_reason = None, None
    if "no site.json" in doc_out:
        # Nothing to doctor yet: a bare clone stops at "no site.json — pt wizard asks six questions and
        # builds one", which is the right answer for a newcomer, and a queue with no site behind it is
        # not information. The queue itself is still asserted above, straight from --status.
        skip_reason = ("this checkout has no site, so doctor never reaches its endpoint section — the "
                       "queue state above came from --status, which does run here")
    else:
        ok("doctor states the queue state, in the same place it states the endpoint",
           "Endpoint queue" in doc_out,
           next((l.strip() for l in doc_out.splitlines() if "Endpoint queue" in l), "not stated")[:140])
        # Doctor resolves the endpoint itself (.env beats the environment, on purpose), so the lock to
        # plant is keyed by whatever doctor says it is using — not by what this check wished it used.
        section = (doc_out.split("AI endpoint", 1)[1].split("\nstate", 1)[0]
                   if "AI endpoint" in doc_out else "")
        seen_url = re.search(r"https?://[^\s,]+", section)
        if not seen_url:
            skip_reason = ("no AI endpoint configured in this checkout, so doctor has no queue to name "
                           "a holder in — this assertion needs an endpoint")
    if skip_reason:
        print("  [skip] " + skip_reason)
    elif seen_url:
        host = seen_url.group(0).split("//", 1)[1].split("/", 1)[0].lower()
        # Plant where doctor itself says the queue is. That directory is a fact about the .env files in
        # play, and pt.py loads .env into its own process before shelling out to the pipeline, so a
        # checker that guessed the folder (or set its own switches) planted where nothing would look.
        # Reading the answer back from the same command that has to act on it is the only version that
        # cannot go out of date.
        qdir_m = re.search(r"queue directory:\s*(.+?)(?:\s+\(|\n|$)", doc_out)
        qdir = (qdir_m.group(1).strip() if qdir_m
                else os.path.join(mod._SCRIPT_DIR, ".locks"))
        planted_path = os.path.join(qdir,
                                    "ai-endpoint-" + hashlib.sha1(host.encode("utf-8")).hexdigest()[:10]
                                    + ".lock")
        os.makedirs(os.path.dirname(planted_path), exist_ok=True)
        print(f"  [note] planted in the queue directory doctor named: {qdir}")
        # The plant is deliberately almost-stale: its heartbeat is 890 s old against a 900 s stale
        # threshold. A check that writes into a running deployment's lock folder must not be able to
        # leave behind a lock that makes the next update wait, and if this process is killed between
        # planting and removing, the residue expires on its own in under two minutes.
        json.dump(dict(planted, url=seen_url.group(0), heartbeat_at=time.time() - 890),
                   io.open(planted_path, "w", encoding="utf-8"))
        try:
            again = subprocess.run([sys.executable, os.path.join(ROOT, "pt.py"), "doctor"],
                                   capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", cwd=ROOT, timeout=180)
            ok("and when a neighbour is at the model, doctor says so by name",
               "neighbour-site" in again.stdout + (again.stderr or ""),
               next((l.strip() for l in (again.stdout + "\n" + (again.stderr or "")).splitlines()
                     if "neighbour-site" in l), "not stated")[:150])
        finally:
            try:
                os.remove(planted_path)
            except OSError:
                pass

    # ── I. one machine, more than one checkout of the engine ────────────────
    # The pinned-copy workflow makes this ordinary: a site repository carries its own copy of the engine,
    # so two sites on one machine have two .locks and therefore two queues for the same model. Nothing
    # fails; the model passes simply interleave. This section measures that the queue can be made one
    # queue, and that a neighbour is visible when it has not been.
    print("\nI. one machine, more than one checkout: one queue is possible, and a neighbour is named")

    def h10(u):
        from urllib.parse import urlsplit
        return hashlib.sha1((urlsplit(u).netloc or "").encode("utf-8")).hexdigest()[:10]

    PIPE = os.path.join(ROOT, "ai-analyze-prod.py")
    shared, hints = SHARED_QUEUE, HINTS
    env_shared = {"PT_ENDPOINT_LOCK_DIR": shared, "PT_ENDPOINT_HINT_DIR": hints}
    port2 = free_port()
    url2 = f"http://127.0.0.1:{port2}/v1"
    saved = {k: os.environ.get(k) for k in env_shared}
    os.environ.update(env_shared)
    try:
        mod2 = load_module(url2)
        p2 = mod2.endpoint_lock_path()
        ok("PT_ENDPOINT_LOCK_DIR moves the queue out of the checkout, where a second checkout can see it",
           bool(p2) and os.path.normcase(p2).startswith(os.path.normcase(shared))
           and os.path.normcase(mod2._SCRIPT_DIR) not in os.path.normcase(p2),
           p2)
        default_child = run_child(child, f"http://127.0.0.1:{free_port()}/v1", "0", "1", "0.4", PIPE,
                                  drop=("PT_ENDPOINT_LOCK_DIR",))
        q_default = queue_of(default_child.stdout)
        ok("and with the key absent the queue is the checkout's own, which is what a single checkout expects",
           q_default and os.path.normcase(os.path.dirname(q_default))
           == os.path.normcase(os.path.join(mod2._SCRIPT_DIR, ".locks")),
           f"{q_default} \u2014 no PT_ENDPOINT_LOCK_DIR in that run's environment")

        # PT_DOTENV: the one switch that makes "what did this run read?" answerable. The engine loads
        # .env with override=True, so a file can move an endpoint, a model and a queue directory out
        # from under a shell, a test or a second site, and say nothing about it. The file under test is
        # the scratch site's own .env, which this check wrote — never this checkout's, whose queue
        # directory is the machine-level one that real sites on this machine take turns in.
        deploy_shared = ""
        env_here = os.path.join(SCRATCH_SITE, ".env")
        if os.path.exists(env_here):
            for _l in open(env_here, encoding="utf-8", errors="replace"):
                _s = _l.strip()
                if _s.startswith("PT_ENDPOINT_LOCK_DIR="):
                    deploy_shared = _s.split("=", 1)[1].strip()
        off = run_child(child, url2, "0", "1", "0.4", PIPE, drop=("PT_ENDPOINT_LOCK_DIR",))
        q_off = queue_of(off.stdout)
        ok("a run told to read no .env says so, and the .env sitting in its own site directory cannot "
           "move its queue anyway",
           "switched off" in off.stdout and os.path.normcase(q_off).startswith(
               os.path.normcase(os.path.join(mod2._SCRIPT_DIR, ".locks"))),
           (f"the .env in that site names {deploy_shared} and it was not used \u2014 {q_off}" if deploy_shared
            else f"that .env sets no queue directory, so only the switch was measured \u2014 {q_off}"))
        if deploy_shared:
            on = run_child(child, url2, "0", "1", "0.4", PIPE, keep_dotenv=True,
                           drop=("PT_ENDPOINT_LOCK_DIR",))
            ok("the same run with its site's .env in play does take that directory, which is why the "
               "switch had to exist",
               os.path.normcase(os.path.dirname(queue_of(on.stdout))) == os.path.normcase(deploy_shared)
               and os.path.normcase(env_here) in os.path.normcase(on.stdout),
               f"the file outranked the shell: {queue_of(on.stdout)}")
        else:
            print("  [skip] the scratch site's .env sets no PT_ENDPOINT_LOCK_DIR, so a file outranking a "
                  "shell has nothing to be true of here; the switch itself was still measured")
        named = os.path.join(TMP, "named.env")
        open(named, "w", encoding="utf-8").write(
            f"PT_ENDPOINT_LOCK_DIR={shared}{chr(10)}LLAMA_CPP_URL={url2}{chr(10)}")
        pointed = run_child(child, url2, "0", "1", "0.4", PIPE,
                            env={"PT_DOTENV": named, "PT_ENDPOINT_LOCK_DIR": os.path.join(TMP, "from-shell")})
        ok("a run can be pointed at another .env, and names the file it read rather than this checkout's",
           f".env loaded from {named}" in pointed.stdout and env_here not in pointed.stdout
           and os.path.normcase(queue_of(pointed.stdout)).startswith(os.path.normcase(shared)),
           f"{queue_of(pointed.stdout)} \u2014 the named file outranked the shell, and said which file it was")
        absent = run_child(child, url2, "0", "1", "0.4", PIPE,
                           env={"PT_DOTENV": os.path.join(TMP, "not-there.env")})
        ok("a run pointed at a .env that is not there says so, instead of reading this checkout's and claiming otherwise",
           "no such file" in absent.stdout and env_here not in absent.stdout,
           next((l.strip()[:150] for l in absent.stdout.splitlines() if "no such file" in l), "not said"))
        hb = mod2._endpoint_health_block()
        ok("the health block names the queue directory and says whether it is shared",
           hb.get("queueShared") is True and hb.get("queueDir", "").endswith("shared-queue"),
           f"queueDir={hb.get('queueDir')} shared={hb.get('queueShared')}")
        a = subprocess.Popen([sys.executable, child, url2, "4", "5", "1", PIPE],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             encoding="utf-8", errors="replace", cwd=ROOT,
                             env=dict(os.environ, PT_DOTENV="off", **env_shared))
        time.sleep(1.5)                      # let A take the shared queue and start holding it
        held_there = os.path.exists(p2)
        b = run_child(child, url2, "1", "5", "1", PIPE, env=env_shared)
        aout, _ = a.communicate(timeout=120)
        sb = stats_of(b.stdout)
        ok("two processes queueing through one shared directory still take turns",
           "ACQUIRED=True" in aout and "ACQUIRED=True" in b.stdout and sb.get("contended")
           and sb.get("waited", 0) >= 1 and "ours after waiting" in b.stdout,
           next((l.strip() for l in b.stdout.splitlines()
                 if "ours after waiting" in l), f"waited {sb.get('waited')}s")[:150])
        ok("and the queue they met at is in the shared directory, while the checkout's own .locks stayed empty",
           held_there and not [n for n in os.listdir(os.path.join(mod2._SCRIPT_DIR, ".locks"))
                               if f"{h10(url2)}" in n]
           if os.path.isdir(os.path.join(mod2._SCRIPT_DIR, ".locks")) else held_there,
           os.path.relpath(p2, ROOT))

        # A neighbour that has not been told to share: its breadcrumb must be named, in the log and in
        # health. Simulated by planting the record a second checkout would write, with a live pid.
        keeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(40)"])
        os.makedirs(hints, exist_ok=True)
        other_ck = os.path.join(TMP, "another-checkout")
        os.makedirs(other_ck, exist_ok=True)
        ckey = hashlib.sha1(os.path.abspath(other_ck).encode("utf-8")).hexdigest()[:10]

        def plant(host, crumb_path, pid):
            hkey = hashlib.sha1(host.encode("utf-8")).hexdigest()[:10]
            json.dump({"host": host, "checkout": other_ck, "site": "neighbour-checkout",
                       "pid": pid, "at": time.time(),
                       "queue_dir": os.path.join(other_ck, ".locks")},
                      io.open(os.path.join(crumb_path, f"{hkey}-{ckey}.json"), "w",
                              encoding="utf-8"))
            return os.path.join(crumb_path, f"{hkey}-{ckey}.json")

        crumb = plant(f"127.0.0.1:{port2}", hints, keeper.pid)
        nb = run_child(child, url2, "0", "1", "0.4", PIPE, env=env_shared)
        ok("a neighbour checkout asking the same endpoint is named in the run log, by site and directory",
           "other checkout(s)" in nb.stdout and "neighbour-checkout" in nb.stdout
           and "another-checkout" in nb.stdout,
           next((l.strip() for l in nb.stdout.splitlines() if "other checkout" in l),
                "not said")[:200])
        ok("and it names the breadcrumb the neighbour left, not a guess about who might be there",
           os.path.exists(crumb), "the record the neighbour wrote is what was read")
        keeper.terminate()
        try:
            keeper.wait(timeout=5)
        except subprocess.TimeoutExpired:
            keeper.kill()
        gone = run_child(child, url2, "0", "1", "0.4", PIPE, env=env_shared)
        ok("a breadcrumb whose process is gone is treated as litter, not as a neighbour",
           "other checkout(s)" not in gone.stdout and not os.path.exists(crumb),
           f"warning said: {'other checkout(s)' in gone.stdout}; breadcrumb left on disk: "
           f"{os.path.exists(crumb)}")

        # Unshared: the warning exists to point at exactly this state, and --status says which queue a
        # checkout is using.
        port3 = free_port()
        url3 = f"http://127.0.0.1:{port3}/v1"
        keeper2 = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(40)"])
        crumb3 = plant(f"127.0.0.1:{port3}", hints, keeper2.pid)
        unshared = run_child(child, url3, "0", "1", "0.4", PIPE,
                             env={"PT_ENDPOINT_HINT_DIR": hints}, drop=("PT_ENDPOINT_LOCK_DIR",))
        ok("when no shared directory is set, the neighbour is reported as not taking turns, with the fix named",
           "each queue in its own .locks" in unshared.stdout and "PT_ENDPOINT_LOCK_DIR" in unshared.stdout,
           next((l.strip() for l in unshared.stdout.splitlines()
                 if "own .locks" in l or "PT_ENDPOINT_LOCK_DIR" in l), "not said")[:170])
        keeper2.terminate()
        try:
            keeper2.wait(timeout=5)
        except subprocess.TimeoutExpired:
            keeper2.kill()
        st = subprocess.run([sys.executable, PIPE, "--status"], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", cwd=ROOT, timeout=120,
                            env={k: v for k, v in os.environ.items()
                                 if k != "PT_ENDPOINT_LOCK_DIR"} | {"LLAMA_CPP_URL": url3,
                                                                   "PT_ENDPOINT_HINT_DIR": hints,
                                                                   "PT_DOTENV": "off"})
        ok("--status names the queue directory and says plainly that it is this checkout's own",
           "queue directory" in st.stdout and "this checkout only" in st.stdout,
           next((l.strip() for l in st.stdout.splitlines() if "queue directory" in l),
                "not said")[:170])
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # ── J. a holder whose process is gone is not busy ───────────────────
    print("\nJ. a claim left by a dead process is taken over, not waited for")
    port4 = free_port()
    url4 = f"http://127.0.0.1:{port4}/v1"
    j_dir = os.path.join(TMP, "j-queue")
    saved_lockdir = os.environ.get("PT_ENDPOINT_LOCK_DIR")
    os.environ["PT_ENDPOINT_LOCK_DIR"] = j_dir      # plant and claim must be told the same thing
    try:
        modJ = load_module(url4)
        p4 = modJ.endpoint_lock_path()
        ok("this section's plant and its claimant read the same queue file",
           os.path.normcase(os.path.dirname(p4)) == os.path.normcase(j_dir), p4)
        gone = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.2)"])
        gone.wait()
        fresh_planted = {"url": url4, "site": "crashed-neighbour", "pid": gone.pid, "mode": "daily",
                         "stage": "classifying", "started_at": time.time() - 40,
                         "heartbeat_at": time.time()}      # deliberately FRESH: only the process died
        os.makedirs(os.path.dirname(p4), exist_ok=True)
        json.dump(fresh_planted, io.open(p4, "w", encoding="utf-8"))
        ok("the engine agrees that that process is not running", not modJ._pid_alive(gone.pid),
           f"pid {gone.pid}, heartbeat 0s ago, stale window {modJ.ENDPOINT_STALE_SECONDS}s")
        started = time.time()
        took = run_child(child, url4, "0", "8", "1", PIPE, timeout=180)
        waited = time.time() - started
        ok("the queue is taken over at once instead of after the 15-minute stale window",
           "ACQUIRED=True" in took.stdout and waited < 60 and "process is gone" in took.stdout,
           f"{waited:.1f}s to acquire; the stale window is {modJ.ENDPOINT_STALE_SECONDS}s")
        ok("and the takeover names the crashed holder and the stage it never came back from",
           "crashed-neighbour" in took.stdout and "classifying" in took.stdout,
           next((l.strip()[:170] for l in took.stdout.splitlines() if "process is gone" in l),
                "not said"))
        took_line = next((l for l in took.stdout.splitlines() if l.startswith("TOOK=")), "")
        ok("the takeover is recorded in the run's own account of the queue",
           "crashed-neighbour" in took_line and "classifying" in took_line
           and f'"pid": {gone.pid}' in took_line,
           took_line[:150] or "the child printed no TOOK= line")
        json.dump(dict(fresh_planted, heartbeat_at=time.time()), io.open(p4, "w", encoding="utf-8"))
        dead_status = subprocess.run([sys.executable, PIPE, "--status"], capture_output=True, text=True,
                                     encoding="utf-8", errors="replace", cwd=ROOT, timeout=120,
                                     env=dict(os.environ, LLAMA_CPP_URL=url4, PT_DOTENV="off"))
        ok("--status says \"process gone\" for a claim whose process exited, rather than \"active\"",
           "process gone" in dead_status.stdout and "crashed-neighbour" in dead_status.stdout
           and "active)" not in dead_status.stdout,
           next((l.strip()[:170] for l in dead_status.stdout.splitlines()
                 if "crashed-neighbour" in l), "not reported"))
    finally:
        if saved_lockdir is None:
            os.environ.pop("PT_ENDPOINT_LOCK_DIR", None)
        else:
            os.environ["PT_ENDPOINT_LOCK_DIR"] = saved_lockdir

    # ── K. the site's own lock, not just the endpoint queue ───────────────
    print("\nK. the site's own lock answers the same question: is that process running?")
    # Measured on the deployment's update server: a fast run interrupted by `systemctl restart` left its
    # site lock behind with its heartbeat frozen at the moment it died. The next fast run waited out the
    # ten minute stale window on a pid that had exited, and `--status` printed "✓ active" the whole time.
    # The endpoint queue was taught the difference in 3.14.2; the site's own lock had never been asked.
    site_dir = os.path.join(TMP, "lock-site")
    os.makedirs(site_dir, exist_ok=True)
    json.dump({"slug": "lockcheck", "name": {"en": "Lock check"},
               "base_url": "https://lockcheck.pages.dev", "languages": ["en"],
               "default_language": "en"},
              io.open(os.path.join(site_dir, "site.json"), "w", encoding="utf-8"))
    # A run needs the two files the pipeline dies without, and it is given the smallest honest pair: one
    # tracker, and one feed on a port nothing listens on, so the run reaches the lock question quickly and
    # then has nothing to fetch. A fixture that fetches a deployment's 72 feeds would make this check slow
    # and network-dependent, and would say nothing more.
    json.dump([{"id": "lock-check-tracker", "name": "Lock check tracker",
                "description": "a tracker that exists so a run has something to classify into",
                "keywords": ["lock", "check"], "phases": ["started", "stalled"], "core": True}],
              io.open(os.path.join(site_dir, "categories.json"), "w", encoding="utf-8"))
    json.dump([["lock-check-dead-feed", "http://127.0.0.1:9/no-such-feed.xml", 3, "Lock Check Feed"]],
              io.open(os.path.join(site_dir, "rss-feeds.json"), "w", encoding="utf-8"))
    senv = dict(os.environ, PT_SITE_DIR=site_dir, PT_DOTENV="off")
    slock = os.path.join(site_dir, ".locks", "ai-update.lock")
    os.makedirs(os.path.dirname(slock), exist_ok=True)

    gone = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.2)"])
    gone.wait()
    ok("this checker's dead holder really has exited, so a takeover here is not a false positive",
       gone.poll() is not None, f"pid {gone.pid}")
    json.dump({"pid": gone.pid, "mode": "fast", "stage": "translating",
               "started_at": time.time() - 500, "heartbeat_at": time.time() - 430},
              io.open(slock, "w", encoding="utf-8"))
    st = subprocess.run([sys.executable, PIPE, "--status"], capture_output=True, text=True,
                        encoding="utf-8", errors="replace", cwd=ROOT, timeout=120, env=senv)
    line = next((l for l in (st.stdout or "").splitlines() if l.startswith("Lock:")), "")
    ok("--status says the process behind a site lock is gone, instead of calling it active",
       "GONE" in line and "active" not in line, line[:170] or (st.stdout or "")[:120])

    dead_run = subprocess.run([sys.executable, PIPE, "--fast", "--skip-upload"], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", cwd=ROOT, timeout=300,
                              env=dict(senv, LLAMA_CPP_URL="http://127.0.0.1:8080/v1",
                                       PT_ENDPOINT_LOCK_DIR=os.path.join(TMP, "lock-queue")))
    slog = (dead_run.stdout or "") + (dead_run.stderr or "")
    ok("a fast run takes a site lock whose holder has exited, without waiting for the stale window",
       "the lock holder's process is gone" in slog and str(gone.pid) in slog,
       next((l.strip()[:170] for l in slog.splitlines() if "holder's process is gone" in l),
            slog[:150] or "no takeover line in the log"))
    ok("and the sentence names the stage that run never came back from",
       "translating" in slog, "the stage is carried into the takeover")

    live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    json.dump({"pid": live.pid, "mode": "fast", "stage": "classifying",
               "started_at": time.time() - 30, "heartbeat_at": time.time() - 5},
              io.open(slock, "w", encoding="utf-8"))
    st2 = subprocess.run([sys.executable, PIPE, "--status"], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", cwd=ROOT, timeout=120, env=senv)
    line2 = next((l for l in (st2.stdout or "").splitlines() if l.startswith("Lock:")), "")
    ok("a lock whose process answers is reported active, which is the only way that word means anything",
       "✓ active" in line2, line2[:170] or (st2.stdout or "")[:120])
    json.dump({"pid": "?", "mode": "fast", "stage": "starting",
               "started_at": time.time() - 20, "heartbeat_at": time.time() - 10},
              io.open(slock, "w", encoding="utf-8"))
    st3 = subprocess.run([sys.executable, PIPE, "--status"], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", cwd=ROOT, timeout=120, env=senv)
    line3 = next((l for l in (st3.stdout or "").splitlines() if l.startswith("Lock:")), "")
    ok("a lock carrying no pid says liveness could not be checked, instead of guessing it",
       "no pid" in line3, line3[:190] or (st3.stdout or "")[:120])
    live.terminate()
    live.wait()

    # ── L. the check itself, and what it is allowed to write ─────────────────
    print("\nL. this check wrote nothing into the checkout it lives in")
    # Measured, and the reason this section exists: the stopped-run report built in process by section G
    # was written to `app/health.json` of whichever site the engine instance believed it was running for.
    # Without PT_SITE_DIR that was this checkout — the live deployment — so the site's run report claimed
    # 42 invented articles, an endpoint on a port chosen here, and an 8-minute wait behind `neighbour-site`.
    # The General settings page displayed that as this machine's last run.
    after = watch_runtime()
    changed = sorted(k for k, v in watched.items() if after[k] != v)
    ok("no runtime file of this checkout moved: not its run report, site lock, payload, seen store "
       "or translation cache",
       not changed, (f"moved: {changed}" if changed
                     else f"fingerprints identical across {len(watched)} runtime file(s)"))
    rows_after = corpus_rows()
    ok("and the fetch corpus this checkout shares with its other sites gained no rows from this check "
       "\u2014 opening it is fair, filling it with fixtures is not",
       rows_before == rows_after, f"{rows_before} -> {rows_after}")
    # And the corpus this check does own proves the child really fetched. Without that, the isolation above
    # could be satisfied by a run that never reached a fetch at all — which is how a green row stops
    # meaning anything.
    sc, bad = {}, []
    if os.path.exists(SCRATCH_CORPUS):
        import sqlite3
        con = sqlite3.connect(SCRATCH_CORPUS)
        try:
            sc = {t: con.execute(f"select count(*) from {t}").fetchone()[0]
                  for t in ("articles", "feeds")}
            bad = con.execute("select url, fails, last_status from feeds").fetchall()
        finally:
            con.close()
        ok("and the fetch this check did was recorded, in the corpus this check owns",
           sc.get("feeds", 0) >= 1 and any("127.0.0.1" in (u or "") for u, _f, _s in bad),
           json.dumps({"counts": sc, "feeds": [u for u, _f, _s in bad][:2]}))
    else:
        ok("and the fetch this check did was recorded, in the corpus this check owns", False,
           f"nothing at {SCRATCH_CORPUS} — PT_CORPUS={os.environ.get('PT_CORPUS')}")
    fake = os.path.join(SCRATCH_SITE, "app", "health.json")
    fixture = {}
    if os.path.exists(fake):
        try:
            fixture = json.load(io.open(fake, encoding="utf-8"))
        except (OSError, ValueError):
            fixture = {}
    ok("and the report this check invented did get written — into the scratch site, which is the only "
       "way the silence above counts as isolation rather than as a write that never happened",
       fixture.get("counts", {}).get("articles") == 42 and fixture.get("published") is False,
       json.dumps({"articles": (fixture.get("counts") or {}).get("articles"),
                   "published": fixture.get("published"),
                   "where": os.path.relpath(fake, TMP)}))

    # ── M. a stage that runs for nine minutes still reports in ────────────────
    print("\nM. a long stage pulses its own heartbeat, and only its own claims")
    # Measured on the update server during an ordinary fast run: classifying took nine minutes while the
    # site lock's heartbeat aged to 505 seconds — past the five-minute stale window — because heartbeats
    # were written only at stage boundaries, and the `_heartbeat_thread` written to pulse them was never
    # started by anything. Asking the pid (3.14.5) is what protects a live run; a heartbeat that stops is
    # still the instrument another checkout reads on a machine carrying several sites.
    pulser = os.path.join(TMP, "pulser.py")
    io.open(pulser, "w", encoding="utf-8").write(
        "import importlib.util, io, json, os, sys, time\n"
        "spec = importlib.util.spec_from_file_location('eng', sys.argv[1])\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        "site = os.environ['PT_SITE_DIR']\n"
        "m.acquire_lock('fast')\n"
        "p = os.path.join(site, '.locks', 'ai-update.lock')\n"
        "def stamp():\n"
        "    return json.load(io.open(p, encoding='utf-8')) if os.path.exists(p) else {}\n"
        "first = stamp()\n"
        "m._RUN_MODE = 'fast'; m._RUN_STAGE = 'classifying'; m._LAST_PULSE = time.time() - 600\n"
        "pulsed = m._pulse_if_due('classifying')\n"
        "second = stamp()\n"
        "m._LAST_PULSE = time.time()\n"
        "again = m._pulse_if_due('classifying')\n"
        "third = stamp()\n"
        "print(json.dumps({'pulsed': pulsed, 'stage': second.get('stage'), 'mode': second.get('mode'),\n"
        "                  'advanced': float(second.get('heartbeat_at', 0)) > float(first.get('heartbeat_at', 0)),\n"
        "                  'rate_limited': (not again) and float(third.get('heartbeat_at', 0)) ==\n"
        "                                   float(second.get('heartbeat_at', 0))}))\n")
    pulse_site = new_site_dir("pulse")
    pres = run_child(pulser, os.path.join(ROOT, "ai-analyze-prod.py"),
                     env={"PT_SITE_DIR": pulse_site})
    ptxt = (pres.stdout or "") + (pres.stderr or "")
    pj = {}
    for line in (pres.stdout or "").splitlines():
        if line.strip().startswith("{"):
            try:
                pj = json.loads(line)
            except ValueError:
                pass
    ok("a run in the middle of a long stage advances its own lock heartbeat and names the stage it is in",
       pj.get("pulsed") and pj.get("advanced") and pj.get("stage") == "classifying"
       and pj.get("mode") == "fast",
       json.dumps(pj) if pj else ptxt[:180])
    ok("and it does not rewrite the lock for every one of 700 items — the pulse is rate-limited, and "
       "this row only means anything because the first pulse landed",
       pj.get("pulsed") and pj.get("advanced") and pj.get("rate_limited"),
       json.dumps(pj) if pj else "no json from the child")

    loner = os.path.join(TMP, "loner.py")
    io.open(loner, "w", encoding="utf-8").write(
        "import importlib.util, json, os, sys, time\n"
        "spec = importlib.util.spec_from_file_location('eng', sys.argv[1])\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        "site = os.environ['PT_SITE_DIR']\n"
        "m._RUN_LOCK_HELD = False; m._LAST_PULSE = time.time() - 600\n"
        "pulsed = m._pulse_if_due('asking the model one question')\n"
        "print(json.dumps({'pulsed': pulsed,\n"
        "                  'lock': os.path.exists(os.path.join(site, '.locks', 'ai-update.lock'))}))\n")
    loner_site = new_site_dir("loner")
    lres = run_child(loner, os.path.join(ROOT, "ai-analyze-prod.py"),
                     env={"PT_SITE_DIR": loner_site})
    lj = {}
    for line in (lres.stdout or "").splitlines():
        if line.strip().startswith("{"):
            try:
                lj = json.loads(line)
            except ValueError:
                pass
    ok("and a process that owns no site lock leaves no site lock behind when it pulses — the rule that "
       "an endpoint claim is not a site lock still holds inside the new helper",
       lj.get("lock") is False and lj.get("pulsed") is False,
       json.dumps(lj) if lj else (lres.stdout or lres.stderr or "")[:180])

    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} problem(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
