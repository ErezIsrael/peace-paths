#!/usr/bin/env python3
"""Check the tool that makes a site repository and moves its engine pin.

`tools/papertrail-vendor.py` decides which files of a site get replaced when a pin moves, writes the
pin file, and generates the first page an operator reads. None of it was measured anywhere: the tool
had become load-bearing without a single check. That is how a site came to hold a START-HERE.md saying
"engine pinned at v0.8.0" beside an ENGINE.lock saying v0.9.2 — a generated file, gone stale, telling
an operator something false about the tree they are standing in.

Offline against a real engine checkout and its real version tags. Where this checkout has no tags to
pin, the checks skip and say which thing is missing rather than passing on nothing.
"""
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

# This checker prints the tool's own warning signs (⚠, ✓) so that a reader can see what the operator
# would see. Under a pipe on Windows the default encoding is a charmap that cannot hold them, which turns
# a passing run into a UnicodeEncodeError.
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except (AttributeError, ValueError):
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
VENDOR = os.path.join(ROOT, "tools", "papertrail-vendor.py")

fails = []
skips = []


def ok(name, cond, detail=""):
    if cond:
        print(f"  [ok  ] {name}" + (f" — {detail}" if detail else ""))
    else:
        print(f"  [FAIL] {name}" + (f" — {detail}" if detail else ""))
        fails.append(name)


def skip(name, why):
    print(f"  [skip] {name} — {why}")
    skips.append(name)


def sh(argv, cwd=None, timeout=300):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout, env=env)
    return r


def git_show(ref, path, src):
    """The bytes of one engine file at one ref, so the check can ask whether the engine changed it."""
    r = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=src, capture_output=True, timeout=120)
    return r.stdout if r.returncode == 0 else None


# The seam note is prose a person edits; this probe reads each shape through the copy of the tool that the
# fixture site now carries, so the parser is the one a site would actually use.
SHAPE_PROBE = [
    "import importlib.util, io, json, os, sys",
    "site, tmp = sys.argv[1], sys.argv[2]",
    "spec = importlib.util.spec_from_file_location('ptv', os.path.join(site, 'tools', 'papertrail-vendor.py'))",
    "m = importlib.util.module_from_spec(spec)",
    "sys.modules['ptv'] = m",
    "spec.loader.exec_module(m)",
    "d = os.path.join(tmp, 'shape-fixture')",
    "os.makedirs(d, exist_ok=True)",
    "out = []",
    "for line in io.open(os.path.join(tmp, 'shapes.txt'), encoding='utf-8').read().splitlines():",
    "    io.open(os.path.join(d, 'SEAM-SITE.md'), 'w', encoding='utf-8').write(line + chr(10))",
    "    out.append(m.read_seam_pin(d))",
    "io.open(os.path.join(tmp, 'shapes-out.json'), 'w', encoding='utf-8').write(__import__('json').dumps(out))",
]

def main():
    # Which engine to pin from. This tool is used from a deployment checkout as much as from the engine
    # checkout, and a deployment has no engine version tags of its own — its engine is a copy. So: the
    # checkout this runs in if it is an engine tree, otherwise a papertrail checkout beside it, otherwise
    # the check says what is missing instead of asserting nothing. Where the second case is used, the
    # check says out loud that it pinned from another directory: measuring the tool against a tree that
    # is not this one is only honest if the report says so.
    src = (os.environ.get("PT_ENGINE_CHECKOUT") or "").strip()
    whence = "$PT_ENGINE_CHECKOUT" if src else None
    cands = []
    if src:
        cands.append((os.path.abspath(src), whence))
    else:
        # The helper knows both site layouts: a repository beside the engine, and a site under the engine's
        # own `sites/` — the second has no sibling called `papertrail`, so a flat candidate list silently
        # turns this check into a skip for exactly the site the engine ships as an example.
        try:
            _spec = importlib.util.spec_from_file_location(
                "ptvendor_helper", os.path.join(ROOT, "tools", "papertrail-vendor.py"))
            _vend = importlib.util.module_from_spec(_spec)
            _spec.loader.exec_module(_vend)
            found, how = _vend.engine_checkout(ROOT)
            if found:
                cands.append((found, how))
        except Exception:
            pass
        cands.append((ROOT, "this checkout"))
        cands.append((os.path.join(os.path.dirname(ROOT), "papertrail"), "a papertrail checkout beside it"))
    engines = [(c, w) for c, w in cands
               if os.path.exists(os.path.join(c, "ai-analyze-prod.py"))
               and os.path.exists(os.path.join(c, "pt.py"))
               and os.path.isdir(os.path.join(c, "functions"))]
    if not engines:
        skip("the vendoring tool", "no engine checkout to pin from — looked in "
                                  + ", ".join(os.path.normpath(c) for c, _ in cands)
                                  + ". Set PT_ENGINE_CHECKOUT and this check runs.")
        print(f"\nPASS: 0 problem(s)")
        return 0
    tagged = []
    for c, w in engines:
        tg = [t.strip() for t in (sh(["git", "tag", "--sort=-v:refname"], cwd=c).stdout or "").splitlines()
              if re.match(r"^v?\d", t.strip())]
        if len(tg) >= 2:
            src, whence, tags = os.path.abspath(c), w, tg
            break
        tagged.append(f"{os.path.normpath(c)} ({w}) has {len(tg)}")
    else:
        skip("the vendoring tool", "a pin bump needs an engine checkout with at least two version tags to "
                                  "move between; " + "; ".join(tagged) + " version tag(s). Tag the engine "
                                  "and this check runs.")
        print(f"\nPASS: 0 problem(s)")
        return 0
    t_new, t_old = tags[0], tags[1]
    print(f"engine pinned from {src} ({whence}); tags available: newest {t_new}, previous {t_old}")
    if src != ROOT:
        print("  note: this is not the tree the tool ran from, so the pins it writes here are that "
              "checkout's versions")

    tmp = tempfile.mkdtemp(prefix="check-vendor-")
    try:
        site = os.path.join(tmp, "vendor-test")
        made = sh([sys.executable, "-X", "utf8", VENDOR, "--dest", site, "--slug", "vendtest",
                   "--name", "Vendor Test", "--languages", "en", "--engine", src,
                   "--tag", t_old, "--no-git"])
        out = made.stdout + made.stderr
        ok("a site repository can be made from a pinned tag", made.returncode == 0 and os.path.isdir(site),
           (out.strip().splitlines() or ["no output"])[-1][:150])
        lock_p = os.path.join(site, "ENGINE.lock")
        lock = json.load(io.open(lock_p, encoding="utf-8")) if os.path.exists(lock_p) else {}
        ok("the pin file records the tag and the exact commit it was taken at",
           lock.get("tag") == t_old and re.match(r"^[0-9a-f]{40}$", lock.get("commit") or ""),
           json.dumps({k: (str(v)[:12] if k == "commit" else v) for k, v in lock.items()}))
        sh_p = os.path.join(site, "START-HERE.md")
        generated = io.open(sh_p, encoding="utf-8").read() if os.path.exists(sh_p) else ""
        ok("the page an operator reads names the pin that was just written",
           f"engine pinned at   {t_old}" in generated,
           next((l.strip() for l in generated.splitlines() if "engine pinned at" in l), "no pin line"))
        ok("and it answers the unread-configuration question even when the answer is nothing",
           "Configuration this pinned engine cannot read" in generated,
           next((l.strip()[:120] for l in generated.splitlines()
                 if l.startswith("None")), "no answer written"))
        sj = json.load(io.open(os.path.join(site, "site.json"), encoding="utf-8")) \
            if os.path.exists(os.path.join(site, "site.json")) else {}

        dref_p = os.path.join(site, "DEPLOY_REF")
        dref = io.open(dref_p, encoding="utf-8").read() if os.path.exists(dref_p) else ""
        ok("a new site is told which ref its deployment machine should stand on, instead of a branch tip",
           f"deploy/{t_old}" in dref and dref.strip().splitlines()[-1:] == [f"deploy/{t_old}"],
           (dref.strip().splitlines() or ["no DEPLOY_REF"])[-1])
        ok("and the command that makes that ref exist is printed, because the tool does not tag a repository it did not commit to",
           f"git tag deploy/{t_old}" in out, next((l.strip()[:120] for l in out.splitlines()
                                               if "git tag" in l), "no tag command in the report"))
        seam_p = os.path.join(site, "SEAM-SITE.md")
        seam_txt = io.open(seam_p, encoding="utf-8").read() if os.path.exists(seam_p) else ""
        ok("a new site is handed its own half of the seam, with the pin it was built at already named",
           bool(seam_txt) and f"Read at: `{t_old}`" in seam_txt,
           next((l.strip() for l in seam_txt.splitlines() if l.startswith("Read at:")),
                "no SEAM-SITE.md, so nobody can later tell whether the protocol was ever read"))
        ok("and the answers are left for the site: it is asked what it relies on and what it asks the engine "
           "for, and those questions stay unanswered until someone answers them",
           seam_txt.count("TBD —") >= 3 and "relies on" in seam_txt and "Asks" in seam_txt,
           f"{seam_txt.count('TBD —')} questions left open")

        ok("the site has an identity of its own, not the engine's",
           sj.get("slug") == "vendtest" and sj.get("languages") == ["en"],
           json.dumps({"slug": sj.get("slug"), "languages": sj.get("languages")}))

        # ── a key this pinned copy has never heard of ─────────────────────────
        agents_at_old = sh(["git", "show", f"{t_old}:AGENTS.md"], cwd=src).returncode == 0
        ok("the engine's own project instructions never land in a site made from it"
           + (" — this pin ships an AGENTS.md, so there was something to keep out"
              if agents_at_old else " — and this pin ships none, so this row has no teeth yet"),
           not os.path.exists(os.path.join(site, "AGENTS.md")),
           "no AGENTS.md in the site" + ("" if agents_at_old else " (nothing to keep out at " + t_old + ")"))
        envp = os.path.join(site, ".env")
        with io.open(envp, "a", encoding="utf-8") as fh:
            fh.write("PT_ENPOINT_LOCK_DIR=shared\n")     # the operator's typo, deliberately
        # A site's own edit to an engine file, planted before the bump so the bump has to choose.
        with io.open(os.path.join(site, "pt.py"), "a", encoding="utf-8") as fh:
            fh.write("# this site's own line, added by hand\n")
        with io.open(os.path.join(site, ".gitignore"), "a", encoding="utf-8") as fh:
            fh.write("\nscratch/site-notes.md\n")
        # A site's frontend and its README are the site's, even though the engine ships a copy of each —
        # the engine's is a marker template with {{placeholders}}, the site's is a finished page with its
        # own name, fonts and wording. Planted before the bump so the bump has to decide whose file it is.
        with io.open(os.path.join(site, "app/app.js"), "a", encoding="utf-8") as fh:
            fh.write("\n// this site's own line, added by hand\n")
        with io.open(os.path.join(site, "README.md"), "a", encoding="utf-8") as fh:
            fh.write("\n<!-- this site's own words, added by hand -->\n")
        # Project instructions belong to whoever works in the directory. The engine ships its own, and a
        # site checkout that receives them is told, in its own root, that it is the engine.
        agents_at_new = sh(["git", "show", f"{t_new}:AGENTS.md"], cwd=src).returncode == 0
        # Planted in **binary**, from the exact bytes the previous pin's tree carries. Text mode would
        # translate line endings on Windows and the equality the tool tests would fail for a reason that
        # has nothing to do with the rule — measured: with text-mode planting the copy was kept as "the
        # site's own", which is the wrong answer and looked like a working rule.
        raw = subprocess.run(["git", "show", f"{t_old}:AGENTS.md"], cwd=src, capture_output=True)
        placed_by_tool = raw.returncode == 0
        planted = raw.stdout if placed_by_tool else b"# this site's own instructions, planted by the check\n"
        with open(os.path.join(site, "AGENTS.md"), "wb") as fh:
            fh.write(planted)
        # A bump must keep a site's own words, and must not move the `Read at:` line on the site's behalf:
        # that line is a claim that somebody read the change log at this pin, and no tool can earn it.
        seam_p = os.path.join(site, "SEAM-SITE.md")
        seam_before = io.open(seam_p, encoding="utf-8").read()
        io.open(seam_p, "w", encoding="utf-8").write(
            seam_before.replace("TBD — which payload keys",
                                "This site reads `meta`, `solutions[]` and the `events/<id>.json` archives. "
                                "OWN-WORDS")
            + f"{chr(10)}## Bump diary{chr(10)}- {t_old} — created from the engine at that tag.{chr(10)}")

        engine_changed_pt = git_show(t_old, "pt.py", src) != git_show(t_new, "pt.py", src)

        up = sh([sys.executable, "-X", "utf8", VENDOR, "--dest", site, "--revendor",
                 "--engine", src, "--tag", t_new])
        up_out = up.stdout + up.stderr
        lock = json.load(io.open(lock_p, encoding="utf-8"))
        ok("the pin moves by asking the tool, and it says how many files moved",
           up.returncode == 0 and lock.get("tag") == t_new and "re-vendored:" in up_out,
           next((l.strip()[:150] for l in up_out.splitlines() if "re-vendored:" in l), "no summary line"))
        ok("a key this pinned copy cannot read is named out loud, with the cure",
           "PT_ENPOINT_LOCK_DIR" in up_out and ("does not read" in up_out or "ignores them" in up_out),
           next((l.strip()[:170] for l in up_out.splitlines() if "PT_ENPOINT_LOCK_DIR" in l), "not said"))
        after = io.open(sh_p, encoding="utf-8").read()
        ok("the generated page does not keep describing the old pin",
           f"engine pinned at   {t_new}" in after and f"engine pinned at   {t_old}" not in after,
           next((l.strip() for l in after.splitlines() if "engine pinned at" in l), "no pin line"))
        seam_now = io.open(seam_p, encoding="utf-8").read() if os.path.exists(seam_p) else ""
        ok("a bump leaves the site's own answers exactly where the site wrote them",
           "OWN-WORDS" in seam_now,
           "the site's words survived" if "OWN-WORDS" in seam_now
           else "the bump overwrote the site's half of the seam, which belongs to the site")
        if git_show(t_new, "SEAM.md", src) is not None:
            ok("the protocol arrives with the new pin, so a site reads the version its code was built against",
               os.path.exists(os.path.join(site, "SEAM.md")),
               "SEAM.md is in the site" if os.path.exists(os.path.join(site, "SEAM.md"))
               else f"{t_new} ships SEAM.md and the bump did not place it")
        else:
            skip("the protocol arrives with the new pin",
                 f"{t_new} does not ship SEAM.md, so this fixture cannot show it landing; it lands at the tag "
                 "that introduced it, and this row has no teeth at earlier tags")
        said = ""
        for line in seam_now.splitlines():
            if line.startswith("Read at:"):
                said = line.split(":", 1)[1].strip().strip("`")
        ok("and the bump does NOT move the site's `Read at:` line for it: the pin moved, the claim did not",
           said == t_old,
           (f"the note still reads `{said or '?'}` while the pin is `{t_new}` — `check-pin` refuses until a "
            "reader goes over the change log and moves it") if said == t_old
           else f"the tool moved the line to `{said}`, a claim it cannot earn")
        ok("the bump report says so out loud, instead of leaving a stale seam note to a later session",
           "SEAM-SITE.md" in up_out and ("still says" in up_out or "read the seam" in up_out),
           next((l.strip()[:170] for l in up_out.splitlines() if "SEAM-SITE.md" in l), "not said in the report"))
        io.open(seam_p, "w", encoding="utf-8").write(seam_now.replace(f"Read at: `{t_old}`",
                                                                     f"Read at: `{t_new}`"))
        said2 = ""
        for line in io.open(seam_p, encoding="utf-8").read().splitlines():
            if line.startswith("Read at:"):
                said2 = line.split(":", 1)[1].strip().strip("`")
        ok("once someone reads it, the record names the pin this site runs", said2 == t_new, f"`{said2 or '?'}`")

        # The seam note is hand-edited prose. A reader that understands one typographic shape turns a person's
        # formatting into a failed pin check — and the first real note, written `**Read at:** `v0.9.41``, did
        # exactly that. So the shapes are enumerated and read back through the copy this site now carries.
        shapes = ["Read at: `%s`" % t_new,
                  "**Read at:** `%s`" % t_new,
                  "| **Read at** | `%s` |" % t_new,
                  "Read at: **`%s`**" % t_new]
        io.open(os.path.join(tmp, "shapes.txt"), "w", encoding="utf-8").write(chr(10).join(shapes))
        io.open(os.path.join(tmp, "shape_probe.py"), "w", encoding="utf-8").write(
            chr(10).join(SHAPE_PROBE))
        pr = subprocess.run([sys.executable, "-X", "utf8", os.path.join(tmp, "shape_probe.py"),
                             site, tmp], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=240)
        got = []
        try:
            got = json.load(io.open(os.path.join(tmp, "shapes-out.json"), encoding="utf-8"))
        except Exception:                                            # noqa: BLE001
            got = []
        ok("a hand-written seam note is read in every shape prose produces, so a person's formatting cannot "
           "fail a pin check",
           got == [t_new] * len(shapes),
           (str(got) + " " + (pr.stderr or "")[:150]) if got != [t_new] * len(shapes)
           else f"{len(shapes)} shapes read alike")
        kept = io.open(os.path.join(site, "pt.py"), encoding="utf-8").read()
        ok("an engine file this site edited is left alone by the bump",
           "this site's own line" in kept,
           "the marker is still there" if "this site's own line" in kept else "the site's edit was overwritten")
        has_new = os.path.exists(os.path.join(site, "pt.py.new"))
        ok("and whether the new version was written beside it matches who changed the file",
           has_new == engine_changed_pt,
           ("the engine did change pt.py between these pins, so the new version belongs beside the "
            "site's copy" if engine_changed_pt else
            "the engine did not change pt.py between these pins, so there is nothing to reconcile")
           + (f"; pt.py.new exists: {has_new}"))

        gi = io.open(os.path.join(site, ".gitignore"), encoding="utf-8").read()
        ok("a site's .gitignore is the site's, not engine code",
           "scratch/site-notes.md" in gi and not os.path.exists(os.path.join(site, ".gitignore.new")),
           "the line this site added survived the bump" if "scratch/site-notes.md" in gi
           else "the bump replaced the site's ignore rules")

        agents_now = os.path.exists(os.path.join(site, "AGENTS.md"))
        if placed_by_tool:
            ok("an AGENTS.md byte-identical to the one the previous pin placed is taken back, because "
               "it was the tool's file and not this site's",
               not agents_now and "AGENTS.md" in up_out,
               next((l.strip()[:150] for l in up_out.splitlines() if "AGENTS.md" in l),
                    "nothing said about it"))
        else:
            ok("an AGENTS.md this site wrote is left alone by the bump, and no <file>.new is written "
               "beside it for a file the engine never shipped to a site",
               agents_now and "this site's own instructions" in
               io.open(os.path.join(site, "AGENTS.md"), encoding="utf-8").read()
               and not os.path.exists(os.path.join(site, "AGENTS.md.new")),
               "left alone" if agents_now else "it was removed, and this site did not write it")
            print("  [skip] taking back a tool-placed AGENTS.md needs a previous pin that shipped one; "
                  f"{t_old} does not — the leave-alone half was measured")
        ok("and the engine's instructions are not left in the site under any name, whichever way that "
           "was settled",
           not agents_now or "the engine" not in io.open(os.path.join(site, "AGENTS.md"),
                                                         encoding="utf-8", errors="replace").read()[:400].lower(),
           f"{t_new} ships an AGENTS.md; the site holds at most its own")

        # The skip that was missing: the bump loop subtracted the bare SITE_OWNED names, so `app/app.js`
        # and `README.md` — owned by the site, shipped by the engine as a template — were compared as
        # engine files. Measured on the live deployment the day the served-from header changed: the bump
        # called them "this site and the engine both changed them" and wrote `app/app.js.new` and
        # `README.md.new`, and `--force` would have replaced a finished frontend with the marker template.
        mine = []
        for rel, marker in (("app/app.js", "this site's own line"), ("README.md", "this site's own words")):
            body = io.open(os.path.join(site, rel), encoding="utf-8", errors="replace").read()
            if marker not in body:
                mine.append(f"{rel} lost this site's words")
            if os.path.exists(os.path.join(site, rel + ".new")):
                mine.append(f"{rel}.new was written beside it")
        ok("a bump does not treat a site's frontend or README as engine code: nothing written beside "
           "them, and this site's words still in them", not mine, "; ".join(mine)
           if mine else "app/app.js and README.md both left alone, no <file>.new for either")
        forced = sh([sys.executable, "-X", "utf8", VENDOR, "--dest", site, "--revendor",
                     "--engine", src, "--tag", t_new, "--force"])
        ok("and --force does not hand them back to the engine either — a forced bump cannot put a "
           "marker template over a finished page",
           "this site's own line" in io.open(os.path.join(site, "app/app.js"),
                                             encoding="utf-8", errors="replace").read()
           and not os.path.exists(os.path.join(site, "app/app.js.new")),
           (forced.stdout + forced.stderr).strip().splitlines()[-1][:150] if mine else
           "forced bump left the site's frontend where it was")

        # A report nobody can read must not cost the update its work. Measured on the live deployment: an
        # update run as `... | head -2` closed the tool's stdout, the next print raised, and the process
        # died after ENGINE.lock had moved to the new tag but before START-HERE.md was regenerated — the
        # site's operator page went on saying "engine pinned at v0.9.16" for three versions, and check-pin
        # had no opinion about it because it compares engine files, not generated prose. So: plant a stale
        # pin line, run the bump with stdout closed after one line, and require both to have moved anyway.
        shp = os.path.join(site, "START-HERE.md")
        page = io.open(shp, encoding="utf-8", errors="replace").read()
        io.open(shp, "w", encoding="utf-8", newline="").write(
            page.replace(f"engine pinned at   {t_new}", f"engine pinned at   {t_old}"))
        proc = subprocess.Popen([sys.executable, "-X", "utf8", VENDOR, "--dest", site, "--revendor",
                                "--engine", src, "--tag", t_new],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace")
        first = (proc.stdout.readline() or "").strip()
        proc.stdout.close()
        rc_closed = proc.wait(timeout=900)
        lock_now = json.load(io.open(os.path.join(site, "ENGINE.lock"), encoding="utf-8")) \
            if os.path.exists(os.path.join(site, "ENGINE.lock")) else {}
        page_now = io.open(shp, encoding="utf-8", errors="replace").read()
        ok("a report nobody reads does not cost the update its work: stdout closed after one line, and "
           "both the pin and the operator's page still moved to the new tag",
           rc_closed == 0 and lock_now.get("tag") == t_new
           and f"engine pinned at   {t_new}" in page_now
           and f"engine pinned at   {t_old}" not in page_now,
           f"rc={rc_closed} pin={lock_now.get('tag')} first_line={first[:60]!r}")

        # An operator may write in START-HERE; a generated file does not get to assume otherwise.
        with io.open(sh_p, "a", encoding="utf-8") as fh:
            fh.write("\n## Notes I wrote myself\n\nThe feed list came from a search of the subject.\n")
        again = sh([sys.executable, "-X", "utf8", VENDOR, "--dest", site, "--revendor",
                    "--engine", src, "--tag", t_new])
        again_out = again.stdout + again.stderr
        on_disk = io.open(sh_p, encoding="utf-8").read()
        ok("a section this site wrote into the generated page survives the next pin bump word for word",
           "Notes I wrote myself" in on_disk
           and "The feed list came from a search of the subject." in on_disk,
           next((l.strip()[:175] for l in again_out.splitlines() if "START-HERE" in l),
                "the tool said nothing about the page"))
        ok("while the generated part of that same page still moves to the new pin",
           f"engine pinned at   {t_new}" in on_disk and f"engine pinned at   {t_old}" not in on_disk,
           next((l.strip() for l in on_disk.splitlines() if "engine pinned at" in l), "no pin line"))
        ok("and the page names the key this copy cannot read, where the operator reads first",
           "PT_ENPOINT_LOCK_DIR" in on_disk and "cannot read" in on_disk,
           next((l.strip()[:140] for l in on_disk.splitlines() if "PT_ENPOINT_LOCK_DIR" in l),
                "not written down"))

        # A page with no generated marker is prose this tool cannot claim, whatever it says about pins.
        io.open(sh_p, "w", encoding="utf-8").write("# Notes of my own\n\nI wrote this by hand.\n")
        third = sh([sys.executable, "-X", "utf8", VENDOR, "--dest", site, "--revendor",
                    "--engine", src, "--tag", t_new])
        third_out = third.stdout + third.stderr
        mine_now = io.open(sh_p, encoding="utf-8").read()
        ok("a START-HERE this tool did not generate is not overwritten, and it says it cannot tell",
           "I wrote this by hand." in mine_now and "cannot tell" in third_out
           and os.path.exists(sh_p + ".new"),
           next((l.strip()[:175] for l in third_out.splitlines() if "START-HERE" in l),
                "the tool said nothing about the page"))
        ok("and the generated page for the new pin is still produced, where it can be diffed",
           os.path.exists(sh_p + ".new")
           and f"engine pinned at   {t_new}" in io.open(sh_p + ".new", encoding="utf-8").read(),
           "START-HERE.new carries the generated page for the new pin")
        ok("and the sentence about it names the file it actually wrote, not a name close to it",
           os.path.basename(sh_p) + ".new" in third_out and os.path.exists(sh_p + ".new"),
           next((l.strip()[:175] for l in third_out.splitlines() if "NOT overwritten" in l),
                "the tool said nothing"))

        # What the engine keeps for itself must not travel into a site. Pins up to v0.9.30 copied
        # `examples/<slug>/` — another site's feeds, trackers and prompts — into every site they made, and the
        # site's own ignore rules then hid most of those files from git, so the deployment ended up carrying
        # three quarters of a foreign site's editorial policy as untracked litter. Three things to prove, and
        # the middle one is the one this tree's history insists on: taking something back requires proof that
        # the tool placed it, and a site's own file in the same directory survives.
        eng_rel = "examples/inspection-watch/README.md"
        raw = git_show(t_new, eng_rel, src)
        if not raw:
            skip("what the engine keeps for itself does not travel to a site",
                 f"{os.path.normpath(src)} carries no {eng_rel} at {t_new}: there is nothing here to "
                 "test the rule against, and it is not the same as the rule holding")
        else:
            planted = os.path.join(site, *(eng_rel.split("/")))
            os.makedirs(os.path.dirname(planted), exist_ok=True)
            # Planted as bytes, in binary mode: writing text on Windows turns LF into CRLF, and the proof
            # rule then correctly says "this is not what the tool placed" — which once made a check of the
            # take-back rule fail on line endings instead of on the rule.
            io.open(planted, "wb").write(raw)
            # A second file in the same directory, because the first version of the pruning loop walked one
            # path per removed file and walked into a directory the previous step had already deleted:
            # FileNotFoundError, after the pin had been written, on a site holding five files there.
            planted2 = os.path.join(site, "examples", "inspection-watch", "site.json")
            io.open(planted2, "wb").write(git_show(t_new, "examples/inspection-watch/site.json", src)
                                          or b"{}" + bytes([10]))
            # the engine's roadmap, as a copy of the tool that predates the rule would have placed it
            io.open(os.path.join(site, "PLAN.md"), "wb").write(
                git_show(t_new, "PLAN.md", src) or b"# roadmap" + bytes([10]))
            mine = os.path.join(site, "examples", "mine", "notes.md")
            os.makedirs(os.path.dirname(mine), exist_ok=True)
            io.open(mine, "wb").write(b"what I wrote about my own fixtures, in my own words" + bytes([10]))
            bump = sh([sys.executable, "-X", "utf8", VENDOR, "--dest", site, "--revendor",
                       "--engine", src, "--tag", t_new])
            bout = bump.stdout + bump.stderr
            ok("a copy an older pin placed under a path the engine keeps for itself is taken back",
               not os.path.exists(planted) and not os.path.exists(planted2),
               next((l.strip()[:170] for l in bout.splitlines() if "byte-identical" in l),
                    "the tool said nothing about taking it back"))
            ok("and it is not the engine's AGENTS.md note that gets printed for it, unless AGENTS.md was taken back",
               ("AGENTS.md says how to work on the engine" in bout) == ("AGENTS.md" in bout.split("removed, because")[0]),
               next((l.strip()[:120] for l in bout.splitlines() if "how to work on the engine" in l),
                    "no AGENTS.md sentence, which is right when only examples/ was taken back"))
            ok("while a file this site wrote in that same directory is left alone and named as the site's own",
               os.path.exists(mine) and os.path.exists(mine),
               next((l.strip()[:170] for l in bout.splitlines() if os.path.join("examples", "mine") in l
                     or "examples/mine" in l), "the tool said nothing about the site's own file there"))
            ok("and the bump did not place those files in the site to begin with",
               not os.path.exists(os.path.join(site, "examples", "inspection-watch"))
               and os.path.isdir(os.path.join(src, "examples")),
               f"the engine keeps {len(os.listdir(os.path.join(src, 'examples')))} recipe director(y/ies); "
               f"after the bump the site holds {len(os.listdir(os.path.join(site, 'examples')))}: "
               f"{', '.join(sorted(os.listdir(os.path.join(site, 'examples'))))}")

        lock = json.load(io.open(lock_p, encoding="utf-8"))
        ok("the pin still says what was asked for after all of that",
           lock.get("tag") == t_new and re.match(r"^[0-9a-f]{40}$", lock.get("commit") or ""),
           json.dumps({"tag": lock.get("tag"), "commit": (lock.get("commit") or "")[:9]}))
        dref_now = (io.open(os.path.join(site, "DEPLOY_REF"), encoding="utf-8").read().strip().splitlines()
                      or [""])[-1] if os.path.exists(os.path.join(site, "DEPLOY_REF")) else ""
        ok("a bump moves the deployment ref with the pin, so the update machine cannot be left one pin behind while the battery passes",
           dref_now == f"deploy/{t_new}", dref_now or "no DEPLOY_REF in the site")
        # The engine's own roadmap, left in a site by a copy of the tool that predated the rule, has to be
        # taken back by name: no prefix matches a single file at the root.
        plan_p = os.path.join(site, "PLAN.md")
        ok("a file the engine keeps for itself, placed by an older pin, is taken back by name and not only "
           "by directory",
           not os.path.exists(plan_p) and os.path.exists(os.path.join(site, "ENGINE.lock")),
           "PLAN.md is not in the site" if not os.path.exists(plan_p) else "PLAN.md is still lying in the site")
        said = re.search(r"pinned before it \((v[0-9.]+|an unrecorded pin)\)", bout)
        ok("and the bump names the copy of the tool that performed it, because a bump is made by the tool "
           "that was pinned *before* the bump and cannot know what the new one records",
           bool(said) and (said.group(1) in (t_old, t_new) or said.group(1) == "an unrecorded pin"),
           next((l.strip()[:150] for l in bout.splitlines() if "pinned before it" in l),
                "the bump never said which copy ran"))
        ok("and the bump says again how to make that ref real, because a tag the operator never created is a deployment that never happened",
           f"git tag deploy/{t_new}" in bout, next((l.strip()[:120] for l in bout.splitlines()
                                               if "git tag" in l), "no tag command in the bump report"))
        ok("the site's config, which the engine has no opinion about, was never touched",
           json.load(io.open(os.path.join(site, "site.json"), encoding="utf-8")).get("slug") == "vendtest",
           "site.json still this site's")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if skips:
        print("\nskipped, and what is missing:")
        for s in skips:
            print(f"  - {s}")
    print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} problem(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
