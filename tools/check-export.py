#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/check-export.py — measures the tool that turns this deployment into an engine tree.

It is a deployment tool, so the engine ships no copy of it and no engine battery can run
it; that is also why it went unchecked while it quietly reverted three files. The
measurement that started here: an export run for a two-line tool fix also rewrote
`README.md`, `CONTRACT.md` and `docs/invariants.md` in the engine repository out of this
deployment's legacy `engine/` directory — copies that stopped being current the day the
pin started shipping the real ones. The tag that followed carried three reverted files
into every pinned site, where they read like an engine change. Sizes across tags:
`docs/invariants.md` 20,394 bytes at v0.9.15 and 17,508 at v0.9.16; `README.md` 11,793
then 11,476; `CONTRACT.md` 10,071 then 9,867.

Run: python tools/check-export.py            (no network, no writes outside a temp dir)
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
EXPORT = os.path.join(ROOT, "tools", "papertrail-export.py")

fails = 0
checks = 0


def ok(name, cond, detail=""):
    global checks, fails
    checks += 1
    if not cond:
        fails += 1
    print(f"  [{'FAIL' if not cond else 'ok  '}] {name}" + (f" — {detail}" if detail else ""))


def skip(name, why):
    print(f"  [skip] {name} — {why}")


def sh(argv, timeout=600):
    p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def files_under(path):
    out = []
    for base, _d, names in os.walk(path):
        for n in names:
            out.append(os.path.relpath(os.path.join(base, n), path).replace("\\", "/"))
    return sorted(out)


def main():
    if not os.path.exists(EXPORT):
        skip("every row", f"no {os.path.relpath(EXPORT, ROOT)} in this tree — it is a deployment tool, "
                          "so an engine checkout has nothing here to measure")
        print("\nPASS: 0 problem(s)")
        return 0
    pinned = os.path.exists(os.path.join(ROOT, "ENGINE.lock"))
    print(f"the export tool: {os.path.relpath(EXPORT, ROOT)} "
          f"({'this checkout is a pinned site — ENGINE.lock present' if pinned else 'not pinned here, so the docs rule cannot bite yet'})")

    tmp = tempfile.mkdtemp(prefix="check-export-")
    try:
        # 1 ── a dry run must answer the question without touching anything ──────
        dry = os.path.join(tmp, "dry")
        rc, out = sh([sys.executable, "-X", "utf8", EXPORT, "--dest", dry, "--dry-run"])
        made = files_under(dry)
        ok("a dry run writes nothing at all, so a check (or a nervous operator) can ask what an export "
           "would do", rc == 0 and not made,
           f"rc={rc}, {len(made)} file(s) on disk" + (f": {made[:3]}" if made else ""))
        ok("and it says so in the report, with the number of files it declined to touch",
           "DRY RUN" in out and "would have been" in out,
           next((l.strip()[:120] for l in out.splitlines() if "DRY RUN" in l), "no dry-run line"))

        # 2 ── the engine's own prose is never copied back out of a pinned site ──
        docs = ("CONTRACT.md", "README.md", "docs/invariants.md")
        blocked = [d for d in docs if f"blocked  {d}" in out]
        if pinned:
            ok("a pinned site does not export the engine's prose back into the engine — those files are "
               "what the pin put here, not a source", len(blocked) == 3,
               ", ".join(blocked) if blocked else "nothing was listed as blocked")
        else:
            ok("the tool carries the rule whether or not this checkout can exercise it",
               "never exported from a pinned site" in out or "BLOCKED_DEST" in
               io.open(EXPORT, encoding="utf-8", errors="replace").read(), "the rule is in the tool")

        # 3 ── a leftover engine/ directory is named, never read ─────────────────
        legacy = os.path.isdir(os.path.join(ROOT, "engine"))
        if legacy:
            ok("a legacy `engine/` directory is reported as stale and is not used as the docs source",
               "legacy `engine/` directory" in out and "NOT read" in out,
               next((l.strip()[:150] for l in out.splitlines() if "legacy" in l), "nothing said"))
        else:
            ok("and with no `engine/` directory here, the tool says nothing about one",
               "legacy `engine/` directory" not in out, "no stale directory, no claim about one")

        # 4 ── --only narrows the export to what was actually touched ────────────
        narrow = os.path.join(tmp, "narrow")
        rc, out = sh([sys.executable, "-X", "utf8", EXPORT, "--dest", narrow,
                      "--only", "tools/check-vendor.py,tools/papertrail-vendor.py"])
        got = files_under(narrow)
        ok("--only writes just the named paths: a legacy fix to two tools is not a licence to rewrite 60",
           rc == 0 and got == ["tools/check-vendor.py", "tools/papertrail-vendor.py"],
           f"rc={rc} files={got[:6]}")
        ok("and a narrow export does not renormalise the whole tree behind it",
           ".gitattributes" not in got, "no .gitattributes, no line-ending sweep")

        # 5 ── the clobber itself: prose the engine repository wrote must survive a full export
        dest = os.path.join(tmp, "full")
        os.makedirs(os.path.join(dest, "docs"), exist_ok=True)
        for rel, marker in (("README.md", "prose the engine repository wrote"),
                            ("CONTRACT.md", "prose the engine repository wrote"),
                            ("docs/invariants.md", "prose the engine repository wrote")):
            io.open(os.path.join(dest, *rel.split("/")), "w", encoding="utf-8", newline="").write(
                "# heading\n\n" + marker + " — newer than anything in a deployment's legacy copy.\n")
        rc, out = sh([sys.executable, "-X", "utf8", EXPORT, "--dest", dest])
        kept = {rel: (marker in io.open(os.path.join(dest, *rel.split("/")), encoding="utf-8",
                                        errors="replace").read())
                for rel, marker in (("README.md", "prose the engine repository wrote"),
                                    ("CONTRACT.md", "prose the engine repository wrote"),
                                    ("docs/invariants.md", "prose the engine repository wrote"))}
        ok("a full export into an engine tree that already has newer prose leaves that prose standing "
           "— the exact defect that reverted three files at v0.9.16",
           all(kept.values()), json.dumps(kept))
        shipped = files_under(dest)
        ok("while the code still travels, so the rule did not break the export's actual job",
           "ai-analyze-prod.py" in shipped and "pt.py" in shipped and "functions/data.json.js" in shipped,
           f"{len(shipped)} file(s) in the tree it built")

        # 6 ── runtime state never rides along ──────────────────────────────────
        junk = [f for f in shipped if f.startswith((".state/", ".locks/", "corpus/"))
                or f.endswith((".pyc",)) or "__pycache__" in f]
        ok("and an engine tree built from this deployment carries no runtime state and no .pyc",
           not junk, f"{len(shipped)} file(s), {len(junk)} unwanted" + (f": {junk[:3]}" if junk else ""))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n{'FAIL' if fails else 'PASS'}: {fails} problem(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
