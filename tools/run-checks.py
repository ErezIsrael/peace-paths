#!/usr/bin/env python3
"""Run every check this project has, and say what each one actually looked at.

One command, because the answer to "is this engine healthy?" is currently eight commands and a
memory of which ones read the live site, which ones read this deployment's local config, and which
ones read a fixture. Each line therefore reports the source it used — real config, example config,
a site fixture, or synthetic data — because a green tick over a check that quietly had nothing to
read is the failure mode this repository has now hit five times.

    python tools/run-checks.py                 # everything, offline
    python tools/run-checks.py --live          # + the checks that call the model or the live site
    python tools/run-checks.py check-frames    # just one

Exit code is the number of failing checks, not the number of failures inside them.
"""
import argparse
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

# name, command, kind. "offline" runs anywhere; "model" costs an inference; "live" reads the site.
PY = sys.executable
CHECKS = [
    ("check-languages", [PY, "tools/check-languages.py"], "offline"),
    ("check-frames", [PY, "tools/check-frames.py"], "offline"),
    ("check-assets", [PY, "tools/check-assets.py"], "offline"),
    ("check-vocabulary", [PY, "tools/check-vocabulary.py"], "offline"),
    ("check-narrative-contract", [PY, "tools/check-narrative-contract.py"], "offline"),
    ("check-signal-levels", [PY, "tools/check-signal-levels.py"], "offline"),
    ("check-archive-dedupe", [PY, "tools/check-archive-dedupe.py"], "offline"),
    ("check-pt", [PY, "tools/check-pt.py"], "offline"),
    ("check-new-site", [PY, "tools/check-new-site.py"], "offline"),
    ("check-vendor", [PY, "tools/check-vendor.py"], "offline"),
    ("check-pin", [PY, "tools/check-pin.py"], "offline"),
    ("check-export", [PY, "tools/check-export.py"], "offline"),
    ("check-corpus", [PY, "tools/check-corpus.py"], "offline"),
    ("check-endpoint-lock", [PY, "tools/check-endpoint-lock.py"], "offline"),
    ("check-ai-transport", [PY, "tools/check-ai-transport.py"], "offline"),
    ("check-wizard", [PY, "tools/check-wizard.py"], "offline"),
    ("check-tuning", [PY, "tools/check-tuning.py"], "offline"),
    ("check-paraphrase-fold", [PY, "tools/check-paraphrase-fold.py"], "offline"),
    ("check-fetch-identity", [PY, "tools/check-fetch-identity.py"], "offline"),
    ("check-translation-cache", [PY, "tools/check-translation-cache.py"], "offline"),
    ("check-admin", [PY, "tools/check-admin.py"], "offline"),
    ("test-functions", ["node", "tools/test-functions.mjs"], "offline"),
    ("py-compile", [PY, "-m", "py_compile", "ai-analyze-prod.py"], "offline"),
    ("check-signal-levels --live", [PY, "tools/check-signal-levels.py", "--live"], "model"),
    ("check-clustering", [PY, "tools/check-clustering.py"], "model"),
    ("eval-content (live payload)", [PY, "tools/eval-content.py"], "live"),
    ("eval-memory (live milestones)", [PY, "tools/eval-memory.py"], "live"),
]

MARK = ("PASS", "FAIL", "SKIP")


def parts_skipped(out):
    """How many things a check said it skipped, inside a run that ended in PASS.

    A checker that declines part of its own work is honest in its own output and invisible in this
    summary: "14 passed" reads the same whether 14 checks measured everything or one of them measured
    nothing because the fixture it needs is not here. So the count is carried up and reported.
    """
    n = 0
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("[skip]") or s.lower().startswith("skip"):
            n += 1
    return n


def tally(line):
    upper = line.upper()
    for m in MARK:
        if m in upper:
            return m
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("only", nargs="?", help="run one check by name")
    ap.add_argument("--live", action="store_true", help="include checks that call the model or the site")
    args = ap.parse_args()

    # Say what this checkout is configured with before any verdict is printed: nine green rows over
    # example mocks and nine green rows over a live deployment are different claims.
    sys.path.insert(0, HERE)
    import ptconfig
    print(ptconfig.mode_line())

    failures, skipped, rows = 0, 0, []
    missing_tools = []
    not_shipped = []
    partial = {}
    for name, cmd, kind in CHECKS:
        if args.only and args.only != name:
            continue
        if kind != "offline" and not args.live:
            skipped += 1
            rows.append((name, "SKIP", f"{kind} check — pass --live to run it"))
            continue
        # A check that belongs to a file this tree does not ship is not a failure and not a pass: a
        # site repository carries the engine's battery list but not a deployment's own tooling (no
        # admin panel, so no check-admin). Saying "missing" is the only honest answer, and the summary
        # counts it separately from a missing binary so the two cannot be confused.
        script = next((a for a in cmd[1:] if a.endswith(".py") and a.replace(os.sep, "/").startswith("tools/")),
                      None)
        if script and not os.path.exists(os.path.join(ROOT, script.replace("/", os.sep))):
            skipped += 1
            not_shipped.append(name)
            rows.append((name, "SKIP", f"this tree does not ship {script} — that check has nothing to measure here"))
            print(f"  SKIP  {name:34} {rows[-1][2]}", flush=True)
            continue
        try:
            proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace")
        except FileNotFoundError:
            # A check that cannot start on this machine is not a passing check. Say which binary is
            # absent, and keep the rest of the battery running — the server has no node, so the
            # Functions tests can only be read on a machine that does.
            skipped += 1
            missing_tools.append(name)
            rows.append((name, "SKIP", f"this machine has no {cmd[0]!r} — the check did not run"))
            print(f"  SKIP  {name:34} {rows[-1][2]}", flush=True)
            continue
        out = (proc.stdout or "") + (proc.stderr or "")
        lines = [l for l in out.splitlines() if l.strip()]
        verdict = tally(lines[-1]) if lines else None
        if proc.returncode != 0:
            verdict = "FAIL"
        elif verdict is None:
            verdict = "PASS"
        # A command that succeeds by printing nothing (a compile, a lint) still has to say what it
        # did, or a green row proves only that nothing was written.
        detail = lines[-1].strip() if lines else "succeeded without output"
        if verdict == "FAIL":
            failures += 1
            tail = [l for l in lines if "FAIL" in l.upper()][:3]
            detail = "; ".join(tail) or detail
        rows.append((name, verdict, detail))
        if verdict == "PASS":
            nskip = parts_skipped(out)
            if nskip:
                partial[name] = nskip
        print(f"  {verdict:4}  {name:34} {detail[:110]}", flush=True)

    if args.only:
        return 1 if failures else 0

    print(f"\n{len(rows) - skipped - failures} passed, {failures} failed, {skipped} skipped "
          f"({'pass --live for the model and live-site checks' if skipped else 'nothing skipped'})")
    if missing_tools:
        print(f"  ⚠ {len(missing_tools)} of those skips is a missing tool, not a choice: "
              f"{', '.join(missing_tools)}")
    if not_shipped:
        print(f"  ℹ {len(not_shipped)} check(s) are a deployment's own tooling and are not in this tree: "
              f"{', '.join(not_shipped)}")
    if partial:
        print(f"  ⚠ {len(partial)} passing check(s) skipped part of themselves: "
              + ", ".join(f"{k} ({v})" for k, v in partial.items())
              + " — each says why in its own output; read that before believing the green row")
    return failures


if __name__ == "__main__":
    sys.exit(main())
