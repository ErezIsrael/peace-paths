#!/usr/bin/env python3
"""Does the AI transport work against an endpoint that is not llama.cpp, and does a stage reach the
reader as a label?

Two things an operator meets the first time they point this engine at a hosted endpoint, both measured
on 2026-12-04 while trying exactly that:

  * the pipeline sent `chat_template_kwargs` — a llama.cpp extension — on every call. A strict
    OpenAI-shaped endpoint refuses a request over a key it does not know (HTTP 400 "Unsupported
    parameter" / "Additional properties are not allowed"), and the retry loop spent 30 s then 60 s on
    that sentence before giving up;
  * the stage ladder printed `1. {'name': 'Issue Publicatio…` because a model's stage object had been
    `str()`-ed into `categories.json`, where older pins left it.

No real model is involved. Every endpoint here is a fixture on 127.0.0.1 that answers in a chosen way,
so what is under test is the transport and the label, not any model's judgement.

  A. an endpoint that knows the extension gets it, and the answer is used;
  B. an endpoint that refuses the request *naming that key* is asked again without it, once, with no
     waiting — and it is not offered the key again for the rest of the run;
  C. a 4xx that is not about that key (a model this endpoint does not serve) is answered at once: one
     request, no backoff, and what the endpoint said is what the operator reads;
  D. a wrong key (401) is not retried either;
  E. a busy endpoint (429, 503) is still waited for — that is the case the backoff exists for;
  F. a stage written as an object, or as the repr of one, reaches `_phase_stages` and `load_categories`
     as the label the ladder prints, and a file needing that is reported rather than fixed in silence;
  G. and none of this wrote into this checkout: no payload, no lock, no state, no staging.

Run: python tools/check-ai-transport.py
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    except Exception:                                            # noqa: BLE001
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBLEMS = []


def check(label, ok, detail=""):
    print(f"  [{'OK  ' if ok else 'FAIL'}] {label}" + (f" — {detail}" if detail else ""))
    if not ok:
        PROBLEMS.append(label)
    return ok


def load_pipeline():
    """The engine as a module, aimed at a scratch site so it cannot touch a live one."""
    scratch_site = tempfile.mkdtemp(prefix="pt-transport-site-")
    os.environ["PT_SITE_DIR"] = scratch_site
    spec = importlib.util.spec_from_file_location("pt_engine",
                                                  os.path.join(ROOT, "ai-analyze-prod.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, scratch_site


# ── the fixture endpoint ─────────────────────────────────────────────────────────────────────────
class Fixture(BaseHTTPRequestHandler):
    """Answers whatever `script` says for the next request, and remembers every body it was sent."""

    script = []                      # list of dicts: {"code": int, "body": str} or {"json": {...}}
    seen = []                        # one parsed request body per request received

    def log_message(self, *args):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n)
        try:
            self.seen.append(json.loads(raw.decode("utf-8", "replace")))
        except Exception:                                          # noqa: BLE001
            self.seen.append({})
        step = self.script[min(len(self.seen) - 1, len(self.script) - 1)]
        if "json" in step:
            out = json.dumps(step["json"]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
        else:
            out = step["body"].encode()
            self.send_response(step["code"])
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


def serve(script):
    Fixture.script, Fixture.seen = script, []
    srv = HTTPServer(("127.0.0.1", 0), Fixture)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


ANSWER = {"choices": [{"message": {"role": "assistant", "content": '{"ok": true}'}}]}
BODY = {"model": "fixture-model", "messages": [{"role": "user", "content": "hi"}],
        "chat_template_kwargs": {"enable_thinking": False}}


def main():
    P, scratch_site = load_pipeline()
    runtime = {p: os.path.join(ROOT, p) for p in ("app/data.json", "staging", ".state", ".locks")}
    before = {p: (os.path.getmtime(p) if os.path.exists(p) else None) for p in runtime.values()}

    P.AI_MODEL = "fixture-model"
    P.LLAMA_API_KEY = ""

    def call(mod, port, **kw):
        mod.LLAMA_CPP_URL = f"http://127.0.0.1:{port}"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got = mod._post_llm(dict(BODY), timeout=15, **kw)
        return got, out.getvalue()

    print("\nA. an endpoint that knows the extension is sent it")
    s = serve([{"json": ANSWER}])
    P._TEMPLATE_KWARGS_OK = True
    got, out = call(P, s.server_port)
    check("the request carried chat_template_kwargs", Fixture.seen and "chat_template_kwargs" in Fixture.seen[0])
    check("and the answer came back", isinstance(got, dict) and "choices" in got, f"{type(got).__name__}")
    s.shutdown()

    print("\nB. an endpoint that refuses over that key is asked again without it")
    s = serve([{"code": 400,
                "body": '{"error":{"message":"Additional properties are not allowed '
                        '(\'chat_template_kwargs\' was unexpected)"}}'},
               {"json": ANSWER}, {"json": ANSWER}])
    P._TEMPLATE_KWARGS_OK = True
    t0 = time.time()
    got, out = call(P, s.server_port)
    dt = time.time() - t0
    check("the refusal was understood, and said in the run", "does not know chat_template_kwargs" in out,
          [ln.strip() for ln in out.splitlines() if "chat_template_kwargs" in ln][:1])
    check("it cost no backoff at all", dt < 5, f"{dt:.1f}s")
    check("the second attempt carried no such key",
          len(Fixture.seen) == 2 and "chat_template_kwargs" not in Fixture.seen[1],
          f"{len(Fixture.seen)} request(s)")
    check("and the run got its answer", isinstance(got, dict) and "choices" in got)
    # remembered for the rest of the run: a later call does not offer the key to be refused again
    got2, _ = call(P, s.server_port)
    check("the next call is sent without it, without being refused first",
          "chat_template_kwargs" not in Fixture.seen[2] and isinstance(got2, dict),
          f"{len(Fixture.seen)} request(s) total")
    s.shutdown()

    print("\nC. a 4xx about anything else is an answer, not a busy server")
    s = serve([{"code": 400, "body": '{"error":{"message":"The model `gpt-9-turbo` does not exist"}}'},
               {"json": ANSWER}])
    P._TEMPLATE_KWARGS_OK = True
    t0 = time.time()
    got, out = call(P, s.server_port)
    dt = time.time() - t0
    check("one request, then stop: nothing is retried", len(Fixture.seen) == 1,
          f"{len(Fixture.seen)} request(s) in {dt:.1f}s")
    check("no backoff was spent", dt < 5, f"{dt:.1f}s")
    check("what the endpoint said is what the operator reads",
          "does not exist" in out and "Not retried" in out,
          [ln.strip() for ln in out.splitlines() if "does not exist" in ln][:1])
    check("and the caller is told there is no answer", got is None)
    s.shutdown()

    print("\nD. a wrong key is reported, not waited on")
    s = serve([{"code": 401, "body": '{"error":{"message":"Incorrect API key provided"}}'},
               {"json": ANSWER}])
    got, out = call(P, s.server_port)
    check("401 is not retried", len(Fixture.seen) == 1 and got is None, f"{len(Fixture.seen)} request(s)")
    check("with the endpoint's own sentence", "Incorrect API key" in out)
    s.shutdown()

    print("\nE. a busy endpoint is still waited for — that is what the backoff is for")
    s = serve([{"code": 429, "body": "slow down"}, {"code": 503, "body": "slot busy"}, {"json": ANSWER}])
    got, out = call(P, s.server_port, retries=3, backoff=0)
    check("429 and 503 are retried until the endpoint answers",
          len(Fixture.seen) == 3 and isinstance(got, dict), f"{len(Fixture.seen)} request(s)")
    check("and the waiting is reported", "busy/unreachable" in out,
          [ln.strip() for ln in out.splitlines() if "busy/unreachable" in ln][:1])
    s.shutdown()

    print("\nF. a stage reaches the reader as the label the ladder prints")
    # Languages the fixture site publishes: a stage in the site's own languages is the live site's
    # shape (Peace Paths writes he/en/ar stages by hand), and flattening one of those would delete a
    # translation — the opposite of what this fix is for.
    P._langs = lambda: ("en", "he", "ar")
    obj = {"name": "Issue Publication", "description": "Release of a new weekly issue."}
    repr_of_obj = str(obj)
    got = P._phase_stages([obj, repr_of_obj,
                           {"en": "Ceasefire extensions", "he": "הארכת הפסקת אש"},
                           "plain stage"])
    check("an object becomes its label, not its repr", got[0] == "Issue Publication", repr(got[0]))
    check("a string written as the repr of an object is unwrapped the same way",
          got[1] == "Issue Publication", repr(got[1]))
    check("a stage in the site's own languages is kept whole, so the frontend can translate it",
          got[2] == {"en": "Ceasefire extensions", "he": "הארכת הפסקת אש"}, repr(got[2]))
    check("a plain label is left exactly as written", got[3] == "plain stage", repr(got[3]))
    check("no stage reaches the ladder as a Python repr",
          not any(isinstance(s, str) and s.strip().startswith("{") for s in got), repr(got))
    check("and the ladder is capped at 6 rungs", len(P._phase_stages(["s%d" % i for i in range(9)])) == 6)

    cats = [
        {"id": "t1", "name": {"en": "T1"}, "description": {"en": "d"}, "keywords": ["k"],
         "phases": ["{'name': 'Nightly/Beta Preview', 'description': 'Early builds.'}",
                    "Stable Release Announcement"]},
        {"id": "t2", "name": {"en": "T2"}, "description": {"en": "d"}, "keywords": ["k"],
         "phases": [{"en": "Sanctions lifted", "he": "הסרת סנקציות"}, "Talks held"]},
    ]
    scratch = tempfile.mkdtemp(prefix="pt-transport-cats-")
    path = os.path.join(scratch, "categories.json")
    with io.open(path, "w", encoding="utf-8") as f:
        json.dump(cats, f)
    P.CATEGORIES_FILE = path
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        cat_map, _ids, _core, _kw = P.load_categories()
    said = out.getvalue()
    check("a categories.json left by an older pin is read as labels",
          cat_map["t1"]["phases"] == ["Nightly/Beta Preview", "Stable Release Announcement"],
          repr(cat_map["t1"]["phases"]))
    check("a hand-written stage in the site's languages is not touched",
          cat_map["t2"]["phases"][0] == {"en": "Sanctions lifted", "he": "הסרת סנקציות"},
          repr(cat_map["t2"]["phases"][0]))
    check("and only the artifact stages counted as needing a label",
          "1 stage" in said, [ln.strip() for ln in said.splitlines() if "stage(s)" in ln][:1])
    check("and the file is not repaired in silence", "not plain labels" in said,
          [ln.strip() for ln in said.splitlines() if "not plain labels" in ln][:1])

    print("\nG. this check touched none of this checkout's runtime files")
    for label, path in (("payload", runtime["app/data.json"]),):
        after = os.path.getmtime(path) if os.path.exists(path) else None
        check(f"{label} unchanged", after == before[path], path)
    for name in ("staging", ".state", ".locks"):
        p = runtime[name]
        after = os.path.getmtime(p) if os.path.exists(p) else None
        check(f"{name} unchanged", after == before[p], p)
    for d in (scratch_site, scratch):
        shutil.rmtree(d, ignore_errors=True)

    print(f"\n{len(PROBLEMS)} problem(s)" if PROBLEMS else "\nall checks passed")
    return 1 if PROBLEMS else 0


if __name__ == "__main__":
    sys.exit(main())
