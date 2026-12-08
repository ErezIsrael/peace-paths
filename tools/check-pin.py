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
    """Where the pinned commit can be had from: named first, then the engine this site lives in,
    then a papertrail checkout beside it. The middle case is a site under the engine's own `sites/`.
    """
    named = (os.environ.get("PT_ENGINE_CHECKOUT") or "").strip() or None
    try:
        vend = load_vendor()
        got, whence = vend.engine_checkout(ROOT, named)
        if got:
            return got, whence
    except Exception:
        pass                      # the helper ships beside this check; fall back to the short list
    cands = []
    if named:
        cands.append((os.path.abspath(named), "$PT_ENGINE_CHECKOUT"))
    cands.append((os.path.join(os.path.dirname(ROOT), "papertrail"), "a papertrail checkout beside this one"))
    for path, whence in cands:
        if os.path.exists(os.path.join(path, "ai-analyze-prod.py")) and \
           os.path.isdir(os.path.join(path, ".git")):
            return path, whence
    return None, None


def finish():
    """The one exit. An early return that prints "PASS" unconditionally would hide a failure found
    earlier in the run, and the nested-site rows below can fail while the pin row is skipped."""
    print(f"\n{'PASS: 0 problem(s)' if not fails else 'FAIL: ' + str(len(fails)) + ' problem(s)'}")
    return 0 if not fails else 1


def seam_rows(vend, tag=""):
    """The seam between an engine and a site has to be gone over, not assumed.

    `SEAM.md` is the engine's protocol and travels with the pin, so a site reads the version its own code was
    built against. `SEAM-SITE.md` is the site's answer — what it relies on, what it has asked for — and its
    `Read at:` line is the record that anyone read the protocol at *this* pin. A pin bump changes the protocol
    underneath a site; nothing else makes that visible, so this row is what stops a bump from being a silent
    update. Measured reason: a header rename, a payload field and a switch shipped across four tags in one week,
    and each one asked the site to look at something.
    """
    if not os.path.exists(os.path.join(ROOT, "ENGINE.lock")):
        # The engine's own half. Losing the protocol file is easy — it is prose, and prose is not imported.
        p = os.path.join(ROOT, "SEAM.md")
        ok("the engine carries its side of the seam, and the copy that ships with a pin is real",
           os.path.exists(p), os.path.relpath(p, ROOT) if os.path.exists(p)
           else "SEAM.md is missing: sites would receive a pin with no protocol to read")
        if os.path.exists(p):
            text = io.open(p, encoding="utf-8", errors="replace").read()
            need = ["Surfaces that must not move silently", "Change log", "Asks", "On load"]
            ok("and it says the things a site needs from it: how to read on load, what may not move silently, "
               "the change log, and how a request crosses",
               all(n.lower() in text.lower() for n in need),
               ", ".join(n for n in need if n.lower() not in text.lower()) or "all four sections present")
            newest = ""
            try:
                g = subprocess.run(["git", "-C", ROOT, "tag", "--sort=-v:refname"], capture_output=True,
                                   text=True, encoding="utf-8", errors="replace", timeout=60)
                newest = next((l.strip() for l in (g.stdout or "").splitlines()
                               if l.strip().startswith("v")), "")
            except Exception:                                          # noqa: BLE001
                newest = ""
            if newest:
                ok(f"the newest engine release ({newest}) has a row in that change log, so a site bumping to it "
                   "is told what to re-check",
                   newest in text,
                   "the release has no row: the bump arrives with nothing saying what changed for a site. "
                   "Write the row in the same commit as the change, not afterwards"
                   if newest not in text else "named in the table")
        return

    if not os.path.exists(os.path.join(ROOT, "SEAM.md")):
        skip("this site read the engine's protocol at the pin it runs",
             "this pin ships no SEAM.md, so there was no protocol to read: the file arrives with the copy, "
             "so bump to a pin that carries it and this row gets teeth")
        return
    p = os.path.join(ROOT, vend.SEAM_SITE)
    if not os.path.exists(p):
        ok("this site carries its own half of the seam", False,
           f"{vend.SEAM_SITE} is missing. `python tools/papertrail-vendor.py --dest . --revendor --tag {tag}` "
           "writes the questions; answering them is this site's job, not the engine's")
        return
    said = vend.read_seam_pin(ROOT)
    ok(f"this site says it read the engine's protocol at the pin it runs — the protocol arrives with the copy, "
       f"so a bump changes it underneath",
       bool(tag) and said == tag,
       f"{vend.SEAM_SITE} reads `{said or '?'}`, ENGINE.lock runs `{tag or '?'}`"
       + ("" if said == tag else " — read SEAM.md's change log for anything it says *a site must*, then move "
                                 "that line and add a bump-diary line"))
    seam_txt = io.open(p, encoding="utf-8", errors="replace").read()
    open_q = seam_txt.count("TBD —")
    ok("and the site's half is answered, not left as the questions the tool wrote",
       open_q == 0,
       f"{open_q} question(s) still open in {vend.SEAM_SITE}: what this site relies on, and what it asks the "
       "engine for, are the two things the engine cannot know about itself" if open_q else "answered")
    ref_line = ""
    for line in io.open(p, encoding="utf-8", errors="replace"):
        if "Deploy ref" in line:
            ref_line = line
            break
    want = vend.read_deploy_ref(ROOT) or ""
    ok("and the seam note agrees with the ref this site's update machine stands on",
       bool(want) and want in ref_line,
       f"DEPLOY_REF says `{want or '?'}`, the seam note says "
       f"`{(ref_line.split('`')[1] if '`' in ref_line else '?')}`")


def nested_site_rows():
    """Measure a pinned site that lives *inside* this checkout — `sites/<slug>`, which is where `pt new`
    puts a site and where the example site lives.

    Such a site cannot find its engine by looking for a sibling directory called `papertrail`; the engine is
    an ancestor. Measured by running that site's own check-pin: if the walk-up rule regresses, the spawned
    check has nothing to compare against, prints a skip instead of a comparison, and this row fails.
    """
    if os.path.exists(os.path.join(ROOT, "ENGINE.lock")):
        return                      # only the engine tree asks; a site's copy would recurse
    sites_dir = os.path.join(ROOT, "sites")
    nested = []
    if os.path.isdir(sites_dir):
        for slug in sorted(os.listdir(sites_dir)):
            sdir = os.path.join(sites_dir, slug)
            if os.path.exists(os.path.join(sdir, "ENGINE.lock")) and \
                    os.path.exists(os.path.join(sdir, "tools", "check-pin.py")):
                nested.append((slug, sdir))
    if not nested:
        skip("a pinned site inside this checkout finds its engine by walking up",
             f"nothing under {os.path.normpath(sites_dir)} carries an ENGINE.lock — a fresh clone has no "
             "site here yet, so this row has nothing to measure; `pt new <slug>` gives it something")
        return
    for slug, sdir in nested:
        try:
            r = subprocess.run([sys.executable, "-X", "utf8", os.path.join(sdir, "tools", "check-pin.py")],
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               cwd=sdir, timeout=900)
        except Exception as e:
            ok(f"the nested site {slug} could even be asked", False, str(e)[:150])
            continue
        out = (r.stdout or "") + (r.stderr or "")
        ok(f"a pinned site living inside this checkout ({slug}) finds its engine by walking up, and its "
           "pin guards clean",
           r.returncode == 0 and "lives inside" in out,
           next((l.strip()[:175] for l in out.splitlines() if "compared against" in l), out[:175]))


def _git(*a, cwd=ROOT):
    try:
        p = subprocess.run(["git"] + list(a), cwd=cwd, capture_output=True, text=True, timeout=60)
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except (OSError, subprocess.SubprocessError) as e:
        return 2, "", str(e)


def deploy_rows(vend):
    """Which commit the machine that runs this site stands on, and whether it can get there.

    A branch tip is not a deployment. The deployment repository spent a day running an engine one pin behind
    the one its own working tree recorded, because the bump was committed locally and never pushed, and both
    batteries were green — each on its own tree, neither of them wrong about the tree it was reading. So a
    site names a tag (`DEPLOY_REF`), the update unit checks that tag out instead of pulling a branch, and
    this is where the arrangement is guarded: the tag exists, it carries this pin, it is on the remote the
    server reads, and this checkout holds nothing the remote has never seen.
    """
    want = ""
    lock_p = os.path.join(ROOT, "ENGINE.lock")
    if os.path.exists(lock_p):
        try:
            want = json.load(io.open(lock_p, encoding="utf-8")).get("tag") or ""
        except (OSError, ValueError):
            want = ""
    ref = vend.read_deploy_ref(ROOT)
    if ref is None:
        skip("this site names the ref its deployment machine stands on",
             "no DEPLOY_REF here. The engine has no deployment of its own; a site gets this file with its pin.")
        return
    ok("this site names the ref its update machine checks out, instead of following a branch tip",
       bool(ref), repr(ref))
    if not ref:
        ok("that file states one ref", False, "DEPLOY_REF holds comments and no ref line")
        return
    rc, sha, err = _git("rev-parse", "-q", "--verify", f"refs/tags/{ref}")
    ok(f"the ref {ref} exists in this repository as a tag", rc == 0 and bool(sha),
       sha[:9] if sha else (err or f"run: git tag {ref} && git push origin {ref}"))
    if not sha:
        return
    rc, locktxt, err = _git("show", f"{ref}:ENGINE.lock")
    pin_tag = ""
    try:
        pin_tag = json.loads(locktxt).get("tag") or ""
    except ValueError:
        pass
    ok("the commit that ref names carries the same engine pin this checkout records",
       bool(pin_tag) and (not want or pin_tag == want),
       f"{ref} pins {pin_tag or 'nothing readable'}" + (f", this checkout pins {want}" if want else ""))
    rc, remotes, _ = _git("remote")
    if not remotes:
        skip("and the remote the update machine reads has that tag",
             "this repository has no remote, so nothing is being deployed from it yet")
        return
    rc, ls, err = _git("ls-remote", "--tags", "origin", ref)
    ok("and the remote the update machine reads has that tag", rc == 0 and bool(ls),
       "on origin" if ls else (err or f"run: git push origin {ref}"))
    rc, branch, _ = _git("rev-parse", "--abbrev-ref", "HEAD")
    if branch in ("HEAD", ""):
        skip("and nothing here is ahead of the remote", f"HEAD is detached at {ref or '?'}: by design on the "
             f"update machine, but on a working machine it means the bump was never committed")
        return
    rc, up, err = _git("rev-parse", "--abbrev-ref", f"{branch}@{{upstream}}")
    if rc != 0:
        skip("and nothing here is ahead of the remote", f"{branch} has no upstream: git push -u origin {branch}")
        return
    rc, ahead, _ = _git("rev-list", "--count", f"{up}..HEAD")
    ok(f"and nothing on {branch} is ahead of {up}: an update machine can only deploy what was pushed",
       rc == 0 and ahead == "0", f"{ahead} unpushed commit(s)" + (
         " — " + _git("log", "--oneline", f"{up}..HEAD")[1].split(chr(10))[0] if ahead not in ("0", "") else ""))

def main():
    nested_site_rows()
    vend = load_vendor()
    deploy_rows(vend)
    if not os.path.exists(os.path.join(ROOT, "ENGINE.lock")):
        seam_rows(vend)          # the engine's half: its own protocol file and its change log
    lock_p = os.path.join(ROOT, "ENGINE.lock")
    if not os.path.exists(lock_p):
        skip("the pin matches the code beside it",
             f"this tree has no ENGINE.lock, so nothing pins it: it carries its engine as its own code "
             f"(that is the engine checkout itself, or a site adopted before it declared a pin). "
             f"`tools/papertrail-vendor.py --adopt --tag <v>` writes the record this check then guards.")
        return finish()

    try:
        lock = json.load(io.open(lock_p, encoding="utf-8"))
    except (OSError, ValueError) as e:
        ok("ENGINE.lock is readable", False, str(e))
        return finish()

    tag, commit = lock.get("tag") or "", lock.get("commit") or ""
    seam_rows(vend, tag)
    ok("the pin names both a tag and the exact commit it was taken at",
       bool(tag) and len(commit) == 40, json.dumps({"tag": tag, "commit": commit[:9]}))
    src, whence = engine_source()
    if not src:
        skip("the pinned version is compared byte for byte",
             f"no engine checkout to compare against: looked at $PT_ENGINE_CHECKOUT, the engine this site "
             f"lives inside, and 'papertrail' beside {os.path.normpath(ROOT)}. Set PT_ENGINE_CHECKOUT and "
             f"this check runs; the pin currently claims {tag or '?'} ({commit[:9] or '?'})")
        return finish()

    tmp = tempfile.mkdtemp(prefix="check-pin-")
    try:
        have = subprocess.run(["git", "-C", src, "cat-file", "-e", f"{commit}^{{commit}}"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        if have.returncode != 0:
            skip("the pinned version is compared byte for byte",
                 f"the engine checkout at {os.path.normpath(src)} ({whence}) does not contain commit "
                 f"{commit[:9]} — fetch there, and this check compares against it")
            return finish()
        with subprocess.Popen(["git", "-C", src, "archive", commit], stdout=subprocess.PIPE) as p:
            subprocess.run(["tar", "-x"], cwd=tmp, stdin=p.stdout, check=True)
        vend = load_vendor()
        tree_files = sorted(rel for rel in vend._walk_files(tmp) if not vend.is_engine_only(rel))
        # The other half of the same rule. `examples/<slug>/` is the engine's documentation about a *different*
        # site, and pins up to v0.9.30 copied it into every site: the deployment ended up holding another
        # subject's feeds, trackers and prompts, most of them invisible to its own git. So a site must not
        # merely match what the pin placed — it must not be holding what a pin no longer places.
        stranded = [rel for rel in vend._walk_site(ROOT) if vend.is_engine_only(rel)]
        ok("and what the engine keeps for itself is not lying around in this site",
           not stranded,
           ("these came from a pin older than v0.9.31: " + ", ".join(sorted(stranded)[:4])
            + (" …" if len(stranded) > 4 else "")) if stranded else "no engine-only path here")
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

    return finish()


if __name__ == "__main__":
    sys.exit(main())
