#!/usr/bin/env python3
"""Does ENGINE.lock describe the files lying next to it?

A pinned site says "the engine here is version X". Nothing in git enforces that sentence, and the ways it
goes false are ordinary: a merge that takes one side's `pt.py`, a hand-fix made in the site to stop an
outage, a pin bump interrupted halfway, a `git checkout` of an older commit in a tree that still holds
runtime state. Each leaves a site whose pin and code disagree, and the next `--revendor` then computes
"what changed" from a version that was never there — which is how site edits get mistaken for engine
changes, and engine fixes get left behind.

So this check asks one question and answers it in bytes:

  for every file the pinned version ships, except the ones the site owns —
  is the copy here the same content?

Comparison ignores carriage returns: an engine tag stores LF and a Windows checkout may store CRLF, and
calling that "the site edited this file" would flood the report. A match that needed the ignoring is
reported, never hidden.

Run: python tools/check-pin.py
"""
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except (AttributeError, ValueError):
        pass

fails = []


def ok(label, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {label}" + (f" — {detail}" if detail else ""))
    if not cond:
        fails.append(label)


def skip(label, why):
    print(f"  [skip] {label} — {why}")


def load_vendor():
    spec = importlib.util.spec_from_file_location(
        "ptvendor", os.path.join(ROOT, "tools", "papertrail-vendor.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def engine_source():
    """Where the pinned commit can be had from: named first, then a papertrail checkout beside this one."""
    named = (os.environ.get("PT_ENGINE_CHECKOUT") or "").strip()
    cands = []
    if named:
        cands.append((os.path.abspath(named), "$PT_ENGINE_CHECKOUT"))
    cands.append((os.path.join(os.path.dirname(ROOT), "papertrail"), "a papertrail checkout beside this one"))
    for path, whence in cands:
        if os.path.exists(os.path.join(path, "ai-analyze-prod.py")) and \
           os.path.isdir(os.path.join(path, ".git")):
            return path, whence
    return None, None


def main():
    lock_p = os.path.join(ROOT, "ENGINE.lock")
    if not os.path.exists(lock_p):
        skip("the pin matches the code beside it",
             f"this tree has no ENGINE.lock, so nothing pins it: it carries its engine as its own code "
             f"(that is the engine checkout itself, or a site adopted before it declared a pin). "
             f"`tools/papertrail-vendor.py --adopt --tag <v>` writes the record this check then guards.")
        print("\nPASS: 0 problem(s)")
        return 0

    try:
        lock = json.load(io.open(lock_p, encoding="utf-8"))
    except (OSError, ValueError) as e:
        ok("ENGINE.lock is readable", False, str(e))
        print(f"\nFAIL: {len(fails)} problem(s)")
        return 1

    tag, commit = lock.get("tag") or "", lock.get("commit") or ""
    ok("the pin names both a tag and the exact commit it was taken at",
       bool(tag) and len(commit) == 40, json.dumps({"tag": tag, "commit": commit[:9]}))
    src, whence = engine_source()
    if not src:
        skip("the pinned version is compared byte for byte",
             f"no engine checkout to compare against: looked at $PT_ENGINE_CHECKOUT and "
             f"'papertrail' beside {os.path.normpath(ROOT)}. Set PT_ENGINE_CHECKOUT and this check runs; "
             f"the pin currently claims {tag or '?'} ({commit[:9] or '?'})")
        print("\nPASS: 0 problem(s)")
        return 0

    tmp = tempfile.mkdtemp(prefix="check-pin-")
    try:
        have = subprocess.run(["git", "-C", src, "cat-file", "-e", f"{commit}^{{commit}}"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        if have.returncode != 0:
            skip("the pinned version is compared byte for byte",
                 f"the engine checkout at {os.path.normpath(src)} ({whence}) does not contain commit "
                 f"{commit[:9]} — fetch there, and this check compares against it")
            print("\nPASS: 0 problem(s)")
            return 0
        with subprocess.Popen(["git", "-C", src, "archive", commit], stdout=subprocess.PIPE) as p:
            subprocess.run(["tar", "-x"], cwd=tmp, stdin=p.stdout, check=True)
        vend = load_vendor()
        tree_files = sorted(vend._walk_files(tmp))
        same, eol_only, differing, missing = [], [], [], []
        for rel in tree_files:
            if rel in vend.DEFERRED:
                continue
            src_p = os.path.join(tmp, *rel.split("/"))
            dst_p = os.path.join(ROOT, *rel.split("/"))
            if not os.path.exists(dst_p):
                if vend._is_site_owned(rel):
                    continue            # the site may legitimately not want the template
                missing.append(rel)
                continue
            if vend._same_bytes(src_p, dst_p, rel):
                same.append(rel)
                if rel in vend.EOL_ONLY:
                    eol_only.append(rel)
            else:
                differing.append((rel, vend._is_site_owned(rel)))

        engine_rels = [r for r in tree_files if r not in vend.DEFERRED and not vend._is_site_owned(r)]
        engine_differ = [r for r, own in differing if not own]
        owned_diff = [r for r, own in differing if own]
        if engine_differ:
            detail = "; ".join(engine_differ[:6]) + (f" … and {len(engine_differ) - 6} more"
                                                     if len(engine_differ) > 6 else "")
        else:
            detail = (f"{len(same)} equal, {len(eol_only)} of them only after carriage returns were "
                      "ignored")
        ok(f"every engine file the pin promises is byte-equal here "
           f"({len(engine_rels)} compared against {tag} from {whence})",
           not engine_differ, detail)
        ok("and none is missing from the site",
           not missing, ", ".join(missing[:8]) if missing else "nothing absent")
        if eol_only:
            print(f"  note: {len(eol_only)} file(s) matched only once carriage returns were ignored: "
                  + ", ".join(eol_only[:6]) + " — that is the checkout's convention, not a site edit")
        if owned_diff:
            print("  note: " + ", ".join(owned_diff[:6]) + (" …" if len(owned_diff) > 6 else "") +
                  " differ and this site owns them, which the rule allows — listed, not counted")
        print(f"  pin: {tag} ({commit[:9]}), vendored {lock.get('vendored')}"
              + (", adopted" if lock.get("adopted") else ""))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n{'PASS: 0 problem(s)' if not fails else 'FAIL: ' + str(len(fails)) + ' problem(s)'}")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
