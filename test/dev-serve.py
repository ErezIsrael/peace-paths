#!/usr/bin/env python3
"""
Peace Paths — Test Environment Server
======================================
Serves the tracked frontend (`app/`) on :8766 against the pipeline's `app/data.json`, so what
you see locally is byte-for-byte what GitHub deploys. It used to serve a private copy under
`test/app/`, which drifted until a verification run proved nothing about what was deployed.
Override the frontend with PP_SERVE_DIR, or the payload with PP_DATA_FILE, to point at fixtures.
Set PP_SERVED_FROM=snapshot to exercise the frontend's "last good publish" rescue banner.
The deployment's AI server is config, not code: set PT_AI_SERVER=user@host (in the environment or
in the project .env) and the panel's server controls work; leave it unset and they say so.
"""

import datetime
import http.server
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

# Fix Windows console encoding
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        import io
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

# A preview server that buffers its own banner is a preview that looks dead to whoever started it: the
# prints sit in the buffer until the process exits, and for a server that is never. Four probes on this
# machine were misread that way — the log looked empty, so a working server was assumed broken.
try:
    sys.stdout.reconfigure(line_buffering=True)
except AttributeError:
    pass

# The port comes from whoever starts this server, not from this file: `pt serve --port N` sets
# PT_PORT (and, for one release, the older PP_PORT), and `--port N` works when it is started by
# hand. Before this every invocation bound 8766 whatever it was asked for, so a second site's
# preview either failed to start or quietly served the wrong site.
PORT = int(os.environ.get("PT_PORT") or os.environ.get("PP_PORT") or 8766)
if "--port" in sys.argv:
    try:
        PORT = int(sys.argv[sys.argv.index("--port") + 1])
    except (IndexError, ValueError):
        raise SystemExit("--port wants a number")
if "-h" in sys.argv or "--help" in sys.argv:
    print(__doc__)
    raise SystemExit(0)
PROJECT_ROOT = Path(__file__).parent.parent
DATA_SOURCE = Path(os.environ.get("PP_DATA_FILE") or (PROJECT_ROOT / "app" / "data.json"))


SERVE_DIR = Path(os.environ.get("PP_SERVE_DIR") or (PROJECT_ROOT / "app"))

def _function_routes():
    """The routes this tree hands to Pages Functions, read from its own _routes.json.

    The preview server emulates only the two it can do without a runtime — /data.json and
    /health.json, both of which are just files on disk. Everything else in that list is a Function,
    and the honest answer for it is "a Function answers this in production, and here is how to render
    it locally" — not an empty 200, and not a 404 that hides a route the site really has.
    """
    for cand in (SERVE_DIR / "_routes.json", PROJECT_ROOT / "app" / "_routes.json"):
        try:
            spec = json.loads(cand.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        return [r for r in spec.get("include", []) if isinstance(r, str)]
    return []


def _function_route(path):
    """(route, which file answers it in production) when this path belongs to a Function."""
    for route in FUNCTION_ROUTES:
        # /data.json and /health.json are emulated below, straight from files on disk.
        if route in ("/data.json", "/health.json"):
            continue
        if route.endswith("/*"):
            head = route[:-1]                                   # "/s/*" -> "/s/"
            if path == route[:-2] or path.startswith(head):
                return route, "functions/" + head[1:] + "[id].js"
        elif path == route:
            return route, "functions" + route + ".js"
    return None


# Read after SERVE_DIR: the route list comes from the tree that is actually being served.
FUNCTION_ROUTES = _function_routes()
CATEGORIES_FILE = PROJECT_ROOT / "categories.json"
PROMPTS_FILE = PROJECT_ROOT / "prompts.json"
TAXONOMY_FILE = PROJECT_ROOT / "taxonomy.json"

# ── Data sync ──────────────────────────────────────────
# The test env reads app/data.json directly (no copy needed).
# The frontend fetches /data.json which the server proxies.

_cached_data = None
SCRIPT = PROJECT_ROOT / "ai-analyze-prod.py"  # Root pipeline

# ── AI server (remote production updates) ─────────────
# Where this deployment runs the pipeline. It used to be a literal address here, which put one
# operator's network into a public repository and left a clone pointed at a machine that does not
# exist. The value comes from the environment, or from the project's own .env.
def _read_dotenv():
    env = PROJECT_ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_read_dotenv()
AI_SERVER = os.environ.get("PT_AI_SERVER") or ""


def _ssh(command, timeout=30):
    """Run a shell command on the AI server over SSH. Returns (rc, combined_output)."""
    if not AI_SERVER:
        return 1, ("no AI server configured — set PT_AI_SERVER=user@host in the environment or in "
                   ".env; the panel's run/log controls need it")
    cmd = ["ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", AI_SERVER, command]
    try:
        p = subprocess.run(
            cmd, capture_output=True, timeout=timeout,
            encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 1, f"SSH timed out after {timeout}s (is {AI_SERVER} reachable?)"
    except Exception as e:
        return 1, str(e)
analysis_status = {
    "running": False, "pid": None, "started": None, "log": "", "proc": None,
    "stages": {
        "fetch": {"label": "Fetching RSS", "icon": "📡", "done": False, "count": 0, "detail": ""},
        "classify": {"label": "Classifying", "icon": "🧠", "done": False, "count": 0, "detail": ""},
        "cluster": {"label": "Clustering", "icon": "🔗", "done": False, "count": 0, "detail": ""},
        "phase": {"label": "Determining Phases", "icon": "🗺️", "done": False, "count": 0, "detail": ""},
        "narrative": {"label": "Generating Narratives", "icon": "📝", "done": False, "count": 0, "detail": ""},
        "shift": {"label": "Detecting Shifts", "icon": "🔍", "done": False, "count": 0, "detail": ""},
        "translate": {"label": "Translating", "icon": "🌐", "done": False, "count": 0, "detail": ""},
        "output": {"label": "Writing Output", "icon": "💾", "done": False, "count": 0, "detail": ""},
    },
    "current_stage": None,
    "pct": 0,
}

def _parse_log_line(text, stages, status):
    """Parse a log line and update stage tracking."""
    import re
    # RSS fetch: "→ 295 articles fetched"
    m = re.search(r'→\s*(\d+)\s+articles?\s+fetched', text)
    if m:
        stages["fetch"]["done"] = True
        stages["fetch"]["count"] = int(m.group(1))
        stages["fetch"]["detail"] = f'{int(m.group(1))} articles'
        status["current_stage"] = "fetch"
        status["pct"] = 5
        return
    # Classification progress: "[100/184 (54%)] 150 relevant, 34 dropped"
    m = re.search(r'\[(\d+)/(\d+)\s+\((\d+)%\)\]', text)
    if m:
        stages["classify"]["count"] = int(m.group(1))
        stages["classify"]["detail"] = f'{m.group(1)}/{m.group(2)} ({m.group(3)}%)'
        status["current_stage"] = "classify"
        status["pct"] = 10 + int(m.group(3))
        return
    # Classification total: "Total: 211 relevant"
    m = re.search(r'Total:\s*(\d+)\s+relevant', text)
    if m:
        stages["classify"]["done"] = True
        stages["classify"]["count"] = int(m.group(1))
        stages["classify"]["detail"] = f'{int(m.group(1))} relevant'
        status["pct"] = 40
        return
    # Clustering: "→ 128 clusters from 184 articles"
    m = re.search(r'→\s*(\d+)\s+clusters?\s+from\s+(\d+)', text)
    if m:
        stages["cluster"]["done"] = True
        stages["cluster"]["count"] = int(m.group(1))
        stages["cluster"]["detail"] = f'{int(m.group(1))} clusters from {m.group(2)} articles'
        status["current_stage"] = "cluster"
        status["pct"] = 50
        return
    # Phase: "✓ Phases for 6 solutions"
    m = re.search(r'✓\s+Phases\s+for\s+(\d+)', text)
    if m:
        stages["phase"]["done"] = True
        stages["phase"]["count"] = int(m.group(1))
        stages["phase"]["detail"] = f'{int(m.group(1))} solutions'
        status["current_stage"] = "phase"
        status["pct"] = 60
        return
    # Narrative: "✓ {name}: narrative generated" or "Generating narratives for 6 solutions"
    if "Generating narratives for" in text:
        m = re.search(r'for\s+(\d+)', text)
        if m:
            stages["narrative"]["count"] = int(m.group(1))
            status["current_stage"] = "narrative"
            status["pct"] = 65
    if ": narrative generated" in text or ": fallback narrative" in text:
        stages["narrative"]["done"] = True
        status["pct"] = 75
        return
    # Shift: "✓ 3 shifts detected"
    m = re.search(r'✓\s+(\d+)\s+shifts?\s+detected', text)
    if m:
        stages["shift"]["done"] = True
        stages["shift"]["count"] = int(m.group(1))
        stages["shift"]["detail"] = f'{int(m.group(1))} shifts'
        status["current_stage"] = "shift"
        status["pct"] = 80
        return
    # Translate: "🌐 Translating 42 unique texts"
    m = re.search(r'Translating\s+(\d+)\s+unique', text)
    if m:
        stages["translate"]["done"] = True
        stages["translate"]["count"] = int(m.group(1))
        stages["translate"]["detail"] = f'{int(m.group(1))} texts'
        status["current_stage"] = "translate"
        status["pct"] = 88
        return
    # Output: "Written to" or "Done in"
    if "Written to" in text or "Done in" in text:
        stages["output"]["done"] = True
        status["current_stage"] = "output"
        status["pct"] = 95
        return


def run_analysis(mode="--fast"):
    """Run ai-analyze-prod.py in the background."""
    global analysis_status, _cached_data
    env = os.environ.copy()
    env.setdefault("LLAMA_CPP_URL", os.environ.get("LLAMA_CPP_URL", "http://localhost:8080"))
    env["PYTHONIOENCODING"] = "utf-8"
    cmd = [sys.executable, str(SCRIPT), mode, "--skip-upload"]
    log_lines = []
    try:
        print(f"\n  [Analysis] Starting: {' '.join(cmd)}")
        proc = subprocess.Popen(
            cmd, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        analysis_status["running"] = True
        analysis_status["pid"] = proc.pid
        analysis_status["started"] = str(datetime.datetime.now())
        analysis_status["log"] = ""
        analysis_status["proc"] = proc
        analysis_status["stages"] = {
            "fetch": {"label": "Fetching RSS", "icon": "📡", "done": False, "count": 0, "detail": ""},
            "classify": {"label": "Classifying", "icon": "🧠", "done": False, "count": 0, "detail": ""},
            "cluster": {"label": "Clustering", "icon": "🔗", "done": False, "count": 0, "detail": ""},
            "phase": {"label": "Determining Phases", "icon": "🗺️", "done": False, "count": 0, "detail": ""},
            "narrative": {"label": "Generating Narratives", "icon": "📝", "done": False, "count": 0, "detail": ""},
            "shift": {"label": "Detecting Shifts", "icon": "🔍", "done": False, "count": 0, "detail": ""},
            "translate": {"label": "Translating", "icon": "🌐", "done": False, "count": 0, "detail": ""},
            "output": {"label": "Writing Output", "icon": "💾", "done": False, "count": 0, "detail": ""},
        }
        analysis_status["current_stage"] = None
        analysis_status["pct"] = 0
        TIMEOUT = 30 * 60
        deadline = time.time() + TIMEOUT
        buf = b""
        while True:
            if time.time() > deadline:
                print(f"\n  [Analysis] TIMEOUT after {TIMEOUT}s, killing PID {proc.pid}")
                proc.kill()
                break
            ch = proc.stdout.read(1)
            if not ch:
                break
            buf += ch
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                text = line.decode("utf-8", errors="replace").rstrip()
                if text:
                    log_lines.append(text)
                    print(f"  [Analysis] {text}")
                    analysis_status["log"] = "\n".join(log_lines)
                    _parse_log_line(text, analysis_status["stages"], analysis_status)
        proc.stdout.close()
        proc.wait()
        analysis_status["running"] = False
        analysis_status["log"] = "\n".join(log_lines)
        analysis_status["pct"] = 100
        print(f"\n  [Analysis] Done (exit code {proc.returncode})")
        # Invalidate data cache so fresh data is loaded
        _cached_data = None
    except Exception as e:
        analysis_status["running"] = False
        analysis_status["log"] = "\n".join(log_lines) + f"\nError: {e}"
        _cached_data = None

def load_data():
    """Load data from app/data.json (cached)."""
    global _cached_data
    if _cached_data is not None:
        return _cached_data
    try:
        with open(DATA_SOURCE, "r", encoding="utf-8") as f:
            _cached_data = json.load(f)
        print(f"  [test] Loaded data.json ({len(json.dumps(_cached_data))} bytes)")
        return _cached_data
    except FileNotFoundError:
        print(f"  [test] WARNING: {DATA_SOURCE} not found")
        return None
    except json.JSONDecodeError as e:
        print(f"  [test] WARNING: Invalid JSON in data.json: {e}")
        return None

# ── HTTP Handler ───────────────────────────────────────
# What every response from this server says about itself: which tree it serves, and which process is
# answering. A probe that cannot tell which server replied is a probe that can be satisfied by a stale
# one, and on this machine that has already happened.
PREVIEW_ID = ""


class TestHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, directory=None, **kwargs):
        super().__init__(*args, directory=str(SERVE_DIR), **kwargs)

    def _json_response(self, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_response(self, code, message=None):
        super().send_response(code, message)
        if PREVIEW_ID:
            self.send_header("X-Papertrail-Preview", PREVIEW_ID)

    def do_GET(self):
        if self.path.split("?")[0] == "/__preview_claim__":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        # Proxy /data.json → serve raw file (fast, no JSON parse/dump)
        if self.path == "/data.json":
            if DATA_SOURCE.exists():
                raw = DATA_SOURCE.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-cache")
                # functions/data.json.js answers kv | snapshot. Run the test server with
                # PP_SERVED_FROM=snapshot to exercise the frontend's rescue path.
                self.send_header("X-Peace-Paths-Data", os.environ.get("PP_SERVED_FROM", "kv"))
                self.end_headers()
                self.wfile.write(raw)
            else:
                self.send_response(404)
                self.end_headers()
            return

        # /health.json mirrors functions/health.json.js: the pipeline's run report if one
        # was published (test/app/health.json), otherwise 404 — the UI must treat a
        # missing report as "no evidence", not as good news.
        if self.path == "/health.json":
            # The pipeline writes the run report beside the payload and `pt serve` names that file.
            # Reading it here is what lets a site that has never been published show what its first run
            # did — including whether it published at all. SERVE_DIR/health.json stays as the fallback
            # for anyone serving a tree by hand.
            from_env = os.environ.get("PT_HEALTH_FILE") or os.environ.get("PP_HEALTH_FILE") or ""
            health_file = Path(from_env) if from_env else (SERVE_DIR / "health.json")
            if health_file.exists():
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(health_file.read_bytes())
            else:
                self.send_response(404)
                self.end_headers()
            return

        # Proxy /translations.json
        if self.path == "/translations.json":
            trans_file = SERVE_DIR / "translations.json"
            if trans_file.exists():
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(trans_file.read_bytes())
            else:
                self.send_response(404)
                self.end_headers()
            return

        # Admin API endpoints
        if self.path == "/api/admin/data":
            data = load_data()
            self._json_response(data if data else {"error": "data.json not found"})
            return
        if self.path == "/api/admin/categories":
            if CATEGORIES_FILE.exists():
                cats = json.loads(CATEGORIES_FILE.read_text(encoding="utf-8"))
                self._json_response(cats)
            else:
                self._json_response([])
            return
        if self.path == "/api/admin/prompts":
            if PROMPTS_FILE.exists():
                self._json_response(json.loads(PROMPTS_FILE.read_text(encoding="utf-8")))
            else:
                self._json_response({})
            return
        if self.path == "/api/admin/taxonomy":
            if TAXONOMY_FILE.exists():
                tax = json.loads(TAXONOMY_FILE.read_text(encoding="utf-8"))
                self._json_response(tax.get("categories", tax) if isinstance(tax, dict) else tax)
            else:
                self._json_response([])
            return
        if self.path == "/api/admin/ai-health":
            self._json_response({"status": "healthy", "totalClassified": 0, "refusals": 0,
                "refusalRate": 0, "lastRun": int(time.time() * 1000)})
            return
        if self.path == "/api/admin/auto-update":
            self._json_response({"enabled": False, "deploy": False,
                "fast": {"enabled": False, "interval": 3600, "last_run": None, "next_run": None,
                         "last_run_str": "\u2014", "next_run_str": "\u2014"},
                "daily": {"enabled": False, "interval": 86400, "last_run": None, "next_run": None,
                          "last_run_str": "\u2014", "next_run_str": "\u2014"}})
            return

        # ── AI server endpoints (proxy to the deployment's AI server over SSH) ──
        if self.path == "/api/server/status":
            cmd = (
                "systemctl --user list-timers --all | grep peace-paths || true; "
                "echo '---'; "
                "systemctl --user is-active peace-paths-fast.service peace-paths-daily.service 2>/dev/null; "
                "echo '---'; "
                "python3 ~/peace-paths/ai-analyze-prod.py --status"
            )
            rc, out = _ssh(cmd, timeout=25)
            self._json_response({"ok": rc == 0, "output": out})
            return

        if self.path.startswith("/api/server/log"):
            qs = self.path.split('?')[1] if '?' in self.path else ''
            params = dict(p.split('=', 1) for p in qs.split('&') if '=' in p)
            mode = params.get("mode", "fast")
            if mode not in ("fast", "daily"):
                self._json_response({"error": "mode must be 'fast' or 'daily'"})
                return
            svc = f"peace-paths-{mode}.service"
            if "since" in params:
                try:
                    since = int(params["since"])
                except ValueError:
                    self._json_response({"error": "bad since"})
                    return
                cmd = (f"journalctl --user -u {svc} --since @{since} "
                       "--no-pager --output=short-iso -n 400")
            else:
                lines = min(int(params.get("lines", 200)), 500)
                cmd = (f"journalctl --user -u {svc} --no-pager "
                       f"--output=short-iso -n {lines}")
            rc, out = _ssh(cmd, timeout=25)
            if rc == 0 and out.strip() == "-- No entries --":
                out = ""
            self._json_response({"ok": rc == 0, "lines": out.splitlines() if rc == 0 else [out]})
            return

        # Analysis status
        if self.path == "/api/analysis/status":
            status = {k: v for k, v in analysis_status.items() if k != "proc"}
            self._json_response(status)
            return

        # Analysis run — also handle GET (admin panel uses fetch without method)
        if self.path.startswith("/api/analysis/run"):
            qs = self.path.split('?')[1] if '?' in self.path else ''
            params = dict(p.split('=') for p in qs.split('&') if '=' in p)
            mode = params.get("mode", "--fast")
            if analysis_status["running"]:
                proc = analysis_status.get("proc")
                if proc and proc.poll() is not None:
                    analysis_status["running"] = False
                if analysis_status["running"]:
                    self._json_response({"error": "analysis already running"})
                    return
                t = threading.Thread(target=run_analysis, args=(mode,), daemon=True)
                t.start()
                self._json_response({"message": f"analysis started (mode={mode})"})
            else:
                t = threading.Thread(target=run_analysis, args=(mode,), daemon=True)
                t.start()
                self._json_response({"message": f"analysis started (mode={mode})"})
            return

        # Analysis cancel
        if self.path == "/api/analysis/cancel":
            proc = analysis_status.get("proc")
            if proc and proc.poll() is None:
                proc.kill()
            analysis_status["running"] = False
            self._json_response({"message": "analysis cancelled"})
            return

        # favicon.ico — suppress browser request
        if self.path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return

        # Admin panel
        if self.path.startswith("/admin"):
            admin_file = PROJECT_ROOT / "admin" / "index.html"
            if admin_file.exists():
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(admin_file.read_bytes())
            else:
                self.send_response(404)
                self.end_headers()
            return

        # Default: serve from the tree (no cache).
        #
        # The status line is written only once the answer is known. It used to be written before the
        # file was looked for, so the 404 the fallback tried to send arrived after a committed 200, and
        # every missing path answered `200 OK` with an empty body.
        raw_path = self.path.split("?")[0].lstrip("/")     # ?lang= and ?cb= are not part of a filename
        if not raw_path:
            raw_path = "index.html"
        claimed = _function_route("/" + raw_path)
        if claimed:
            route, fnfile = claimed
            body = (f"{route} is answered by a Pages Function in production ({fnfile});\n"
                    f"this preview server runs no Functions.\n"
                    f"render it locally with:  node tools/render-pages.mjs\n").encode("utf-8")
            self.send_response(501)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        path = raw_path
        filepath = os.path.join(SERVE_DIR, path)
        if os.path.isfile(filepath):
            self.send_response(200)
            mime = {
                ".html": "text/html", ".js": "application/javascript",
                ".css": "text/css", ".json": "application/json",
                ".png": "image/png", ".jpg": "image/jpeg",
                ".svg": "image/svg+xml", ".woff2": "font/woff2",
            }.get(os.path.splitext(filepath)[1], "text/plain")
            self.send_header("Content-Type", f"{mime}; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.end_headers()
            with open(filepath, "rb") as f:
                self.wfile.write(f.read())
        else:
            # A real 404, with a line saying which tree was searched: a bare 404 page from
            # SimpleHTTPRequestHandler would at least be honest about the status.
            body = f"nothing at /{raw_path} in {SERVE_DIR}\n".encode("utf-8")
            self.send_response(404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def do_POST(self):
        content_length = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(content_length) if content_length > 0 else b'{}'
        data = json.loads(body.decode('utf-8'))

        if self.path == "/api/admin/narrative":
            sol_id = data.get("solutionId", "")
            field = data.get("field", "")
            value = data.get("value")
            try:
                if not DATA_SOURCE.exists():
                    self._json_response({"error": "data.json not found"})
                    return
                data_json = json.loads(DATA_SOURCE.read_text(encoding="utf-8"))
                sol = next((s for s in data_json.get("solutions", []) if s["id"] == sol_id), None)
                if not sol:
                    self._json_response({"error": f"Solution '{sol_id}' not found"})
                    return
                if "narrative" not in sol:
                    sol["narrative"] = {}
                sol["narrative"][field] = value
                DATA_SOURCE.write_text(json.dumps(data_json, indent=2, ensure_ascii=False), encoding="utf-8")
                self._json_response({"ok": True})
            except Exception as e:
                self._json_response({"error": str(e)})
            return
        if self.path == "/api/admin/narratives-save":
            try:
                if not DATA_SOURCE.exists():
                    self._json_response({"error": "data.json not found"})
                    return
                data_json = json.loads(DATA_SOURCE.read_text(encoding="utf-8"))
                incoming = {s["id"]: s.get("narrative") for s in data.get("solutions", []) if s.get("narrative")}
                for sol in data_json.get("solutions", []):
                    if sol["id"] in incoming and incoming[sol["id"]]:
                        sol["narrative"] = incoming[sol["id"]]
                DATA_SOURCE.write_text(json.dumps(data_json, indent=2, ensure_ascii=False), encoding="utf-8")
                self._json_response({"ok": True, "saved": len(incoming)})
            except Exception as e:
                self._json_response({"error": str(e)})
            return
        if self.path == "/api/admin/categories":
            action = data.get("action", "")
            if action == "add":
                try:
                    cats = json.loads(CATEGORIES_FILE.read_text(encoding="utf-8")) if CATEGORIES_FILE.exists() else []
                    cats.append({"id": data.get("id", ""), "name": data.get("name", ""), "phases": data.get("phases", []), "core": data.get("core", True)})
                    CATEGORIES_FILE.write_text(json.dumps(cats, indent=2, ensure_ascii=False), encoding="utf-8")
                    self._json_response({"ok": True})
                except Exception as e:
                    self._json_response({"error": str(e)})
            elif action == "update":
                try:
                    cats = json.loads(CATEGORIES_FILE.read_text(encoding="utf-8"))
                    for cat in cats:
                        if cat["id"] == data.get("id"):
                            for k in ("name", "phases", "core"):
                                if k in data:
                                    cat[k] = data[k]
                            break
                    CATEGORIES_FILE.write_text(json.dumps(cats, indent=2, ensure_ascii=False), encoding="utf-8")
                    self._json_response({"ok": True})
                except Exception as e:
                    self._json_response({"error": str(e)})
            elif action == "delete":
                try:
                    cats = json.loads(CATEGORIES_FILE.read_text(encoding="utf-8"))
                    cats = [c for c in cats if c["id"] != data.get("id")]
                    CATEGORIES_FILE.write_text(json.dumps(cats, indent=2, ensure_ascii=False), encoding="utf-8")
                    self._json_response({"ok": True})
                except Exception as e:
                    self._json_response({"error": str(e)})
            return
        if self.path == "/api/admin/prompts":
            try:
                key = data.get("key", "")
                value = data.get("value")
                prompts = json.loads(PROMPTS_FILE.read_text(encoding="utf-8")) if PROMPTS_FILE.exists() else {}
                if key and value is not None:
                    prompts[key] = value
                PROMPTS_FILE.write_text(json.dumps(prompts, indent=2, ensure_ascii=False), encoding="utf-8")
                self._json_response({"ok": True})
            except Exception as e:
                self._json_response({"error": str(e)})
            return
        if self.path == "/api/admin/auto-update":
            self._json_response({"ok": True, "message": "Auto-update not available in test environment"})
            return

        if self.path in ("/api/server/run", "/api/server/stop"):
            mode = data.get("mode", "fast")
            if mode not in ("fast", "daily"):
                self._json_response({"error": "mode must be 'fast' or 'daily'"})
                return
            svc = f"peace-paths-{mode}.service"
            if self.path == "/api/server/run":
                # Unit is Type=oneshot — plain `start` blocks until the job
                # finishes (up to 30 min). Detach it and report state instead.
                rc, out = _ssh(
                    f"systemctl --user start {svc} >/dev/null 2>&1 & sleep 2; "
                    f"systemctl --user is-active {svc}", timeout=30)
                state = out.strip().splitlines()[-1] if out.strip() else "unknown"
                if state in ("active", "activating"):
                    self._json_response({"ok": True, "state": state,
                                         "message": f"{svc} started on AI server (state: {state})"})
                else:
                    self._json_response({"ok": False, "state": state,
                                         "error": f"{svc} not running after start (state: {state})"})
            else:
                rc, out = _ssh(f"systemctl --user stop {svc}", timeout=25)
                if rc == 0:
                    self._json_response({"ok": True, "message": f"{svc} stopped on AI server"})
                else:
                    self._json_response({"ok": False, "error": out.strip() or f"ssh exit {rc}"})
            return
        if self.path == "/api/admin/deploy":
            self._json_response({"ok": False, "error": "Deploy not available in test environment"})
            return

        self.send_error(404, "Not found")

    def log_message(self, format, *args):
        print(f"  [test] {self.address_string()} - {format % args}")

# ── Auto-reload data check ─────────────────────────────
def data_watch():
    """Periodically check if data.json changed, print notification."""
    last_hash = None
    while True:
        time.sleep(10)
        try:
            data = load_data()
            if data:
                h = hash(json.dumps(data, sort_keys=True))
                if h != last_hash:
                    print(f"  [test] data.json updated ({time.strftime('%H:%M:%S')})")
                    last_hash = h
        except Exception:
            pass

# ── Main ───────────────────────────────────────────────
def _claims_this_port(port, token):
    """Ask the port who is answering, and require the answer to be this process. Binding is not proof:
    on Windows a second socket can bind a port another process is listening on."""
    import urllib.error
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/__preview_claim__", timeout=4) as r:
            return r.headers.get("X-Papertrail-Preview", "") == token
    except Exception:
        return False


class PreviewServer(http.server.ThreadingHTTPServer):
    # The default (True) lets this bind a port another process is already listening on, on win32.
    allow_reuse_address = False


if __name__ == "__main__":
    PREVIEW_ID = f"{os.path.abspath(SERVE_DIR)}#{os.getpid()}"
    print(f"\n  local preview on http://localhost:{PORT}")
    print(f"  Data source: {DATA_SOURCE}")
    print(f"  Frontend: {SERVE_DIR}")
    print(f"  Press Ctrl+C to stop\n")

    # Start data watcher
    threading.Thread(target=data_watch, daemon=True).start()

    try:
        server = PreviewServer(("localhost", PORT), TestHandler)
    except OSError as exc:
        sys.exit(f"\u274c port {PORT} is already held by another process ({exc}). This preview would have "
                 f"served {SERVE_DIR}, but a request to that port is answered by whoever holds it. "
                 "Choose another port with --port, or stop the process that is listening.")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    if not _claims_this_port(PORT, PREVIEW_ID):
        server.shutdown()
        server.server_close()
        sys.exit(f"\u274c something else answers on port {PORT} even though this process bound it. The "
                 f"preview of {SERVE_DIR} did not start; that port belongs to another process. Choose "
                 "another port with --port.")
    print(f"  \u2713 this process owns port {PORT}; every response names the tree it serves "
          f"({os.path.basename(os.path.abspath(SERVE_DIR))})")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        print("\n  [test] Stopping...")
        server.shutdown()
        server.server_close()
