#!/usr/bin/env python3
"""Does this site introduce itself correctly, on the wire, to the feeds it reads?

Two things were measured before this check existed (2026-12-06):

  * every site built from this engine knocked on publishers' doors as `PeaceMeter/1.0`, a name from a
    predecessor project that no longer exists, and
  * five of the 72 configured feeds refuse this machine outright (403/406) for *every* user-agent including a
    desktop browser's, and a run calls them healthy only because the corpus holds their validators and
    conditional GET answers 304 — the blocked body is never asked for again.

The second fact is why the name is free to change, and why this check does not go hunting for it on the public
network: what a user-agent decides is the publisher's business, and no string we choose changes it. What is
ours, and what this check measures, is that the string names *this* site, that it reaches the request the
pipeline actually sends, and that the engine carries no deployment's name in its code.

Offline: the HTTP server the wire row measures against is started by this check on 127.0.0.1.

One plumbing rule runs through the whole file. **The child answers in a file, never on stdout.** Importing
`ai-analyze-prod.py` replaces `sys.stdout` with a fresh TextIOWrapper when the inherited encoding is not UTF-8
(line 91), and a check that asked for its answer on stdout then sometimes gets rc=0 and no output at all — a
failing row that measured nothing but the plumbing. That is how this file was written the second time.
"""
import importlib.util          # noqa: F401  (kept: the child pattern mirrors how the engine is loaded)
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading

NL = chr(10)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except (AttributeError, ValueError):
        pass

fails = []
ANSWER = os.path.join(tempfile.gettempdir(), "pt-identity-answer-%d.json" % os.getpid())


def ok(label, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {label}" + (f" — {detail}" if detail else ""))
    if not cond:
        fails.append(label)


def skip(label, why):
    print(f"  [skip] {label} — {why}")


def finish():
    print(("PASS: " if not fails else "FAIL: ") + f"{len(fails)} problem(s)")
    return 1 if fails else 0


def scratch_site():
    """A site built from the shipped examples, for a checkout that has no site.json of its own."""
    d = os.path.join(tempfile.gettempdir(), "pt-identity-%d" % os.getpid())
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    for f in os.listdir(ROOT):
        if f.endswith(".example.json"):
            io.open(os.path.join(d, f.replace(".example.json", ".json")), "w", encoding="utf-8").write(
                io.open(os.path.join(ROOT, f), encoding="utf-8", newline="").read())
    sp = os.path.join(d, "site.json")
    cfg = json.load(io.open(sp, encoding="utf-8"))
    cfg["slug"] = "example-site"
    cfg["base_url"] = "https://example-site.example.org/"
    io.open(sp, "w", encoding="utf-8").write(json.dumps(cfg, ensure_ascii=False))
    return d


def site_dir():
    """The site whose identity is being measured, and where it came from.

    A deployment reads its own `site.json`. The engine checkout has none, and skipping there would leave the
    mechanism unmeasured in exactly the tree where it is authored — so the shipped example is copied to a
    scratch directory and used, and the provenance is printed. A check that measures a mock and reports it as
    the deployment's is worse than one that says which it measured.
    """
    explicit = os.environ.get("PT_SITE_DIR", "").strip()
    d = explicit or ROOT
    if os.path.exists(os.path.join(d, "site.json")):
        if d != ROOT:
            return d, "the deployment's own site.json at " + d
        return d, "this checkout's own site.json"
    if not os.path.exists(os.path.join(ROOT, "site.example.json")):
        return None, "neither site.json nor site.example.json here, so there is no identity to measure"
    return scratch_site(), ("the shipped example, copied to a scratch site — this checkout is the engine, "
                            "not a deployment")


CHILD = r'''
import importlib.util, json, os, sys
spec = importlib.util.spec_from_file_location("pt", os.path.abspath(%r))
m = importlib.util.module_from_spec(spec); sys.modules["pt"] = m; spec.loader.exec_module(m)
out = {"ua": m._fetch_user_agent(), "slug": m.load_site().get("slug"),
       "field": m.load_site().get("fetch_user_agent", "")}
if %r:
    try:
        m.fetch_rss(%r, "identity probe", 3)
    except Exception as e:
        out["fetchError"] = type(e).__name__ + ": " + str(e)[:80]
    if os.path.exists(os.environ.get("UA_SEEN_FILE", "")):
        out["serverSaw"] = json.load(open(os.environ["UA_SEEN_FILE"], encoding="utf-8"))["ua"]
with open(os.environ["PT_ID_OUT"], "w", encoding="utf-8") as fh:
    json.dump(out, fh, ensure_ascii=False)
'''


def ask_pipeline(site, want_url=None, extra_env=None):
    """Run the pipeline against one site.json and read what it says about itself — from a file."""
    out_path = ANSWER + (".wire" if want_url else "")
    for p in (out_path,):
        if os.path.exists(p):
            os.remove(p)
    code = CHILD % (os.path.join(ROOT, "ai-analyze-prod.py"), want_url or "", want_url or "")
    env = dict(os.environ, PT_SITE_DIR=site, PT_DOTENV="off", PT_ID_OUT=out_path)
    if extra_env:
        env.update(extra_env)
    p = subprocess.run([sys.executable, "-X", "utf8", "-c", code], cwd=ROOT, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=240, env=env)
    try:
        got = json.load(io.open(out_path, encoding="utf-8"))
    except (OSError, ValueError):
        return None, p
    return got, p


def main():
    src = io.open(os.path.join(ROOT, "ai-analyze-prod.py"), encoding="utf-8", newline="").read()

    # Comments may name the old value — that is how a reader learns what changed and why. What must not
    # survive is a string the code could put on the wire.
    code_only = NL.join(l for l in src.split(NL) if not l.lstrip().startswith("#"))
    leftovers = [n for n in ("PeaceMeter", "PeacePaths", "peace-paths")
                 if re.search(r"['\"][^'\"]*" + n + r"[^'\"]*['\"]", code_only)]
    ok("the engine's code holds no site name and no ancestor product in a string that could reach the wire",
       not leftovers, ", ".join(leftovers) if leftovers
       else "the identity is built from site.json; the old name survives only in the comment that explains it")

    sd, whence = site_dir()
    print(f"  [read] identity measured against: {whence}")
    if not sd:
        skip("the identity a feed sees names this site", whence)
        return finish()

    got, proc = ask_pipeline(sd)
    ok("the pipeline can compute an identity for this site", got is not None,
       "the child wrote no answer; rc=%s stderr=%r" % (proc.returncode, (proc.stderr or "")[-300:])
       if got is None else "")
    if not got:
        return finish()
    ua = got.get("ua", "")
    ok("the user-agent a feed is given names this site, not the engine's history",
       bool(got.get("slug")) and got["slug"] in ua, ua)
    ok("and it names the engine version that is asking, so a publisher can look up what a bug report means",
       bool(re.search(r"\d+\.\d+", ua)), ua)

    # a site that wants to identify itself differently can, whole — measured on a copy of the site config,
    # never on the deployment's own file
    tmp = os.path.join(tempfile.gettempdir(), "pt-identity-override-%d" % os.getpid())
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    for f in os.listdir(sd):
        if f.endswith(".json"):
            try:
                io.open(os.path.join(tmp, f), "w", encoding="utf-8").write(
                    io.open(os.path.join(sd, f), encoding="utf-8", newline="").read())
            except OSError:
                pass
    sp = os.path.join(tmp, "site.json")
    cfg = json.load(io.open(sp, encoding="utf-8"))
    over = "ProbeBot/9.9 (mailto:ops@example.org)"
    cfg["fetch_user_agent"] = over
    io.open(sp, "w", encoding="utf-8").write(json.dumps(cfg, ensure_ascii=False))
    got2, _ = ask_pipeline(tmp)
    ok("site.json -> fetch_user_agent replaces the whole string, for a site that names a contact of its own",
       got2 is not None and got2.get("ua") == over, (got2 or {}).get("ua", "no answer"))

    cfg["fetch_user_agent"] = ""
    cfg["base_url"] = ""
    io.open(sp, "w", encoding="utf-8").write(json.dumps(cfg, ensure_ascii=False))
    got3, _ = ask_pipeline(tmp)
    ok("a site with no base_url yet is still introduced by name, not by a placeholder",
       got3 is not None and bool(got3.get("slug")) and got3["slug"] in got3.get("ua", ""),
       (got3 or {}).get("ua", "no answer"))

    # the string that reaches the wire: a local server records the header, and the pipeline's own fetch_rss
    # is the thing that asks. This measures the request, not a helper's return value.
    try:
        from http.server import BaseHTTPRequestHandler, HTTPServer
    except ImportError:
        skip("and the request the pipeline sends carries that identity", "no http.server in this interpreter")
    else:
        seen_file = os.path.join(tmp, "seen.json")
        feed = (b'<?xml version="1.0"?><rss version="2.0"><channel><title>p</title>'
                b'<item><title>one</title><link>http://127.0.0.1/a1</link>'
                b'<pubDate>Mon, 01 Jan 2024 00:00:00 +0000</pubDate></item>'
                b'</channel></rss>')

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                io.open(seen_file, "w", encoding="utf-8").write(
                    json.dumps({"ua": self.headers.get("User-Agent", "")}))
                self.send_response(200)
                self.send_header("Content-Type", "application/rss+xml")
                self.end_headers()
                self.wfile.write(feed)

            def log_message(self, *a):
                pass

        srv = HTTPServer(("127.0.0.1", 0), H)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        got4, proc4 = ask_pipeline(sd, want_url="http://127.0.0.1:%d/feed.xml" % port,
                                   extra_env={"UA_SEEN_FILE": seen_file})
        srv.shutdown()
        saw = (got4 or {}).get("serverSaw")
        ok("and the request the pipeline actually sends carries that identity — measured on a socket, "
           "not asserted",
           bool(saw) and saw == (got4 or {}).get("ua"),
           (got4 or {}).get("fetchError") or (saw or "the fetch never reached the server: "
                                              + (proc4.stderr or "")[-160:]))

    for d in (sd, tmp):
        if os.path.basename(d).startswith("pt-identity"):
            shutil.rmtree(d, ignore_errors=True)
    return finish()


if __name__ == "__main__":
    sys.exit(main())
