#!/usr/bin/env python3
"""The admin page that sets the site's settings and timings is wired to the engine, not to its own opinion.

The old admin panel had an "Auto-Update" tab with three interval boxes, an on/off switch and a "Deploy
live" toggle. It was a picture of a scheduler: its endpoint answered a hardcoded "Auto-update not
available in test environment", the intervals it wrote were read by nothing, and the toggle had not
been true since the updates moved to the AI server. It survived for months because nothing checked
that a control on a settings page reaches the thing it claims to control.

The General panel is built the other way round. Every field, every knob, every range and every
sentence about a value comes from the engine's own `--settings` report, and the schedule is read and
edited in the systemd unit files on the machine that runs the updates. That is only true if four
lists stay in step, and this checker fails the build when one of them drifts:

  A. the tab bar, the panel map, the tab map, the loader calls, and the handler functions;
  B. the knob groups on the page and the engine's `TUNABLES` table;
  C. the unit-file surgery — what a schedule write may and may not touch;
  D. the `systemctl show` parser, which once read one timer's next run as another timer's;
  E. the arithmetic of advice, where the schedule and the engine's numbers contradict each other;
  F. the write path: validation refuses before writing, and writes land in the site the panel shows;
  G. the paths the page fetches and the routes dev-serve actually serves;
  H. if this machine has an update server: a dry run, read-only, and proof the unit text did not move.

Run: python tools/check-admin.py
"""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except (AttributeError, ValueError):
        pass

fails = []
skips = []


def ok(name, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    if not cond:
        fails.append(name)


def skip(name, why):
    print(f"  [skip] {name} — {why}")
    skips.append(name)


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


sys.path.insert(0, HERE)
import ptconfig  # noqa: E402

ADMIN_HTML = os.path.join(ROOT, "admin", "index.html")
DEV_SERVE = os.path.join(ROOT, "test", "dev-serve.py")

# The real unit text, captured read-only from the deployment's update server on 2026-12-03. It is a
# fixture because the thing under test is a text edit against a file that carries an operator's own
# comments: a tidy synthetic unit would prove nothing about what a write does to those comments.
FAST_TIMER = """[Unit]
Description=Fast update for Peace Paths (daytime every 2h 07-21, twice at night)

[Timer]
OnCalendar=*-*-* 7,9,11,13,15,17,19,21:00:00
OnCalendar=*-*-* 01:00:00
OnCalendar=*-*-* 05:00:00
RandomizedDelaySec=10min
Persistent=true

[Install]
WantedBy=timers.target
"""

FAST_SERVICE = """[Unit]
Description=Peace Paths Fast Update (last 2h articles)
After=network-online.target
# NOTE: Uses lock file (.locks/ai-update.lock) — skips if daily is running
# See: ai-analyze-prod.py --status to check lock state

[Service]
Type=oneshot
WorkingDirectory=/home/erez/peace-paths
Environment=PYTHONIOENCODING=utf-8
Environment=PYTHONUNBUFFERED=1
# Deploy pipeline changes from git instead of scp. The leading '-' means a
# failed pull (offline, conflict) never stops the update itself.
ExecStartPre=-/usr/bin/git -C /home/erez/peace-paths pull --ff-only origin main
ExecStart=/usr/bin/python3 /home/erez/peace-paths/ai-analyze-prod.py --fast
TimeoutSec=1800

[Install]
WantedBy=default.target
"""

SHOW_OUTPUT = """Id=peace-paths-fast.timer
Names=peace-paths-fast.timer
ActiveState=active
SubState=waiting
NextElapseUSecRealtime=Wed 2026-12-03 09:07:45 IST
LastTriggerUSec=Tue 2026-12-02 21:12:03 IST
UnitFileState=enabled

Id=peace-paths-daily.timer
Names=peace-paths-daily.timer
ActiveState=active
SubState=waiting
NextElapseUSecRealtime=Thu 2026-12-03 02:00:00 IST
UnitFileState=enabled
"""

# Measured on the deployment's server: `Id=` does not come back first in its block. A parser that
# assumed it did attributed every block to the wrong unit and read one timer's next run as the other
# timer's — which is how a schedule panel can show a run that will never happen.
SHOW_SCRAMBLED = """Names=peace-paths-daily.timer
UnitFileState=enabled
NextElapseUSecRealtime=Thu 2026-12-04 02:00:00 IST
SubState=waiting
ActiveState=active
Id=peace-paths-daily.timer

Names=peace-paths-fast.timer
UnitFileState=enabled
NextElapseUSecRealtime=Wed 2026-12-03 09:07:45 IST
SubState=waiting
ActiveState=active
Id=peace-paths-fast.timer
"""


class FakeUpdateServer:
    """A stand-in for the update server, answering the shell commands the schedule writer sends.

    Changing when the updates run means editing unit files on another machine that systemd is running —
    the most destructive thing this panel can do. It has to be measured against a server that can be
    broken on purpose: one whose timer comes back dead after a write, one whose systemd refuses an
    expression, one whose backup is the only thing left standing. The real server is exercised later,
    read-only, in section H.
    """

    def __init__(self, timers=None, verify="good"):
        self.files = {}
        for mode, text in (timers or {"fast": FAST_TIMER, "daily": FAST_TIMER}).items():
            self.files[f"~/.config/systemd/user/peace-paths-{mode}.timer"] = text
            self.files[f"~/.config/systemd/user/peace-paths-{mode}.service"] = FAST_SERVICE
        self.verify = verify            # "good": the timer is active with a next elapse after a write
        self.log = []                   # every command the writer thought it needed

    def show(self, unit, good=None):
        good = self.verify if good is None else good
        if good == "good":
            return (f"Id={unit}\nActiveState=active\nSubState=waiting\nUnitFileState=enabled\n"
                    f"NextElapseUSecRealtime=Wed 2026-12-03 09:07:45 IST\n"
                    f"LastTriggerUSec=Tue 2026-12-02 21:12:03 IST\n")
        return (f"Id={unit}\nActiveState=inactive\nSubState=dead\nUnitFileState=enabled\n"
                f"NextElapseUSecRealtime=n/a\n")

    def _state_output(self):
        out = ["@@UNREAD"]
        for mode in ("fast", "daily"):
            tp, sp = f"~/.config/systemd/user/peace-paths-{mode}.timer", f"~/.config/systemd/user/peace-paths-{mode}.service"
            out.append(f"@@UNIT {mode} timer")
            out.extend(self.files.get(tp, f"cat: {tp}: No such file or directory").splitlines())
            out.append(f"@@UNIT {mode} service")
            out.extend(self.files.get(sp, f"cat: {sp}: No such file or directory").splitlines())
        out.append("@@SHOW")
        blocks = [self.show(f"peace-paths-{m}.timer") for m in ("fast", "daily")]
        blocks += [self.show(f"peace-paths-{m}.service") for m in ("fast", "daily")]
        out.append("\n".join(blocks))
        return "\n".join(out)

    def ssh(self, command, timeout=30):
        self.log.append(command)
        if "@@SHOW" in command:
            return 0, self._state_output()
        m = re.search(r"systemd-analyze calendar '([^']*)'", command)
        if m:
            if "nonsense" in m.group(1) or m.group(1).startswith("@"):
                return 1, f"Invalid setting '{m.group(1)}': Failed to parse timestamp."
            return 0, "Original or default form: valid"
        m = re.match(r"^cp (\S+) (\S+) && echo backed-up$", command)
        if m:
            if m.group(1) not in self.files:
                return 1, "cp: cannot stat: No such file"
            self.files[m.group(2)] = self.files[m.group(1)]
            return 0, "backed-up"
        m = re.match(r"^cp (\S+) (\S+) && systemctl --user daemon-reload", command)
        if m:                                  # the rollback path
            self.files[m.group(2)] = self.files.get(m.group(1), "")
            return 0, ""
        m = re.search(r"systemctl --user restart (\S+) && sleep 1 && systemctl --user show", command)
        if m:
            return 0, self.show(m.group(1))
        m = re.search(r"systemctl --user show (\S+) -p", command)
        if m:
            return 0, self.show(m.group(1))
        return 0, ""

    def ssh_stdin(self, command, text, timeout=30):
        self.log.append(command)
        m = re.match(r"^cat > (\S+)$", command)
        if m:
            self.files[m.group(1)] = text
            return 0, ""
        return 1, "unhandled"


def main():
    print(ptconfig.mode_line())
    html = io.open(ADMIN_HTML, encoding="utf-8", newline="").read()
    ds = load(DEV_SERVE, "pt_dev_serve")

    engine = load(os.path.join(ROOT, "ai-analyze-prod.py"), "pt_engine_for_admin")
    ptconfig.point_at_config(engine, quiet=True)
    knob_names = sorted(engine.TUNABLES)

    # ── A. the panel's wiring: bar, maps, loaders and handlers are four lists, not prose ──
    print("\nA. the panel's wiring")
    bar = re.search(r"<div style=\"display:flex;gap:0;margin-bottom:14px[^\"]*\">(.*?)</div>", html, re.S)
    ok("the tab bar is findable in the file", bool(bar))
    tab_calls = re.findall(r"switchTab\('([a-z-]+)'\)", bar.group(1) if bar else "")
    tab_ids = re.findall(r'id="(tab[A-Za-z]+)"', bar.group(1) if bar else "")
    panels_map = re.search(r"const panels = \{(.*?)\};", html, re.S)
    tabs_map = re.search(r"const tabs = \{(.*?)\};", html, re.S)
    map_panels = re.findall(r"'([a-z-]+)': '(\w+)'", panels_map.group(1) if panels_map else "")
    map_tabs = re.findall(r"'([a-z-]+)': '(\w+)'", tabs_map.group(1) if tabs_map else "")
    ok("every tab the bar offers is in the panel map", set(tab_calls) == {k for k, _ in map_panels},
       f"bar {sorted(tab_calls)} vs map {sorted(k for k, _ in map_panels)}")
    ok("every tab the bar offers has a button id in the tab map",
       set(tab_calls) == {k for k, _ in map_tabs})
    ok("the panel map and the tab map name the same tabs",
       [k for k, _ in map_panels] == [k for k, _ in map_tabs])
    missing_panel = [pid for _k, pid in map_panels if f'id="{pid}"' not in html]
    ok("every panel named by the map exists in the page", not missing_panel, str(missing_panel))
    missing_btn = [tid for _k, tid in map_tabs if f'id="{tid}"' not in html]
    ok("every tab button named by the map exists in the page", not missing_btn, str(missing_btn))
    loaders = dict(re.findall(r"if \(tab === '([a-z-]+)'\) (\w+)\(\);", html))
    want_loaders = {"general": "loadOverview", "server": "loadServerStatus",
                    "narratives": "loadNarratives"}
    ok("a tab that fetches its own data does so when it is opened", loaders == want_loaders,
       json.dumps(loaders))
    boot = html[html.rindex("(async function("):]
    ok("the panels that load once are loaded at boot, so no tab can open empty",
       "loadData()" in boot and "loadPrompts()" in boot)
    for _tab, fn in loaders.items():
        ok(f"the loader {fn}() for {_tab} is defined", bool(re.search(rf"\b(async )?function {fn}\b", html)))
    # every control this page renders — in its markup or in the HTML its own JS builds — names a
    # function that exists. A button wired to a function that was renamed, or never written, is the
    # same defect as the Auto-Update tab's toggles: a control that reaches nothing.
    controls = sorted(set(re.findall(r"on(?:click|input|change|submit)=\"(\w+)\(", html)))
    for fn in controls:
        ok(f"the control named {fn}() exists", bool(re.search(rf"\b(async )?function {fn}\b", html)))
    ok("the page's own controls were looked at, not assumed present", len(controls) >= 8,
       f"{len(controls)} controls: {', '.join(controls[:12])}")
    ok("the General panel is the page you land on",
       "switchTab('general')" in html[html.rindex("(async function()"):])
    ok("Categories is not the default view any more",
       '<div id="categoriesPanel" style="display:none">' in html)
    retired = [t for t in ("autoUpdatePanel", "tabAutoUpdate", "loadAutoUpdateStatus",
                           "auCountdownInterval", "/api/admin/auto-update") if t in html]
    ok("the picture of a scheduler is gone from the page, not merely hidden", not retired, str(retired))

    ok("the page states the settings-file version from the report, and holds no version number of its own",
       "s.schemaVersionSeen" in html and "s.schemaVersion" in html
       and not re.search(r"schema_version\W{0,3}[:=]\W{0,2}1\b", html))

    # ── B. the knobs on the page are the engine's knobs ────────────────────────────────
    print("\nB. the knobs are the engine's, in the engine's ranges")
    kg = re.search(r"const KNOB_GROUPS = \{(.*?)\};", html, re.S)
    page_knobs = sorted(re.findall(r"([a-z_]+):\s*'[a-z]+'", kg.group(1) if kg else ""))
    ok("every knob the engine offers has a place on the page", page_knobs == knob_names,
       f"page {len(page_knobs)} vs engine {len(knob_names)}; "
       f"missing {sorted(set(knob_names) - set(page_knobs))}, extra {sorted(set(page_knobs) - set(knob_names))}")
    kg_pairs = re.findall(r"([a-z_]+):\s*'([a-z]+)'", kg.group(1) if kg else "")
    groups = {g for _k, g in kg_pairs}
    titles = set(re.findall(r"^  ([a-z]+): \[", re.search(r"const GROUP_TITLES = \{(.*?)\n\};" , html, re.S).group(1), re.M))
    order = re.findall(r"'([a-z]+)'", re.search(r"const GROUP_ORDER = \[(.*?)\];", html, re.S).group(1))
    ok("every group a knob is put in has a heading", groups <= titles, str(sorted(groups - titles)))
    ok("every group heading is placed in the page's order", titles == set(order),
       f"{sorted(titles ^ set(order))}")
    ok("no group is ordered but empty of meaning", all(o in groups or o in titles for o in order))
    ok("the page takes each knob's range from the engine, and holds none of its own",
       'min="${gesc(k.range[0])}"' in html and 'max="${gesc(k.range[1])}"' in html
       and not re.search(r"range:\s*\[", html))
    ok("the sentence under a knob is the engine's reason, not the page's paraphrase",
       "${gesc(k.up)}" in html)
    ok("the page distinguishes a knob this site set from a knob at its default",
       "k.inFile" in html and "default " in html)
    ok("a knob can be put back to the engine's default from the page",
       "function resetKnob" in html and "k.default" in html)

    # ── B2. the identity page renders each field as the engine says it is ──────────────
    print("\nB2. a field the engine calls a decision is offered as a decision, not as a sentence")
    fields = {}
    try:
        rep0 = ds._settings_report()
        fields = rep0.get("fields") or {}
    except Exception as e:                                          # noqa: BLE001
        ok("the settings report the page renders from can be read at all", False, f"{type(e).__name__}: {e}")
    bool_fields = sorted(k for k, v in fields.items()
                         if isinstance(v, dict) and v.get("kind") == "bool")
    ok("the engine declares fields whose value is a yes or a no, so this section has something to measure",
       bool_fields, f"{len(fields)} fields read from the engine, kinds: "
       f"{sorted({v.get('kind') for v in fields.values() if isinstance(v, dict)})}")
    ri = html.index("function renderIdentity()")
    renderer = html[ri:html.index("function gfield(", ri)]
    far = 10 ** 9
    has_bool = "spec.kind === 'bool'" in renderer
    bool_at = renderer.index("spec.kind === 'bool'") if has_bool else far
    else_at = renderer.index("} else {") if "} else {" in renderer else far
    ok("the renderer answers a bool field with a control of its own, before anything falls through to a "
       "text box",
       has_bool and bool_at < else_at,
       f"the bool branch sits {bool_at} chars into the renderer, ahead of the text-box fallback at "
       f"{else_at}" if has_bool else
       "no branch for a decision field, so a yes/no becomes a string the engine will refuse")
    body = (html.split("function setFieldBool", 1)[1].split("}", 1)[0]
            if "function setFieldBool" in html else "")
    ok("and that control writes a boolean and keeps the key: the only thing the engine accepts, and the "
       "only way an operator can see a switch they turned off",
       "setFieldBool(" in renderer and "EDIT[key] = !!on" in body and "delete EDIT[key]" not in body,
       " ".join(body.split())[:140] if body else "no setFieldBool control to read")
    ok("the page holds no list of which fields are decisions of its own — it renders the engine's kind",
       not any(k in renderer for k in bool_fields),
       f"the renderer names {sorted({k for k in bool_fields if k in renderer})} directly; the engine "
       "already says which kind each field is" if any(k in renderer for k in bool_fields)
       else f"{len(bool_fields)} decision fields rendered by kind: {', '.join(bool_fields)}")
    ok("what the engine refuses is reported through the same door the page writes through, so a wrong "
       "control cannot pass quietly",
       '"refused": True' in io.open(os.path.join(ROOT, "test", "dev-serve.py"),
                                    encoding="utf-8", errors="replace").read()
       and "_validate_proposal" in io.open(os.path.join(ROOT, "test", "dev-serve.py"),
                                           encoding="utf-8", errors="replace").read(),
       "the panel's write asks the engine before it writes")

    # ── C. what a schedule write may touch ─────────────────────────────────────────────
    print("\nC. the schedule write is surgery on the unit file, not a rewrite of it")
    new = ds._retime_unit(FAST_TIMER, ["*-*-* 8,14,20:00:00"], "5min", False)
    lines = [l.strip() for l in new.splitlines()]
    ok("the OnCalendar lines become exactly the proposed set",
       [l for l in lines if l.startswith("OnCalendar=")] == ["OnCalendar=*-*-* 8,14,20:00:00"],
       json.dumps([l for l in lines if l.startswith("OnCalendar=")]))
    ok("every old OnCalendar line is gone, not just the first",
       sum(1 for l in lines if l.startswith("OnCalendar=")) == 1)
    ok("the unit's own Description survives byte for byte",
       "Description=Fast update for Peace Paths (daytime every 2h 07-21, twice at night)" in new)
    ok("the [Install] section survives", "WantedBy=timers.target" in new)
    ok("jitter is written from the proposal", "RandomizedDelaySec=5min" in new)
    ok("Persistent is written as the operator asked", "Persistent=false" in new)
    ok("nothing else about the file moved",
       ds._non_timer_lines(new) == ds._non_timer_lines(FAST_TIMER))
    svc_same = ds._retime_unit(FAST_SERVICE, ["*-*-* 03:00:00"], "1min", True)
    ok("a unit with no [Timer] section is not edited at all by a schedule change",
       svc_same == FAST_SERVICE)
    ok("the operator's comment inside the service file is not a schedule line",
       "ExecStartPre=-/usr/bin/git" in svc_same and "# NOTE: Uses lock file" in svc_same)
    odd = FAST_TIMER.replace("OnCalendar=*-*-* 05:00:00", "  Persistent = true  ")
    odd_new = ds._retime_unit(odd, ["*-*-* 06:00:00"], "", True)
    ok("a schedule key written with odd spacing is still owned and replaced",
       sum(1 for l in odd_new.splitlines() if l.strip().lower().startswith("persistent")) == 1,
       json.dumps([l for l in odd_new.splitlines() if "ersistent" in l]))
    withtimer = FAST_TIMER.replace("[Install]", "[Comment-ish]\nPersistent=true\n\n[Install]")
    wt_new = ds._retime_unit(withtimer, ["*-*-* 06:00:00"], "1min", False)
    ok("a same-named key in a section the page does not own is left alone",
       "Persistent=true" in wt_new[wt_new.index("[Comment-ish]"):],
       json.dumps(wt_new.splitlines()[-6:]))
    ok("a unit that ended without a newline ends with exactly one",
       ds._retime_unit(FAST_TIMER.rstrip("\n"), ["*-*-* 06:00:00"], "", True).endswith("\n")
       and not ds._retime_unit(FAST_TIMER.rstrip("\n"), ["*-*-* 06:00:00"], "", True).endswith("\n\n"))
    tampered = new.replace("Description=Fast update", "Description=Quiet update")
    ok("an edit that also changed a line the page does not own is detectable, so it can be refused",
       ds._non_timer_lines(tampered) != ds._non_timer_lines(FAST_TIMER))
    commented = FAST_TIMER.replace("[Timer]", "[Timer]\n# jitter is deliberate: the feeds rate-limit")
    cm_new = ds._retime_unit(commented, ["*-*-* 06:00:00"], "2min", True)
    ok("a comment inside the [Timer] section survives a schedule change",
       "# jitter is deliberate: the feeds rate-limit" in cm_new)

    # ── D. reading systemd's answer ────────────────────────────────────────────────────
    print("\nD. systemctl's own answer, parsed in the order it actually arrives")
    vals = ds._show_values(SHOW_SCRAMBLED)
    fast = vals.get("peace-paths-fast.timer") or {}
    daily = vals.get("peace-paths-daily.timer") or {}
    ok("a block whose Id= arrives last is still named correctly", bool(fast) and bool(daily),
       json.dumps(sorted(vals.keys())))
    ok("one timer's next run is not read as the other timer's",
       fast.get("NextElapseUSecRealtime") == "Wed 2026-12-03 09:07:45 IST"
       and daily.get("NextElapseUSecRealtime") == "Thu 2026-12-04 02:00:00 IST",
       f"fast {fast.get('NextElapseUSecRealtime')!r} daily {daily.get('NextElapseUSecRealtime')!r}")
    ok("a property systemd did not report is absent, not guessed",
       "LastTriggerUSec" not in daily)
    ok("the ordered output parses too", (ds._show_values(SHOW_OUTPUT).get("peace-paths-fast.timer") or {})
       .get("ActiveState") == "active")
    ok("unit values are read for every occurrence of a repeating key",
       ds._unit_value(FAST_TIMER, "OnCalendar") == ["*-*-* 7,9,11,13,15,17,19,21:00:00",
                                                    "*-*-* 01:00:00", "*-*-* 05:00:00"])

    # ── E. advice: the schedule and the engine's numbers disagreeing ───────────────────
    print("\nE. advice, which is the panel noticing what the numbers contradict")
    mins = ds._calendar_minutes(ds._unit_value(FAST_TIMER, "OnCalendar"))
    ok("the real fast schedule becomes fire times", mins is not None and len(mins) == 10, str(mins))
    ok("the widest gap in that schedule is measured, not assumed",
       ds._max_gap_minutes(mins) == 240, str(ds._max_gap_minutes(mins)))
    ok("a schedule this page cannot turn into times is declined, not guessed at",
       ds._calendar_minutes(["Mon *-*-* 02:00:00"]) is None
       and ds._calendar_minutes(["@reboot"]) is None
       and ds._calendar_minutes(["*-*-* 02:00:00"]).count(120) == 1)
    knobs = [{"name": "fast_window_hours", "current": 6}, {"name": "endpoint_wait_minutes", "current": 8}]
    state = {"ok": True, "timers": [{"mode": "fast", "onCalendar": ["*-*-* 00:00:00", "*-*-* 12:00:00"],
                                     "active": "active", "timeoutSec": "1800"}]}
    adv = ds._schedule_advice(state, knobs)
    ok("a window shorter than the gap between runs is named, with both numbers and the knob",
       any("6.0 h" in a and "12.0 h" in a and "fast_window_hours" in a for a in adv), json.dumps(adv))
    state2 = {"ok": True, "timers": [{"mode": "fast", "onCalendar": ds._unit_value(FAST_TIMER, "OnCalendar"),
                                      "active": "active", "timeoutSec": "1800"}]}
    adv2 = ds._schedule_advice(state2, knobs)
    ok("the same window is silent when the schedule covers it", not any("fast_window_hours" in a for a in adv2),
       json.dumps(adv2))
    state3 = {"ok": True, "timers": [{"mode": "fast", "onCalendar": ds._unit_value(FAST_TIMER, "OnCalendar"),
                                      "active": "active", "timeoutSec": "300"}]}
    adv3 = ds._schedule_advice(state3, [{"name": "endpoint_wait_minutes", "current": 8},
                                        {"name": "fast_window_hours", "current": 6}])
    ok("patience longer than the service timeout is named, because systemd kills the run first",
       any("endpoint_wait_minutes" in a and "systemd kills" in a for a in adv3), json.dumps(adv3))
    state4 = {"ok": True, "timers": [{"mode": "daily", "onCalendar": ["*-*-* 02:00:00"],
                                      "active": "inactive", "subState": "dead", "timeoutSec": "14400"}]}
    adv4 = ds._schedule_advice(state4, [{"name": "daily_window_days", "current": 7}])
    ok("a timer that is installed but not running is reported as causing nothing",
       any("inactive" in a and "nothing triggers" in a for a in adv4), json.dumps(adv4))
    ok("a schedule that could not be read is reported as not read, not as healthy",
       ds._schedule_advice({"ok": False, "error": "ssh refused"}, knobs) == ["ssh refused"])

    # ── F. the write path ──────────────────────────────────────────────────────────────
    print("\nF. writing settings: the engine refuses first, and the file lands where the panel points")
    site_json = os.path.join(ROOT, "site.json")
    sha_before = hashlib.sha1(io.open(site_json, "rb").read()).hexdigest() if os.path.exists(site_json) else None
    tmp = tempfile.mkdtemp(prefix="pt-admin-")
    saved_env = os.environ.get("PT_SITE_DIR")
    saved_ai = ds.AI_SERVER
    try:
        io.open(os.path.join(tmp, "site.json"), "w", encoding="utf-8").write(json.dumps(
            {"slug": "admin-check", "name": {"en": "Admin check"}, "base_url": "https://admin-check.pages.dev",
             "languages": ["en"], "default_language": "en"}, ensure_ascii=False, indent=2))
        os.environ["PT_SITE_DIR"] = tmp
        ds.AI_SERVER = ""
        ok("the panel asks the engine where this site's file is, instead of assuming the checkout root",
           str(ds._site_file()) == os.path.join(tmp, "site.json"), str(ds._site_file()))
        rep = ds._settings_report()
        ok("the settings report says which engine answered", bool(rep.get("engineVersion")),
           str(rep.get("engineVersion")))
        ok("the report carries the engine's field table and its knob table",
           bool(rep.get("fields")) and len(rep.get("tunables") or []) == len(knob_names))
        r = ds._write_settings({"site": json.loads(io.open(os.path.join(tmp, "site.json"),
                                                           encoding="utf-8").read())
                                | {"tuning": {"archive_retention_days": 2}}})
        ok("a knob outside the engine's range is refused before anything is written",
           r.get("refused") is True and r.get("written") is None, json.dumps(r)[:220])
        ok("the refusal quotes the engine's own sentence about that value",
           any("archive_retention_days" in v and "2" in v for v in r.get("verdicts") or []),
           json.dumps(r.get("verdicts"))[:220])
        ok("a refused proposal left the file exactly as it was",
           json.loads(io.open(os.path.join(tmp, "site.json"), encoding="utf-8").read())
           .get("tuning") is None)
        r = ds._write_settings({"site": {"slug": "admin-check", "name": {"en": "Admin check"},
                                         "base_url": "https://admin-check.pages.dev", "languages": ["en"],
                                         "default_language": "en", "legacy_data_header": True}})
        ok("a decision written through the panel's own door lands as a decision: the engine then reports "
           "the older header name as asked for",
           r.get("written") is True and (ds._settings_report().get("dataSignal") or {}).get("legacyRequested")
           is True, json.dumps(r)[:180])
        r = ds._write_settings({"site": {"slug": "admin-check", "name": {"en": "Admin check"},
                                         "base_url": "https://admin-check.pages.dev", "languages": ["en"],
                                         "default_language": "en", "legacy_data_header": False}})
        sig_off = ds._settings_report().get("dataSignal") or {}
        ok("and switched back off it is reported off, with nothing answering under the older name",
           r.get("written") is True and sig_off.get("legacyRequested") is False
           and sig_off.get("legacy") is None, json.dumps(sig_off)[:180])
        r = ds._write_settings({"site": {"slug": "admin-check", "name": {"en": "Admin check"},
                                         "base_url": "https://admin-check.pages.dev", "languages": ["en"],
                                         "default_language": "en", "legacy_data_header": "false"}})
        ok("a string standing in for that decision is refused before the file is touched, which is how a "
           "wrong control would surface",
           r.get("refused") is True and any("legacy_data_header" in v for v in r.get("verdicts") or []),
           json.dumps(r.get("verdicts") or r)[:220])
        r = ds._write_settings({"site": {"slug": "admin-check", "name": {"en": "Admin check"},
                                         "base_url": "https://admin-check.pages.dev", "languages": ["en"],
                                         "default_language": "en", "tuning": {"not_a_knob": 4}}})
        ok("a tuning key the engine has never heard of is refused, not quietly dropped",
           r.get("refused") is True and any("not_a_knob" in v for v in r.get("verdicts") or []),
           json.dumps(r)[:200])
        r = ds._write_settings({"site": {"slug": "Bad Slug!", "name": {"en": "Admin check"},
                                         "base_url": "https://admin-check.pages.dev", "languages": ["en"],
                                         "default_language": "en"}})
        ok("an identity the engine cannot use is refused with the engine's reason",
           r.get("refused") is True and bool(r.get("verdicts") or r.get("problem")),
           json.dumps(r.get("verdicts") or r.get("problem"))[:220])
        r = ds._write_settings({"site": {"slug": "admin-check", "name": {"en": "Admin check"},
                                         "base_url": "https://admin-check.pages.dev", "languages": ["en"],
                                         "default_language": "en",
                                         "tuning": {"archive_retention_days": 7}}})
        ok("a good proposal is written, to the site the panel is showing",
           r.get("written") is True and os.path.exists(os.path.join(tmp, "site.json")), json.dumps(r)[:200])
        written = json.loads(io.open(os.path.join(tmp, "site.json"), encoding="utf-8").read())
        ok("the written file carries the knob", (written.get("tuning") or {}).get("archive_retention_days") == 7)
        after = ds._settings_report()
        eff = {k["name"]: k["current"] for k in after.get("tunables") or []}
        ok("after the write, the engine itself reports the new value",
           eff.get("archive_retention_days") == 7, str(eff.get("archive_retention_days")))
        reported = {k["name"]: k for k in after.get("tunables") or []}
        ok("and reports it as this site's choice rather than a default",
           reported.get("archive_retention_days", {}).get("inFile") is True)
        ok("the write made a backup rather than replacing the file with nothing to go back to",
           bool(r.get("backup")) and os.path.exists(r["backup"]))
        r = ds._write_settings({"site": {"slug": "admin-check", "name": {"en": "Admin check"},
                                         "base_url": "https://admin-check.pages.dev", "languages": ["en"],
                                         "default_language": "en", "site_owner": "nobody"},
                                "force": True})
        ok("force writes a file whose key nothing reads, and says which key nothing reads",
           r.get("written") is True and "site_owner" in json.dumps(r.get("unknownKeys")),
           json.dumps(r.get("unknownKeys")))
        r = ds._write_settings({"site": "not an object"})
        ok("a payload that is not an object is refused in words", r.get("ok") is False
           and "object" in (r.get("error") or ""))
        ok("the update server comparison says plainly that no update server is configured",
           ds._server_config_state().get("error", "").startswith("PT_AI_SERVER is not set"),
           json.dumps(ds._server_config_state())[:160])
        ok("sending the file to an update server that was never named fails in words",
           "PT_AI_SERVER" in (ds._sync_site_to_server().get("error") or ""))
        st = ds._apply_schedule({"timers": {"fast": {"onCalendar": ["*-*-* 04:00:00"]}}})
        ok("changing a schedule with no update server named is refused, not attempted locally",
           st.get("ok") is False and "PT_AI_SERVER" in (st.get("error") or ""), json.dumps(st)[:160])
        ok("nothing written here ever touched this deployment's own settings file",
           sha_before is None or hashlib.sha1(io.open(site_json, "rb").read()).hexdigest() == sha_before)
    finally:
        if saved_env is None:
            os.environ.pop("PT_SITE_DIR", None)
        else:
            os.environ["PT_SITE_DIR"] = saved_env
        ds.AI_SERVER = saved_ai
        shutil.rmtree(tmp, ignore_errors=True)

    print("\nF2. the schedule write, measured against a server that can be broken on purpose")
    saved_ai = ds.AI_SERVER
    saved_ssh, saved_stdin = ds._ssh, ds._ssh_stdin
    try:
        ds.AI_SERVER = "fake@update.server"
        fake = FakeUpdateServer()
        ds._ssh, ds._ssh_stdin = fake.ssh, fake.ssh_stdin
        st = ds._timer_state()
        ok("the panel reads the schedule from unit text, not from a remembered cron string",
           st.get("ok") is True and st["timers"][0]["onCalendar"] == ds._unit_value(FAST_TIMER, "OnCalendar"),
           json.dumps(st.get("error"))[:200])
        ok("the service's TimeoutSec is read from the service, which is where it lives",
           st["timers"][0]["timeoutSec"] == "1800", st["timers"][0]["timeoutSec"])
        ok("the ExecStart line tells the panel where the project lives on that machine",
           ds._server_project_dir(st) == "/home/erez/peace-paths", ds._server_project_dir(st))
        r = ds._apply_schedule({"dryRun": True, "timers": {"fast": {"onCalendar": ["*-*-* 6,18:00:00"]}}})
        ok("a dry run answers a plan and touches nothing",
           r.get("dryRun") is True and fake.files["~/.config/systemd/user/peace-paths-fast.timer"] == FAST_TIMER
           and not [c for c in fake.log if c.startswith("cat >")], json.dumps(r)[:160])
        ok("a dry run still asks the server's own systemd whether the expression means anything",
           any("systemd-analyze calendar" in c for c in fake.log))
        r = ds._apply_schedule({"timers": {"fast": {"onCalendar": ["*-*-* 6,18:00:00"],
                                                    "randomizedDelaySec": "15min", "persistent": True}}})
        tp = "~/.config/systemd/user/peace-paths-fast.timer"
        ok("a schedule change is written to the timer unit on the update server",
           r.get("ok") is True and "OnCalendar=*-*-* 6,18:00:00" in fake.files[tp],
           json.dumps(r.get("failed"))[:200])
        ok("the unit is backed up on the server before it is rewritten",
           any(k != tp and fake.files[k] == FAST_TIMER for k in fake.files),
           json.dumps(sorted(k for k in fake.files if ".bak-" in k)))
        ok("the running unit is reloaded and restarted, not just edited on disk",
           any("daemon-reload" in c and "restart peace-paths-fast.timer" in c for c in fake.log))
        ok("the change is confirmed by asking systemd when the next run now is",
           (r["applied"][0]["state"].get("NextElapseUSecRealtime") or "").startswith("Wed"),
           json.dumps(r["applied"][0]["state"]))
        ok("what the unit says apart from the schedule is byte-identical to what it said before",
           ds._non_timer_lines(fake.files[tp]) == ds._non_timer_lines(FAST_TIMER))
        ok("the operator's own Description line still says what they wrote",
           "Description=Fast update for Peace Paths" in fake.files[tp])
        refused = ds._apply_schedule({"timers": {"fast": {"onCalendar": ["nonsense"]}}})
        ok("a schedule the server's own systemd refuses is refused in words naming the expression",
           refused.get("ok") is False and "nonsense" in (refused.get("error") or ""),
           json.dumps(refused)[:200])
        writes_before = len([c for c in fake.log if c.startswith("cat >")])
        files_before = dict(fake.files)
        ds._apply_schedule({"timers": {"fast": {"onCalendar": ["nonsense", "@reboot"]}}})
        ok("a refused schedule sends no write to the server",
           len([c for c in fake.log if c.startswith("cat >")]) == writes_before,
           f"writes before and after: {writes_before}")
        ok("a second refusal leaves the unit files exactly where the first left them",
           fake.files == files_before)
        ok("an expression that is not a calendar expression at all is also refused by the server's parser",
           ds._apply_schedule({"timers": {"fast": {"onCalendar": ["@reboot"]}}}).get("ok") is False)
        dead = FakeUpdateServer(verify="dead")
        ds._ssh, ds._ssh_stdin = dead.ssh, dead.ssh_stdin
        r = ds._apply_schedule({"timers": {"fast": {"onCalendar": ["*-*-* 6,18:00:00"]}}})
        ok("a timer that comes back dead after the write is reported as a failure, not as applied",
           r.get("ok") is False and r["failed"] and r["failed"][0]["mode"] == "fast",
           json.dumps(r.get("failed"))[:220])
        ok("and the backup goes back, so the site is not left with a timer that will never fire",
           dead.files[tp] == FAST_TIMER and r["failed"][0].get("rolledBack") is True,
           json.dumps({k: v[:40] for k, v in dead.files.items() if ".bak-" in k}))
        ok("the rollback is a restore plus a restart, not just a promise",
           any(c.startswith("cp ") and ".bak-" in c and "daemon-reload" in c for c in dead.log))
        missing = FakeUpdateServer(timers={"daily": FAST_TIMER})
        ds._ssh, ds._ssh_stdin = missing.ssh, missing.ssh_stdin
        r = ds._apply_schedule({"timers": {"fast": {"onCalendar": ["*-*-* 06:00:00"]}}})
        ok("asking to reschedule an update this server has no unit for is refused by name",
           "peace-paths-fast.timer" in (r.get("error") or ""), json.dumps(r)[:160])
        ok("a missing unit is visible in the state as missing, not as an empty schedule",
           any(t.get("missing") for t in ds._timer_state()["timers"]))
        r = ds._apply_schedule({"timers": {"fortnightly": {"onCalendar": ["*-*-* 06:00:00"]}}})
        ok("a mode that is not one of this site's updates is named as such",
           "fortnightly" in (r.get("error") or ""), json.dumps(r)[:160])
        full = FakeUpdateServer()
        ds._ssh, ds._ssh_stdin = full.ssh, full.ssh_stdin
        r = ds._apply_schedule({"timers": {"fast": {"onCalendar": []}}})
        ok("an empty schedule is refused rather than taken as 'stop the updates'",
           r.get("ok") is False and "non-empty" in (r.get("error") or ""), json.dumps(r)[:160])

        real_retime = ds._retime_unit

        def sloppy(text, cal, delay, persistent):
            return real_retime(text, cal, delay, persistent).replace(
                "Description=Fast update", "Description=Quiet update")

        saved_retime = ds._retime_unit
        ds._retime_unit = sloppy
        try:
            r = ds._apply_schedule({"timers": {"fast": {"onCalendar": ["*-*-* 06:00:00"]}}})
            ok("an edit that would also change a line the page does not own is refused before sending",
               r.get("ok") is False and "does not own" in (r.get("error") or ""), json.dumps(r)[:200])
        finally:
            ds._retime_unit = saved_retime
    finally:
        ds.AI_SERVER, ds._ssh, ds._ssh_stdin = saved_ai, saved_ssh, saved_stdin

    # ── G. the page's fetches and the server's routes are two lists that must agree ─────
    print("\nG. what the page asks for, and what the preview server answers")
    dev = io.open(DEV_SERVE, encoding="utf-8", newline="").read()
    at = dev.index("def do_POST")
    get_routes = set(re.findall(r'self\.path == "(/api/[^"]+)"', dev[:at]))
    get_routes |= set(re.findall(r'self\.path\.startswith\("(/api/[^"]+)"', dev[:at]))
    post_routes = set(re.findall(r'self\.path == "(/api/[^"]+)"', dev[at:]))
    for grp in re.findall(r'self\.path in \(([^)]*)\)', dev[at:]):
        post_routes |= {p.strip().strip('"') for p in grp.split(",") if p.strip()}
    fetched_get = set(re.findall(r"fetch\('(/api/[^']+)'", html))
    fetched_post = set(re.findall(r"fetch\('(/api/[^']+)'[^;]*?method: ?'POST'", html, re.S))
    bad = sorted(p for p in fetched_get if not any(p == r or p.startswith(r) for r in get_routes | post_routes))
    ok("every path the page fetches is a route the preview serves", not bad, str(bad))
    bad_post = sorted(p for p in fetched_post if p not in post_routes)
    ok("every path the page posts to is a route that accepts a post", not bad_post,
       f"{bad_post}; POST routes: {sorted(post_routes)}")
    for need in ("/api/admin/settings", "/api/admin/overview", "/api/admin/settings/validate",
                 "/api/admin/sync-site", "/api/server/timers"):
        ok(f"the {need} route exists", need in get_routes or need in post_routes)
    ok("the page no longer asks for the endpoint that answered a hardcoded lie",
       "/api/admin/auto-update" not in html)

    # ── H. if this machine knows the update server: read-only proof ────────────────────
    print("\nH. the update server, read-only")
    if not ds.AI_SERVER:
        skip("the schedule read and the dry-run plan", "PT_AI_SERVER is not set in this checkout, "
             "so there is no update server to ask; the plan text above is what would be written")
    else:
        st = ds._timer_state()
        ok("the update server's units can be read", st.get("ok") is True, str(st.get("error")))
        modes = {t.get("mode") for t in st.get("timers", []) if not t.get("missing")}
        ok("both updates are found by name", {"fast", "daily"} <= modes, str(sorted(modes)))
        withelapse = [t for t in st.get("timers", []) if t.get("nextElapse")]
        ok("every running timer has a next elapse to show an operator", len(withelapse) >= 1,
           json.dumps({t["mode"]: t.get("nextElapse") for t in st.get("timers", [])}))
        before = {t["mode"]: t.get("timerText") for t in st.get("timers", [])}
        plan = ds._apply_schedule({"dryRun": True, "timers": {
            t["mode"]: {"onCalendar": t["onCalendar"], "randomizedDelaySec": t["randomizedDelaySec"],
                        "persistent": t["persistent"]} for t in st.get("timers", []) if not t.get("missing")}})
        ok("the dry run answers a plan rather than an assertion", plan.get("ok") is True
           and plan.get("dryRun") is True, json.dumps(plan)[:200])
        same = all(p["before"] == p["after"] for p in plan.get("plans", []))
        ok("re-applying the schedule that is in force answers that nothing would change", same,
           json.dumps({p["mode"]: [p["before"], p["after"]] for p in plan.get("plans", [])})[:300])
        st2 = ds._timer_state()
        after = {t["mode"]: t.get("timerText") for t in st2.get("timers", [])}
        ok("and a dry run really wrote nothing: the unit text on the server is unchanged",
           before == after)
        ok("the deployment directory on the update server is read from the unit's own ExecStart",
           ds._server_project_dir(st).endswith("peace-paths"), ds._server_project_dir(st))
        adv = ds._schedule_advice(st, ds._settings_report().get("tunables", []))
        ok("the live schedule is measured against the live knobs and answers in sentences",
           isinstance(adv, list), json.dumps(adv)[:300])
        window_adv = [a for a in adv if "fast_window_hours" in a or "daily_window_days" in a]
        gap_ok = all((ds._max_gap_minutes(ds._calendar_minutes(t["onCalendar"])) or 0)
                     <= (60 * (int(ds._tunable_value(ds._settings_report().get("tunables", []),
                                                     "fast_window_hours") or 0)
                                if t["mode"] == "fast" else
                                1440 * (int(ds._tunable_value(ds._settings_report().get("tunables", []),
                                                              "daily_window_days") or 0))))
                     for t in st.get("timers", []) if not t.get("missing"))
        ok("the complaint about a short window appears exactly when the numbers say it should",
           bool(window_adv) == (not gap_ok), json.dumps(window_adv)[:220])

    # ── I. a report is a question, not a run ───────────────────────────────────────────
    print("\nI. reading a site's settings leaves that site alone")
    tmp = tempfile.mkdtemp(prefix="pt-admin-report-")
    try:
        io.open(os.path.join(tmp, "site.json"), "w", encoding="utf-8").write(json.dumps(
            {"slug": "admin-report", "name": {"en": "Admin report"},
             "base_url": "https://admin-report.pages.dev", "languages": ["en"], "default_language": "en"}))
        rep = ds._settings_report(site_dir=tmp, dotenv=False)
        left = sorted(d for d in os.listdir(tmp) if d != "site.json")
        ok("asking the engine for a settings report creates no runtime directory in a site",
           not left, f"left behind: {left}")
        ok("the report still names where a run's things would go",
           bool((rep.get("paths") or {}).get("state")), json.dumps(rep.get("paths"))[:200])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    if skips:
        print(f"⚠ {len(skips)} check(s) did not run: {', '.join(skips)}")
    if fails:
        print(f"FAIL: {len(fails)} problem(s)")
        for f in fails:
            print("  -", f)
        return 1
    print(f"PASS: 0 problem(s)  ({len(knob_names)} knobs seen on the page)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
