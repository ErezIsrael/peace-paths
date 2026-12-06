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
import re
import shutil
import subprocess
import sys
import tempfile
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


# ── Settings: the engine reads site.json, so the engine answers questions about it ──────
#
# A settings page that keeps its own list of fields and ranges is a second implementation of the
# reading, and it drifts the way the admin panel's "Auto-Update" tab drifted: it displayed intervals
# and a deploy toggle for a schedule that lived in systemd unit files on another machine, and the
# endpoint behind it answered with a hardcoded "everything is off". Every value on the new page comes
# from the engine's own `--settings` report, so a knob the engine refuses is reported with the
# engine's own sentence about why.
PIPELINE = PROJECT_ROOT / "ai-analyze-prod.py"


def _settings_report(site_dir=None, dotenv=True):
    """Ask the pipeline, in a process of its own, what it makes of a site's settings."""
    tmp = tempfile.mkdtemp(prefix="pt-settings-")
    out = os.path.join(tmp, "report.json")
    env = dict(os.environ)
    if site_dir:
        env["PT_SITE_DIR"] = site_dir
    if not dotenv:
        env["PT_DOTENV"] = "off"
    try:
        p = subprocess.run([sys.executable, str(PIPELINE), "--settings", "--settings-out", out],
                           capture_output=True, timeout=120, encoding="utf-8", errors="replace",
                           env=env)
        if not os.path.exists(out):
            return {"error": "the pipeline wrote no settings report",
                    "stdout": (p.stdout or "")[-2000:], "stderr": (p.stderr or "")[-2000:]}
        rep = json.loads(Path(out).read_text(encoding="utf-8"))
        rep["run"] = {"rc": p.returncode, "stdout": (p.stdout or "")[-2000:],
                      "stderr": (p.stderr or "")[-2000:]}
        return rep
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        return {"error": str(e)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _validate_proposal(site_obj):
    """What the engine would say about a proposed site.json, without writing it anywhere.

    The proposal goes into a throwaway site directory (PT_SITE_DIR) and the engine reads it there. The
    answer to "is this valid?" is therefore the same sentence the next run would print, not a mirror of
    the reading rules here.
    """
    tmp = tempfile.mkdtemp(prefix="pt-proposal-")
    try:
        Path(tmp, "site.json").write_text(json.dumps(site_obj, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
        rep = _settings_report(site_dir=tmp, dotenv=False)
        if "error" in rep:
            return rep
        bad = [v for v in rep.get("verdicts", []) if "\u26a0" in v]
        return {"ok": not bad and not rep.get("problem"),
                "verdicts": rep.get("verdicts", []),
                "problem": rep.get("problem") or "",
                "unknownKeys": rep.get("unknownKeys", []),
                "fields": rep.get("fields", {}),
                "effective": {k["name"]: k["current"] for k in rep.get("tunables", [])}}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── The update schedule, which lives on the machine that runs the updates ──────────────
UPDATE_UNITS = ("fast", "daily")


def _unit_paths(mode):
    """The unit files on the update server, derived from nothing but the site's own service names."""
    home = "~/.config/systemd/user"
    return (f"{home}/peace-paths-{mode}.timer", f"{home}/peace-paths-{mode}.service")


def _unit_value(text, key):
    """Every value of one key in a systemd unit, in order. A key may repeat (OnCalendar does)."""
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if line.lower().startswith(key.lower() + "="):
            out.append(line.split("=", 1)[1].strip())
    return out


def _show_values(text):
    """`systemctl show -p A -p B` output as {unit: {key: value}}.

    The properties do not come back in the order they were asked for \u2014 measured on the deployment's
    server, `Id=` arrives last in its block \u2014 so the unit is named from the whole block and blocks are
    split on the blank line systemd puts between them. A parser that assumed `Id=` came first reported
    every timer as having no next elapse, and read one timer's next run as another timer's.
    """
    blocks = {}
    for chunk in (text or "").split("\n\n"):
        pairs = {}
        for line in chunk.splitlines():
            if "=" in line:
                key, val = line.split("=", 1)
                pairs[key.strip()] = val.strip()
        name = pairs.get("Id") or ""
        if name:
            blocks.setdefault(name, {}).update(pairs)
    return blocks


def _timer_state():
    """The schedule as the update server holds it: unit text, live state, and the next elapse."""
    parts = ["echo '@@UNREAD'; ls ~/.config/systemd/user/peace-paths-*.timer 2>/dev/null || true"]
    for mode in UPDATE_UNITS:
        tp, sp = _unit_paths(mode)
        parts.append(f"echo '@@UNIT {mode} timer'; cat {tp} 2>&1 || true")
        parts.append(f"echo '@@UNIT {mode} service'; cat {sp} 2>&1 || true")
    units = " ".join(f"peace-paths-{m}.{k}" for m in UPDATE_UNITS for k in ("timer", "service"))
    parts.append("echo '@@SHOW'; systemctl --user show " + units +
                 " -p Id -p ActiveState -p SubState -p UnitFileState -p State -p NextElapseUSecRealtime"
                 " -p LastTriggerUSec -p LastTriggerUSecMonotonic 2>&1 || true")
    rc, out = _ssh("; ".join(parts), timeout=40)
    if "@@UNIT" not in out:
        return {"ok": False, "error": out.strip() or f"ssh exit {rc}", "timers": []}
    sections, key = {}, None
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("@@"):
            key = s
            sections[key] = []
        elif key:
            sections[key].append(line)
    timers = []
    for mode in UPDATE_UNITS:
        timer_text = "\n".join(sections.get(f"@@UNIT {mode} timer", []))
        service_text = "\n".join(sections.get(f"@@UNIT {mode} service", []))
        if "No such file" in timer_text:
            timers.append({"mode": mode, "missing": True,
                           "unit": f"peace-paths-{mode}.timer",
                           "note": "no such unit on the update server"})
            continue
        show = _show_values("\n".join(sections.get("@@SHOW", [])))
        tshow = show.get(f"peace-paths-{mode}.timer", {})
        sshow = show.get(f"peace-paths-{mode}.service", {})
        timers.append({
            "mode": mode,
            "unit": f"peace-paths-{mode}.timer",
            "serviceUnit": f"peace-paths-{mode}.service",
            "description": (_unit_value(timer_text, "Description") or [""])[0],
            "onCalendar": _unit_value(timer_text, "OnCalendar"),
            "randomizedDelaySec": (_unit_value(timer_text, "RandomizedDelaySec") or [""])[0],
            "persistent": bool(_unit_value(timer_text, "Persistent")),
            "execStart": (_unit_value(service_text, "ExecStart") or [""])[0],
            "timeoutSec": (_unit_value(service_text, "TimeoutSec") or [""])[0],
            "active": tshow.get("ActiveState", ""),
            "subState": tshow.get("SubState", ""),
            "enabled": tshow.get("UnitFileState", ""),
            "nextElapse": tshow.get("NextElapseUSecRealtime", ""),
            "lastTrigger": tshow.get("LastTriggerUSec", ""),
            "serviceState": sshow.get("ActiveState", ""),
            "timerText": timer_text,
            "serviceText": service_text,
        })
    return {"ok": True, "aiServer": AI_SERVER, "timers": timers, "sshExit": rc}


def _retime_unit(text, on_calendar, delay_sec, persistent):
    """Rewrite only the schedule lines this page owns, leaving every other byte of the unit alone.

    A unit file on the server carries comments and lines the operator put there (notes about the lock
    file, a WantedBy, a description). Regenerating the file from a template would erase them, so the
    edit is surgical: the [Timer] section's OnCalendar set, RandomizedDelaySec, AccuracySec, WakeSec and
    Persistent are replaced, everything else is byte-identical. tools/check-admin.py proves that.
    """
    lines = text.splitlines()
    out, in_timer, wrote = [], False, False
    for line in lines:
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            if in_timer and not wrote:
                out.extend(_timer_lines(on_calendar, delay_sec, persistent))
                wrote = True
            in_timer = s.lower() == "[timer]"
            out.append(line)
            continue
        if in_timer and s.split("=", 1)[0].strip().lower() in TIMER_OWNED_KEYS:
            continue
        out.append(line)
    if in_timer and not wrote:
        out.extend(_timer_lines(on_calendar, delay_sec, persistent))
    return "\n".join(out) + "\n"


TIMER_OWNED_KEYS = ("oncalendar", "randomizeddelaysec", "accuracysec", "wakesec", "persistent")


def _timer_lines(on_calendar, delay_sec, persistent):
    lines = [f"OnCalendar={c}" for c in on_calendar]
    if delay_sec not in (None, ""):
        lines.append(f"RandomizedDelaySec={delay_sec}")
    lines.append(f"Persistent={'true' if persistent else 'false'}")
    return lines


def _non_timer_lines(text):
    """Everything a unit file says apart from the schedule lines this page is allowed to change.

    Used to prove the edit is surgical: if this list differs between the old unit and the new one, the
    edit touched something it does not own, and the write is refused before anything is sent.
    """
    out, in_timer = [], False
    for line in (text or "").splitlines():
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            in_timer = s.lower() == "[timer]"
            out.append(s)
            continue
        if in_timer and s.split("=", 1)[0].strip().lower() in TIMER_OWNED_KEYS:
            continue
        out.append(s)
    return out


def _ssh_stdin(command, text, timeout=30):
    """One ssh call with text on its stdin \u2014 how a unit file is written without a temp file on the server."""
    if not AI_SERVER:
        return 1, "no AI server configured \u2014 set PT_AI_SERVER=user@host"
    cmd = ["ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", AI_SERVER, command]
    try:
        p = subprocess.run(cmd, input=text, capture_output=True, timeout=timeout,
                           encoding="utf-8", errors="replace",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 1, f"SSH timed out after {timeout}s"
    except Exception as e:
        return 1, str(e)


def _server_project_dir(state=None):
    """Where the project lives on the update server, read from the service unit that runs it.

    Not hardcoded, because it is not ours to know: the ExecStart line of the unit says which script is
    run, and the folder around that script is the deployment.
    """
    st = state or _timer_state()
    for t in st.get("timers", []):
        ex = t.get("execStart") or ""
        m = re.search(r"(\S*/ai-analyze-prod\.py)", ex)
        if m:
            return m.group(1).rsplit("/", 1)[0]
    return ""


def _calendar_minutes(on_calendar):
    """Minute-of-day times a list of OnCalendar expressions fires at, or None if any is not a shape
    this page understands (a weekday or month expression, a boot-relative line). Declining to answer is
    the alternative to computing a gap from an expression that meant something else."""
    mins = []
    for expr in on_calendar or []:
        m = re.match(r"^\*\-\*\-\*\s+(\d{1,2}(?:,\d{1,2})*):(\d{2})(?::(\d{2}))?(?:\.\d+)?$",
                     str(expr).strip())
        if not m:
            return None
        mm, ss = int(m.group(2)), int(m.group(3) or 0)
        if mm > 59 or ss > 59:
            return None
        for part in m.group(1).split(","):
            hh = int(part)
            if hh > 23:
                return None
            mins.append(hh * 60 + mm + ss)
    return sorted(set(mins)) if mins else None


def _max_gap_minutes(mins):
    if not mins:
        return None
    if len(mins) == 1:
        return 1440
    gaps = [mins[i + 1] - mins[i] for i in range(len(mins) - 1)] + [(mins[0] + 1440) - mins[-1]]
    return max(gaps)


def _tunable_value(tunables, name):
    for t in tunables or []:
        if t.get("name") == name:
            return t.get("current")
    return None


def _schedule_advice(state, tunables):
    """Where the schedule and the engine's own numbers contradict each other.

    Two measured cases. A run whose queue patience is longer than its service timeout is killed by
    systemd before the queue's patience has a chance to expire \u2014 the note on that knob says keep it
    lower, and nobody had checked it. And a window shorter than the gap between runs silently loses
    news: the run reads back six hours, the timer fires every eight, and two hours of the day are never
    fetched by anything. Both are reported as sentences naming the numbers, not as a red icon.
    """
    out = []
    if not state.get("ok"):
        return [state.get("error") or "the update schedule could not be read"]
    wait = _tunable_value(tunables, "endpoint_wait_minutes")
    timeouts = [int(t["timeoutSec"]) for t in state.get("timers", [])
                if str(t.get("timeoutSec") or "").isdigit()]
    if wait and timeouts and int(wait) * 60 >= min(timeouts):
        out.append(f"endpoint_wait_minutes is {wait} min, but the shortest service timeout on the update "
                   f"server is {min(timeouts) // 60} min: systemd kills the run before the AI endpoint "
                   "queue's patience expires. Lower the wait or raise the timeout.")
    for t in state.get("timers", []):
        mins = _calendar_minutes(t.get("onCalendar"))
        gap = _max_gap_minutes(mins)
        if gap is None:
            out.append(f"{t['mode']}: its OnCalendar expressions are not a shape this page can turn into "
                       "a gap, so the window-vs-interval check did not run for it.")
            continue
        knob = "fast_window_hours" if t["mode"] == "fast" else "daily_window_days"
        window = _tunable_value(tunables, knob)
        if window is None:
            continue
        window_min = int(window) * (60 if t["mode"] == "fast" else 1440)
        if window_min < gap:
            out.append(f"{t['mode']} runs at most every {gap / 60:.1f} h but reads back only "
                       f"{window_min / 60:.1f} h ({knob}): the time between runs is longer than what a "
                       "run looks at, so part of every day is never fetched. Widen the window or run more "
                       "often.")
        if t.get("active") and t["active"] not in ("active", ""):
            out.append(f"peace-paths-{t['mode']}.timer is {t['active']} ({t.get('subState') or '?'}): "
                       "it is installed but not running, so nothing triggers that update.")
    return out


def _site_git_state():
    try:
        r = subprocess.run(["git", "ls-files", "--error-unmatch", "site.json"], cwd=str(PROJECT_ROOT),
                           capture_output=True, timeout=20, encoding="utf-8", errors="replace")
        tracked = r.returncode == 0
    except Exception:
        tracked = False
    return {"tracked": tracked,
            "note": ("this repository tracks its own identity: cloning it gives you this site"
                     if tracked else
                     "this checkout gitignores site.json: it is one deployment's identity, not engine "
                     "code, so git will not carry it to the update server")}


def _http_json(url, timeout=8):
    from urllib.request import Request, urlopen
    try:
        req = Request(url, headers={"User-Agent": "papertrail-admin/1.0 (the operator's own panel)"})
        with urlopen(req, timeout=timeout) as r:
            return {"ok": True, "status": getattr(r, "status", 200), "url": url,
                    "body": json.loads(r.read().decode("utf-8", "replace"))}
    except Exception as e:
        return {"ok": False, "url": url, "error": str(e)}


def _server_config_state():
    """Does the update server hold the same settings file this page edits? Git cannot answer that: the
    deployment gitignores its own identity, so the file travels by scp, not by commit."""
    if not AI_SERVER:
        return {"ok": False, "same": None,
                "error": "PT_AI_SERVER is not set, so there is no update server to compare with"}
    d = _server_project_dir()
    if not d:
        return {"ok": False, "same": None,
                "error": "the service unit names no ai-analyze-prod.py path, so where the project lives "
                         "on the update server is not knowable"}
    local = _site_file()
    if not local.exists():
        return {"ok": False, "same": None, "error": f"{local} does not exist"}
    import hashlib
    local_sha = hashlib.sha1(local.read_bytes()).hexdigest()
    rc, out = _ssh(f"sha1sum {d}/site.json 2>&1 || true", timeout=25)
    remote = (out or "").strip().split()
    remote_sha = remote[0] if remote and len(remote[0]) == 40 else ""
    if not remote_sha:
        return {"ok": False, "same": None, "serverPath": f"{d}/site.json",
                "error": (out or "").strip()[:300] or "no site.json on the update server"}
    return {"ok": True, "same": remote_sha == local_sha, "serverPath": f"{d}/site.json",
            "localPath": str(local), "localSha": local_sha[:10], "serverSha": remote_sha[:10]}


def _overview():
    """The main page's facts, each labelled with the machine it came from."""
    rep = _settings_report()
    out = {"settings": rep, "aiServer": AI_SERVER or "", "git": _site_git_state()}
    if AI_SERVER:
        st = _timer_state()
        st["advice"] = _schedule_advice(st, rep.get("tunables", []))
        # The unit texts travel with the schedule because the editor needs them; the status strip does
        # not read them, and a page that fetches the schedule twice to keep the payload small is a page
        # that pays for two round trips to another machine on every open.
        out["schedule"] = st
        out["configOnServer"] = _server_config_state()
    else:
        out["schedule"] = {"ok": False, "timers": [],
                           "error": "PT_AI_SERVER is not set: the schedule lives on the machine that runs "
                                    "the updates, and this machine has not been told which one that is"}
        out["configOnServer"] = {"ok": False, "same": None,
                                 "error": "PT_AI_SERVER is not set"}
    base = (rep.get("site") or {}).get("base_url") or ""
    if base:
        h = _http_json(base.rstrip("/") + "/health.json")
        body = h.get("body") or {}
        out["live"] = {"ok": h.get("ok", False), "url": base.rstrip("/") + "/health.json",
                       "generatedAt": body.get("generatedAt"), "published": body.get("published"),
                       "engine": body.get("scriptVersion"), "warnings": body.get("warnings") or [],
                       "events": (body.get("counts") or {}).get("events")}
    else:
        out["live"] = {"ok": False, "error": "site.json sets no base_url, so nothing here knows what "
                                             "readers are currently being served"}
    return out


def _site_file():
    """Where this checkout's site says its own file is, as the engine answers it.

    The panel must not settle this by convention. In the deployment the file sits at the checkout root;
    in a second site inside a checkout (`PT_SITE_DIR=sites/<slug>`) it sits in the site directory, and a
    panel that read and wrote `PROJECT_ROOT/site.json` there would be editing a different site than the
    one it is displaying. The engine already knows: it reports the path it read.
    """
    rep = _settings_report()
    got = (rep.get("siteFile") or "").strip()
    if got and os.path.isabs(got):
        return Path(got)
    return PROJECT_ROOT / "site.json"


def _write_settings(data):
    site = data.get("site")
    if not isinstance(site, dict):
        return {"ok": False, "error": "expected a JSON object under 'site'"}
    verdict = _validate_proposal(site)
    if (not verdict.get("ok")) and not data.get("force"):
        return {"ok": False, "refused": True,
                "verdicts": verdict.get("verdicts", []), "problem": verdict.get("problem", ""),
                "unknownKeys": verdict.get("unknownKeys", []),
                "note": "Nothing was written. The sentences above are the engine's own about what you "
                        "typed: a value it cannot use keeps its default. Fix them, or send force if you "
                        "mean to keep a value the engine will ignore \u2014 at your own risk, and the page "
                        "will show it as ignored ever after."}
    new = json.dumps(site, ensure_ascii=False, indent=2) + "\n"
    path = _site_file()
    old = path.read_text(encoding="utf-8") if path.exists() else None
    if old == new:
        return {"ok": True, "written": False, "verdicts": verdict.get("verdicts", []),
                "note": "the file already held exactly this"}
    backup = ""
    if old is not None:
        b = path.with_name(path.name + ".bak")
        b.write_text(old, encoding="utf-8")
        backup = str(b)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(new, encoding="utf-8")
    os.replace(str(tmp), str(path))
    after = _settings_report()
    cfg = _server_config_state()
    return {"ok": True, "written": True, "backup": backup,
            "verdicts": after.get("verdicts", []),
            "unknownKeys": after.get("unknownKeys", []),
            "effective": {k["name"]: k["current"] for k in after.get("tunables", [])},
            "onServer": cfg,
            "note": ("" if cfg.get("same") else
                     "Written here. The runs happen on the update server, which still holds its own "
                     "site.json \u2014 send it there (\"send to the update server\") or the next update "
                     "uses the old settings.")}


def _sync_site_to_server():
    if not AI_SERVER:
        return {"ok": False, "error": "PT_AI_SERVER is not set \u2014 this machine has not been told which "
                                      "machine runs the updates"}
    d = _server_project_dir()
    if not d:
        return {"ok": False, "error": "the service unit on the update server names no ai-analyze-prod.py "
                                      "path, so the project directory is not knowable"}
    local = _site_file()
    if not local.exists():
        return {"ok": False, "error": f"{local} does not exist"}
    cmd = ["scp", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", str(local), f"{AI_SERVER}:{d}/site.json"]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=60, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "scp timed out after 60s"}
    if p.returncode != 0:
        return {"ok": False, "error": (p.stderr or p.stdout or f"scp exit {p.returncode}").strip()[:400]}
    rc, out = _ssh("python3 -c \"import json,io; d=json.load(io.open('%s/site.json',encoding='utf-8')); "
                   "print('parses on the update server:', d.get('slug'), d.get('languages'))\"" % d,
                   timeout=25)
    return {"ok": rc == 0, "serverPath": f"{d}/site.json",
            "verified": (out or "").strip()[:300],
            "note": "Only site.json moved. The rest of this deployment's local config \u2014 trackers, "
                    "feeds, prompts, vocabulary \u2014 travels by sync-local-config.sh, which this page "
                    "deliberately does not touch."}


def _apply_schedule(data):
    """Change when the updates run, on the machine that runs them \u2014 and prove the change took.

    Order matters: refuse anything the server's own systemd cannot parse before touching a file; back
    the unit up on the server; write; reload; restart; then ask systemd what it will do next. If the
    timer is not active or has no next elapse, the backup goes back and the timer is restarted from it,
    so a bad expression cannot leave a site with no updates until an operator notices.
    """
    if not AI_SERVER:
        return {"ok": False, "error": "PT_AI_SERVER is not set: there is no scheduler here to change"}
    wanted = data.get("timers") or {}
    if not isinstance(wanted, dict) or not wanted:
        return {"ok": False, "error": "expected {timers: {fast: {onCalendar: [...]}, ...}}"}
    state = _timer_state()
    if not state.get("ok"):
        return {"ok": False, "error": state.get("error") or "the update units could not be read"}
    by_mode = {t["mode"]: t for t in state.get("timers", []) if not t.get("missing")}
    plans = []
    for mode, spec in wanted.items():
        if mode not in UPDATE_UNITS:
            return {"ok": False, "error": f"'{mode}' is not an update this site has "
                                          f"({', '.join(UPDATE_UNITS)})"}
        cur = by_mode.get(mode)
        if not cur:
            return {"ok": False, "error": f"no peace-paths-{mode}.timer on the update server"}
        if not isinstance(spec, dict):
            return {"ok": False, "error": f"{mode}: expected an object"}
        cal = spec.get("onCalendar", cur["onCalendar"])
        if not isinstance(cal, list) or not [c for c in cal if str(c).strip()]:
            return {"ok": False, "error": f"{mode}: OnCalendar must be a non-empty list of expressions"}
        cal = [str(c).strip() for c in cal if str(c).strip()]
        delay = spec.get("randomizedDelaySec", cur["randomizedDelaySec"])
        persistent = spec.get("persistent", cur["persistent"])
        new_text = _retime_unit(cur["timerText"], cal, delay, bool(persistent))
        if _non_timer_lines(new_text) != _non_timer_lines(cur["timerText"]):
            return {"ok": False,
                    "error": f"{mode}: this edit would change lines of the unit this page does not own \u2014 "
                             "refused. Edit that line in the unit file itself on the update server."}
        plans.append({"mode": mode, "cur": cur, "cal": cal, "delay": delay,
                      "persistent": bool(persistent), "newText": new_text,
                      "enabled": spec.get("enabled")})

    # Validate every expression where it counts: the server's own systemd is the only authority on what
    # OnCalendar means, and its parser is the one that will act on the result.
    for plan in plans:
        for expr in plan["cal"]:
            rc, out = _ssh(f"systemd-analyze calendar '{expr}' 2>&1 | head -6", timeout=25)
            if rc != 0:
                return {"ok": False, "error": f"{plan['mode']}: systemd on the update server refuses "
                                              f"OnCalendar={expr!r}: " + (out or "").strip()[:300]}
    if data.get("dryRun"):
        return {"ok": True, "dryRun": True,
                "plans": [{"mode": p["mode"], "before": p["cur"]["onCalendar"], "after": p["cal"],
                           "unitText": p["newText"]} for p in plans]}

    stamp = time.strftime("%Y%m%d-%H%M%S")
    applied, failed = [], []
    for plan in plans:
        tp, _sp = _unit_paths(plan["mode"])
        bak = f"{tp}.bak-{stamp}"
        rc, out = _ssh(f"cp {tp} {bak} && echo backed-up", timeout=25)
        if rc != 0:
            failed.append({"mode": plan["mode"], "error": (out or "").strip()[:300] or "could not back up"})
            continue
        rc, out = _ssh_stdin(f"cat > {tp}", plan["newText"], timeout=30)
        if rc != 0:
            failed.append({"mode": plan["mode"], "error": (out or "").strip()[:300] or "write failed",
                           "backup": bak})
            continue
        svc = f"peace-paths-{plan['mode']}.timer"
        rc, out = _ssh(f"systemctl --user daemon-reload && systemctl --user restart {svc} && sleep 1 && "
                       f"systemctl --user show {svc} -p ActiveState -p SubState -p NextElapseUSecRealtime "
                       f"-p UnitFileState", timeout=45)
        show = dict(l.split("=", 1) for l in (out or "").splitlines() if "=" in l)
        good = show.get("ActiveState") == "active" and show.get("NextElapseUSecRealtime", "n/a") != "n/a"
        if not good and plan["enabled"] in (True, None):
            rc2, out2 = _ssh(f"cp {bak} {tp} && systemctl --user daemon-reload && "
                             f"systemctl --user restart {svc} 2>&1", timeout=45)
            failed.append({"mode": plan["mode"], "rolledBack": rc2 == 0,
                           "error": "the timer is not running with a next elapse after the change: "
                                    + json.dumps(show),
                           "restore": (out2 or "").strip()[:200], "backup": bak})
            continue
        if plan["enabled"] is False:
            _ssh(f"systemctl --user disable --now {svc} 2>&1", timeout=30)
        elif plan["enabled"] is True:
            _ssh(f"systemctl --user enable --now {svc} 2>&1", timeout=30)
        rc, out = _ssh(f"systemctl --user show {svc} -p ActiveState -p SubState -p NextElapseUSecRealtime "
                       f"-p LastTriggerUSec -p UnitFileState", timeout=30)
        final = dict(l.split("=", 1) for l in (out or "").splitlines() if "=" in l)
        applied.append({"mode": plan["mode"], "before": plan["cur"]["onCalendar"], "after": plan["cal"],
                        "backup": bak, "state": final, "delay": plan["delay"],
                        "persistent": plan["persistent"]})
    after = _timer_state()
    return {"ok": not failed, "applied": applied, "failed": failed,
            "state": after, "advice": _schedule_advice(after, _settings_report().get("tunables", []))}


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
                # PP_SERVED_FROM=snapshot to exercise the frontend's rescue path. The declared name is
                # always sent; the older name only when the payload being served asks for it — the same
                # rule functions/data.json.js applies, because a preview that answers differently from
                # production is a preview of nothing. A payload with no such key came from an engine that
                # had no switch, and keeps both names.
                _src = os.environ.get("PP_SERVED_FROM", "kv")
                _txt = raw.decode("utf-8", "replace")
                _legacy = ('"legacyDataHeader"' not in _txt
                           or '"legacyDataHeader": true' in _txt
                           or '"legacyDataHeader":true' in _txt)
                self.send_header("X-Papertrail-Data", _src)
                if _legacy:
                    self.send_header("X-Peace-Paths-Data", _src)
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
        if self.path == "/api/admin/settings":
            rep = _settings_report()
            rep["aiServer"] = AI_SERVER or ""
            rep["git"] = _site_git_state()
            self._json_response(rep)
            return
        if self.path == "/api/admin/overview":
            # The main page's facts, each one labelled with where it came from. "The last run" means a
            # different thing on the machine you are sitting at and the machine that runs the updates,
            # and a page that shows one number for both is how a laptop's quiet looks like a site's quiet.
            self._json_response(_overview())
            return
        if self.path == "/api/server/timers":
            state = _timer_state()
            state["advice"] = _schedule_advice(state, _settings_report().get("tunables", []))
            self._json_response(state)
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

        # Analysis cancel lives on the POST side, where the page has always sent it. Measured here on
        # 2026-12-03: `POST /api/analysis/cancel` answered 404 while the same path under GET answered
        # `{"message": "analysis cancelled"}` — the handler had been written on the GET side, so the Verify
        # tab's Stop button printed "Cancelled" over a request that never reached a handler.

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

        if self.path == "/api/analysis/cancel":
            proc = analysis_status.get("proc")
            killed = bool(proc and proc.poll() is None)
            if killed:
                proc.kill()
            analysis_status["running"] = False
            self._json_response({"message": "analysis cancelled", "killed": killed,
                                 "pid": analysis_status.get("pid") if killed else None})
            return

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
        if self.path == "/api/admin/settings":
            self._json_response(_write_settings(data))
            return
        if self.path == "/api/admin/settings/validate":
            self._json_response(_validate_proposal(data.get("site") or {}))
            return
        if self.path == "/api/admin/sync-site":
            self._json_response(_sync_site_to_server())
            return
        if self.path == "/api/server/timers":
            self._json_response(_apply_schedule(data))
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
