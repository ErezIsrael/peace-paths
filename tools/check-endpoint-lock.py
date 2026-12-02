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
  H. `pt doctor` states the queue, and names a neighbour standing in front of this site.

The wait budget is `endpoint_wait_minutes` (site.json → tuning), so B proves the knob moves behaviour
and not a symbol. The poll interval is an engine constant and is shortened here on purpose: the budget
is the decision, looking more often is not.

Run: python tools/check-endpoint-lock.py
"""
import ast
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

TMP = os.path.join(tempfile.gettempdir(), "pt-endpoint-check")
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
    """The engine, pointed at an endpoint nobody answers."""
    os.environ["LLAMA_CPP_URL"] = url
    import importlib.util
    spec = importlib.util.spec_from_file_location("pt_ep_" + str(len(sys.modules)),
                                                  os.path.join(ROOT, "ai-analyze-prod.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    mod.LLAMA_CPP_URL = url
    return mod


CHILD = '''
import importlib.util, json, os, sys, time
url, hold, wait, poll = sys.argv[1], float(sys.argv[2]), int(sys.argv[3]), float(sys.argv[4])
os.environ["LLAMA_CPP_URL"] = url
spec = importlib.util.spec_from_file_location("m", sys.argv[5])
m = importlib.util.module_from_spec(spec); sys.modules["m"] = m; spec.loader.exec_module(m)
m.LLAMA_CPP_URL = url
m.ENDPOINT_WAIT_MINUTES = wait
m.ENDPOINT_POLL_SECONDS = poll
got = m.acquire_endpoint_lock("fast")
print("ACQUIRED=%s" % got, flush=True)
if got:
    for stage in ("classifying", "translating"):
        m._write_heartbeat(os.getpid(), "fast", stage)
        time.sleep(hold / 2.0)
    seen = m._endpoint_read(m.endpoint_lock_path()) or {}
    print("STAGE=%s" % seen.get("stage"), flush=True)
    m.release_endpoint_lock()
st = m._ENDPOINT_STATS
print("STATS=%s" % json.dumps({"waited": st["waitedSeconds"], "contended": st["contended"],
                               "timedOut": st["timedOut"], "queued": st["queued"],
                               "disabled": st["disabled"], "heldByUs": bool(m._ENDPOINT_LOCK_PATH)}),
      flush=True)
'''


def run_child(script, *argv, env=None, timeout=120):
    e = dict(os.environ)
    e.pop("PT_ENDPOINT_LOCK", None)
    if env:
        e.update(env)
    return subprocess.run([sys.executable, script] + list(argv), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", cwd=ROOT,
                          timeout=timeout, env=e)


def stats_of(out):
    for line in out.splitlines():
        if line.startswith("STATS="):
            return json.loads(line[6:])
    return {}


def main():
    shutil.rmtree(TMP, ignore_errors=True)
    os.makedirs(TMP, exist_ok=True)
    child = os.path.join(TMP, "child.py")
    io.open(child, "w", encoding="utf-8").write(CHILD)

    # An endpoint nobody answers, on a port nobody else is using: the queue is keyed by host, so this
    # run's lock file cannot collide with the checkout's own deployment run.
    port = free_port()
    url = f"http://127.0.0.1:{port}/v1"
    mod = load_module(url)
    path = mod.endpoint_lock_path()
    print(f"\nA. two processes, one endpoint: the second waits its turn")
    ok("the queue file lives with the engine, not with the site",
       bool(path) and os.path.dirname(path) == os.path.join(mod._SCRIPT_DIR, ".locks")
       and os.sep + "sites" + os.sep not in path,
       os.path.relpath(path, ROOT) if path else "no path")

    a = subprocess.Popen([sys.executable, child, url, "4", "5", "1",
                          os.path.join(ROOT, "ai-analyze-prod.py")],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace", cwd=ROOT)
    time.sleep(1.5)                      # let A take the queue and start holding it
    exists = os.path.exists(path)
    holder = mod._endpoint_read(path) or {}
    b = run_child(child, url, "1", "5", "1", os.path.join(ROOT, "ai-analyze-prod.py"))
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
    ok("when both are finished nothing is left holding the queue",
       not os.path.exists(path), "file gone" if not os.path.exists(path) else "still there")

    print("\nB. the wait budget is a decision, and it is configuration")
    default_wait = mod.ENDPOINT_WAIT_MINUTES
    planted = {"url": url, "site": "neighbour-site", "pid": 999999, "mode": "fast",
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
                        env=dict(os.environ, LLAMA_CPP_URL=url))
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
        import hashlib
        planted_path = os.path.join(mod._SCRIPT_DIR, ".locks",
                                    "ai-endpoint-" + hashlib.sha1(host.encode("utf-8")).hexdigest()[:10]
                                    + ".lock")
        os.makedirs(os.path.dirname(planted_path), exist_ok=True)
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

    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} problem(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
