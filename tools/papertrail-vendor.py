#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""papertrail-vendor.py — make a site repository out of an engine at a pinned version.

Why this exists: the rule says an engine reaches a deployment as a **pinned copy at a tag**, never as
something fetched at runtime, and no command did that. The second site was therefore scaffolded by copying
the deployment's finished `app/` — which is how a page about nuclear inspections ended up naming Peace
Paths in its landmark, its wordmark, its prose, its social card and fourteen strings of Hebrew.

What a site repository is, and how it differs from an engine checkout:

  engine checkout   config is an accident of this machine: site.json, prompts.json, rss-feeds.json,
                    categories.json, vocabulary.json are gitignored, because the engine has no opinions
  site repository   those files ARE the site. Cloning the site repository must give you the site, so they
                    are tracked. Only secrets and runtime state stay out.

The pin is written down rather than remembered: `ENGINE.lock` names the tag, the commit, the date and the
source. A checker can then prove the copy still matches the pin, which is the silent-skew failure the rule
about submodules was written to avoid.
"""
import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from datetime import date

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except (AttributeError, ValueError):
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)          # the tree this tool was run from

# Config that belongs to a SITE and must be tracked in a site repository.
SITE_CONFIG = ("site.json", "categories.json", "rss-feeds.json", "prompts.json", "vocabulary.json",
               "source-profiles.json", "stakeholders.json", "taxonomy.json", "wrangler.toml")
# Runtime state and secrets: out of any repository, site or engine.
NEVER_TRACK = (".env", ".state/", ".locks/", "corpus/", "staging/", "public/", "app/data.json",
               "app/health.json", "app/solutions.json", "__pycache__/")

COPY_NOTES = []   # reserved: what the vendor step changed in the engine's own files, if it ever does


def run(argv, cwd=None, capture=True, binary=False):
    # binary=True for anything whose stdout is bytes: `git archive` output is a tar, and decoding it as
    # text mangles every non-ASCII byte in the tree.
    if binary:
        return subprocess.run(argv, cwd=cwd, capture_output=capture)
    return subprocess.run(argv, cwd=cwd, capture_output=capture, text=True, encoding="utf-8",
                          errors="replace")


def is_engine(dirpath):
    """A tree that authors the engine, as distinct from a site that holds a copy of it.

    A pinned site carries the same three files as the engine — the pipeline, `pt.py`, the Functions — so
    shape alone cannot tell them apart, and getting this wrong makes a site overwrite itself from its own
    copy. The discriminator is the pin: a tree with `ENGINE.lock` has declared that its engine is a copy
    taken from somewhere else.
    """
    if os.path.exists(os.path.join(dirpath, "ENGINE.lock")):
        return False
    return (os.path.exists(os.path.join(dirpath, "ai-analyze-prod.py"))
            and os.path.exists(os.path.join(dirpath, "pt.py"))
            and os.path.isdir(os.path.join(dirpath, "functions")))


def engine_candidates(start, named=None):
    """Every engine checkout the discovery rule would consider, in the order it prefers them.

    Two layouts exist and both have to work without the operator typing a path: a site repository beside
    the engine (`projects/peace-paths` next to `projects/papertrail`), and a site *inside* the engine
    checkout (`sites/<slug>` under it - which is where `pt new` puts a site, and where the example site
    lives). Walking up from the site finds the second; the sibling lookup finds the first. A directory
    that is itself the engine is answered by the engine - and a directory carrying `ENGINE.lock` is a
    pinned copy, not an engine, so a site never answers for itself.

    This is a list rather than a `return` inside the lookup because a failure has to be able to name the
    *other* checkout the operator probably meant: a tag that does not exist where it was looked for is
    usually a tag that exists one directory over.
    """
    if named:
        return [(os.path.abspath(named), "$PT_ENGINE_CHECKOUT / --engine")]
    s = os.path.abspath(start)
    out = []
    if is_engine(s):
        out.append((s, "this checkout, which authors the engine"))
    seen, cur = set(), s
    while True:
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
        if cur in seen:
            continue
        seen.add(cur)
        if is_engine(cur):
            out.append((cur, f"the engine checkout this site lives inside ({os.path.relpath(cur, s)} up)"))
            break
    sibling = os.path.join(os.path.dirname(s), "papertrail")
    if is_engine(sibling):
        out.append((sibling, "a papertrail checkout beside this one"))
    return out


def engine_checkout(start, named=None):
    """The one this rule prefers: the first candidate, or (None, None) when there is none."""
    cands = engine_candidates(start, named)
    return cands[0] if cands else (None, None)


def export_to_temp():
    """This tool may be run from a deployment repository, which is not an engine tree: export first."""
    exporter = os.path.join(ROOT, "tools", "papertrail-export.py")
    tmp = tempfile.mkdtemp(prefix="papertrail-engine-")
    if os.path.exists(exporter):
        r = run([sys.executable, exporter, "--dest", tmp])
        if r.returncode != 0:
            sys.exit("❌ the engine export failed, so there is no engine tree to vendor:\n"
                     + (r.stdout + r.stderr)[-1500:])
        print(f"engine tree exported from this deployment repository -> {tmp}")
        return tmp, None
    sys.exit(f"❌ {ROOT} is neither an engine checkout nor a deployment repository with an export tool")


def engine_tree(args):
    """Where the engine files come from, and what version they are."""
    src, _whence = engine_checkout(ROOT, args.engine)
    if src is None:
        tmp, _ = export_to_temp()
        return tmp, "the tree exported from this checkout, at its current contents"
    if not is_engine(src):
        sys.exit(f"❌ {src} is not an engine checkout (needs ai-analyze-prod.py, pt.py, functions/)")
    tag = args.tag
    ref = None
    if tag:
        ref = tag
    else:
        # Default to the newest tag that looks like a version, not to a moving branch: a pinned copy of
        # "latest main" is not pinned.
        r = run(["git", "tag", "--sort=-v:refname"], cwd=src)
        cands = [t.strip() for t in (r.stdout or "").splitlines() if re.match(r"^v?\d", t.strip())]
        if not cands:
            sys.exit(f"❌ {src} has no version tags; name one with --tag, or tag the engine first")
        ref = cands[0]
    # The commit in ENGINE.lock has to be the commit this tree was copied at, not the commit this checkout
    # happens to be standing on. Measured: a site pinned at v0.9.1 recorded HEAD's commit, and `--revendor`
    # then diffed the site's files against a tree it had never held — four untouched files were reported
    # as "left because this site edited them", each with a .new beside it, and the real question (did the
    # engine change this file?) was answered from the wrong pair of trees.
    head = run(["git", "rev-parse", "--verify", f"{ref}^{{commit}}"], cwd=src)
    if head.returncode != 0:
        # Measured on the deployment, bumping it from a copy of this tool older than the discovery rule:
        # "v0.9.26 does not resolve to a commit in <the site>" told me the pin was wrong somewhere, but not
        # that the tag lives in the repository one directory over. A dead end that names the way out is a
        # different tool than a dead end.
        near = (run(["git", "tag", "--sort=-v:refname"], cwd=src).stdout or "").split()[:6]
        hint = "\n   tags this checkout carries: " + (", ".join(near) if near else "none")
        for cand, whence in engine_candidates(ROOT):
            if os.path.abspath(cand) == os.path.abspath(src):
                continue
            if run(["git", "rev-parse", "--verify", f"{ref}^{{commit}}"], cwd=cand).returncode == 0:
                hint += (f"\n   {ref} is a tag in {cand} ({whence}) - name it for this run:\n"
                         f'     --engine "{cand}"')
                break
        sys.exit(f"❌ {ref} does not resolve to a commit in {src}: the pin would record something other "
                 "than the tree it copied" + hint)
    remote = run(["git", "remote", "get-url", "origin"], cwd=src)
    out = os.path.join(tempfile.mkdtemp(prefix="papertrail-vendor-"))
    r = run(["git", "archive", "--format=tar", ref], cwd=src, binary=True)
    if r.returncode != 0:
        sys.exit(f"❌ `git archive {ref}` failed in {src}:\n{(r.stderr or b'').decode('utf-8', 'replace')[-600:]}")
    tar_tmp = os.path.join(out, "_tree.tar")
    io.open(tar_tmp, "wb").write(r.stdout)
    with tarfile.open(tar_tmp, "r") as tf:
        tf.extractall(out, filter="data")
    os.remove(tar_tmp)
    print(f"engine taken from {src} at {ref}")
    return out, {
        "source": (remote.stdout or "").strip() or f"local checkout: {src}",
        "tag": ref,
        "commit": (head.stdout or "").strip(),
        "vendored": date.today().isoformat(),
        "note": "a pinned copy, not a dependency fetched at run time; update it by bumping the tag and "
                "re-running the battery",
    }


def site_gitignore():
    """A site repository tracks the site. The engine's own .gitignore hides the config it has no opinion
    about, which in a site repository is the whole site."""
    lines = [
        "# secrets and machine-local settings",
        ".env",
        "",
        "# runtime state: the pipeline's memory, not source",
        "app/data.json",
        "app/health.json",
        "app/solutions.json",
        ".state/",
        ".locks/",
        "corpus/",
        "staging/",
        "build/",
        "",
        "# the deploy tree pt build assembles; it is built from the tracked frontend",
        "public/",
        "sites/*/public/",
        "",
        "__pycache__/",
        "*.pyc",
        ".wrangler/",
        "",
        "# The site's own config IS this repository: site.json, categories.json, rss-feeds.json,",
        "# prompts.json, vocabulary.json, source-profiles.json, stakeholders.json and taxonomy.json are",
        "# tracked here on purpose. The engine's checkout gitignores them because the engine has no",
        "# opinions; a deployment does.",
    ]
    return "\n".join(lines) + "\n"


def unread_for(tree, envp):
    """Which PT_/PP_ keys an .env sets, and which of them the engine files in `tree` have never heard of.

    `tree` is a tree of engine files, not necessarily the site's own: deciding what the *old* pin could
    read needs the old tree, and that is what tells a pin bump from an operator's edit.
    """
    names = set()
    for f in ("ai-analyze-prod.py", "pt.py"):
        try:
            with open(os.path.join(tree, f), encoding="utf-8", errors="replace") as fh:
                names |= set(re.findall(r"\b((?:PT|PP)_[A-Z][A-Z0-9_]{2,})\b", fh.read()))
        except OSError:
            pass
    keys = []
    if os.path.exists(envp):
        for line in io.open(envp, encoding="utf-8", errors="replace"):
            s = line.strip()
            if s and not s.startswith("#") and "=" in s:
                k = s.split("=", 1)[0].strip()
                if k.startswith(("PT_", "PP_")):
                    keys.append(k)
    return sorted(k for k in keys if k not in names), keys


def report_unread(dest, tag, envp=None):
    """Name the keys in this site's .env that the pinned copy has never heard of.

    Bumping a pin is exactly when this matters in both directions: a key the old copy ignored may now
    be read, and a key written by a newer tool may still outrun this copy. Silence here is how two
    queue files and one model happen.
    """
    envp = envp or os.path.join(dest, ".env")
    unread, keys = unread_for(dest, envp)
    if unread:
        print(f"  \u26a0 {len(unread)} key(s) in this site's .env that engine {tag} does not read: "
              + ", ".join(unread) + " \u2014 this copy ignores them. Bump the pin or drop the key.")
    elif keys:
        print(f"  \u2713 every PT_/PP_ key in this site's .env is read by engine {tag}")
    return unread, keys


def _same_bytes(a, b, rel=None):
    """Do these two files carry the same content?

    Line endings are not meaning. An engine tag stores LF; a checkout on Windows may store CRLF, and
    treating that as "the site edited this file" leaves every file behind on every pin bump and buries
    the two the site really did change. Measured while comparing a deployment to the tag it had been
    exporting from: eleven files "differed", and two of them — engine files — differed only in endings.
    So CR is ignored, and any match that needed that is counted and reported, never swallowed.
    """
    try:
        with open(a, "rb") as fa, open(b, "rb") as fb:
            x, y = fa.read(), fb.read()
    except OSError:
        return False
    if x == y:
        return True
    if x.replace(b"\r\n", b"\n") == y.replace(b"\r\n", b"\n"):
        if rel is not None:
            EOL_ONLY.add(rel)
        return True
    return False


EOL_ONLY = set()


def report_eol():
    if EOL_ONLY:
        print(f"  note: {len(EOL_ONLY)} file(s) matched only once line endings were ignored "
              f"({', '.join(sorted(EOL_ONLY)[:4])}{' …' if len(EOL_ONLY) > 4 else ''}). The tag stores "
              "LF and this checkout stores CRLF; `.gitattributes` with `* text=auto eol=lf` ends that "
              "difference, and it is copied in with the engine.")


def _tree_at(src, ref, label):
    """An engine tree as one ref had it, or None if that ref cannot be had."""
    if not src or not ref:
        return None
    if run(["git", "cat-file", "-e", f"{ref}^{{commit}}"], cwd=src).returncode != 0:
        run(["git", "fetch", "--quiet", "--tags"], cwd=src)
    out = tempfile.mkdtemp(prefix=f"papertrail-{label}-")
    r = run(["git", "archive", "--format=tar", ref], cwd=src, binary=True)
    if r.returncode != 0:
        shutil.rmtree(out, ignore_errors=True)
        return None
    tar_tmp = os.path.join(out, "_tree.tar")
    io.open(tar_tmp, "wb").write(r.stdout)
    with tarfile.open(tar_tmp, "r") as tf:
        tf.extractall(out, filter="data")
    os.remove(tar_tmp)
    return out


def _walk_files(root, skip=()):
    out = set()
    for base, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in skip]
        for n in names:
            p = os.path.join(base, n)
            try:
                rel = os.path.relpath(p, root).replace("\\", "/")
            except ValueError:
                # A reserved DOS name (`nul`, `con`, `aux`) can appear as a directory entry when a
                # POSIX-y shell wrote `> nul` instead of `> /dev/null`: os.walk sees it, os.stat answers
                # with a character device and zero inodes, and relpath refuses it. Measured: a whole
                # adoption died on `path is on mount '\\.\nul'`. One odd entry is not a reason to stop
                # reading a tree, so it is named and passed over.
                UNWALKABLE.add(os.path.relpath(base, root).replace("\\", "/") + "/" + n)
                continue
            out.add(rel)
    return out


UNWALKABLE = set()


# Counting what a site holds that the engine does not ship must not count the machinery around the
# files: the git object store, and the runtime state that is gitignored on purpose.
NOT_SOURCE = {".git", "__pycache__", "node_modules", ".state", ".locks", "staging", "corpus",
              "build", "public", "archive"}


def _walk_site(root):
    return _walk_files(root, skip=tuple(NOT_SOURCE))


# The engine ships a .gitignore because an engine checkout needs one. A site's ignore rules are the
# site's own — the vendor tool writes a deliberately different set, covering this site's config, state
# and build output — so an update must not treat that file as engine code, and must not nag about it
# every time the pin moves.
#
# AGENTS.md joins that list for the same reason with a sharper edge. The engine's is instructions for
# working on the engine ("this directory is the engine, it is not a site"), and vendoring copied it into
# a site checkout, where it tells the next agent standing in that directory that the site's own
# deployment is the engine. Instructions are not code: they belong to whoever works in the directory,
# so a site that wants them writes its own.
SITE_OWNED = {".gitignore", "AGENTS.md"}

# The engine ships a marker template under app/; a running site has a finished frontend of its own there
# — its name in its own languages, its fonts, its 404 page, its robots lines. README.md says what *this*
# repository is. So adoption treats those as the site's own and never overwrites them, while still
# requiring every genuine engine file to match the tag it claims to be.
SITE_OWNED_PREFIXES = ("app/",)
# The site's half of the seam between it and the engine. `SEAM.md` is the engine's protocol and is
# vendored like any other engine file, so a site reads the version its own pin shipped. `SEAM-SITE.md` is this
# site's answer — what it relies on, what it has asked the engine for, and the pin it last went over the
# protocol at. The tool may create that file when a site has none; it must never rewrite one it finds, which is
# the same reason `AGENTS.md` never travels: the answer belongs to whoever works in the directory.
SEAM_SITE = "SEAM-SITE.md"
SEAM_READ_AT = "Read at:"
SITE_OWNED_EXTRA = {"README.md", SEAM_SITE}

# The only file a bump may remove from a site, because it is the only one the engine writes that a site
# must never hold. `.gitignore` is deliberately absent: the tool writes a *site-specific* one at creation,
# and a site's own rules that happen to match the engine's are the site's, not the tool's litter.
TAKE_BACK = {"AGENTS.md"}

# Some of what the engine carries is the engine's own, and does not travel into a site. `examples/<slug>/`
# is the editorial recipe of *another* site — its feeds, its trackers, the prompts it was asked in. It is
# documentation the engine keeps so a stranger can see what a site consists of; it is not this site's
# configuration, and vendoring it put one site's editorial files inside another site's tree, where that
# tree's own ignore rules then hid most of them from git (measured: the deployment's pin at v0.9.30 shipped
# five files under `examples/inspection-watch/`, and only the README was tracked, so the site carried three
# quarters of somebody else's editorial policy as untracked litter).
# What the engine keeps for itself, and does not place in a site. `examples/<slug>/` is one site's editorial
# recipe kept as documentation; `docs/history/` and `PLAN.md` are this project's past and its intentions. A
# site has a diary, not a roadmap: shipping these put a roadmap and another subject's feeds into a deployment
# that would have to maintain them.
ENGINE_ONLY_NAMES = {"PLAN.md"}
ENGINE_ONLY_PREFIXES = ("examples/", "docs/history/")


def is_engine_only(rel):
    return rel in ENGINE_ONLY_NAMES or any(rel.startswith(pfx) for pfx in ENGINE_ONLY_PREFIXES)


# Which commit the machine that runs this site should stand on. A branch tip is not a deployment: it is
# wherever the last push happened to land, which means an unfinished commit reaches production as surely as
# a finished one (measured on 2026-12-06: the deployment repository held the v0.9.34 bump locally, the update
# server was still running v0.9.33, and both batteries were green — each on its own tree, neither wrong).
# So a site names a tag, and the update unit checks that tag out instead of pulling a branch.
DEPLOY_REF = "DEPLOY_REF"
NL = chr(10)   # the vendor tool keeps its own newlines; files must not arrive CRLF-mangled



def deploy_ref_name(tag):
    return f"deploy/{tag}"


def write_deploy_ref(dest, pin):
    """Record the deployment ref for this pin, and say how to make it exist.

    The tag itself is the operator's to create — this tool does not commit, and a tag on an uncommitted tree
    would name a state that never existed.
    """
    ref = deploy_ref_name(pin["tag"])
    p = os.path.join(dest, DEPLOY_REF)
    body = (f"# which ref the machine that runs this site checks out, instead of a branch tip.{NL}"
            f"# created with the pin in ENGINE.lock ({pin['tag']}, {pin['commit'][:9]}).{NL}"
            f"# make the tag exist at the commit that carries this pin, then push it:{NL}"
            f"#   git tag {ref} && git push origin {ref}{NL}"
            f"# `tools/check-pin.py` refuses while this names a tag that does not exist, is not pushed,"
            f" or points at a commit carrying a different pin.{NL}"
            f"{ref}{NL}")
    io.open(p, "w", encoding="utf-8").write(body)
    return ref


def seam_site_text(pin):
    """The questions a site has to answer for itself, with the pin it was handed at filled in.

    The tool cannot answer them: it does not know this site's frontend, its KV keys, its sources or its
    editorial judgements. What it can do is hand over the questions and the pin, so a later reader can tell
    whether anyone answered them, and `check-pin` can refuse a site whose answer names a pin it no longer runs.
    """
    ref = deploy_ref_name(pin["tag"])
    return (f"# SEAM-SITE.md — this site\u2019s half of the seam{NL}{NL}"
            f"{SEAM_READ_AT} `{pin['tag']}`{NL}"
            f"**Deploy ref:** `{ref}`{NL}{NL}"
            f"Read `SEAM.md` (the engine\u2019s protocol, the copy your pin shipped) together with this file, on "
            f"load, before touching anything. `tools/check-pin.py` fails while **Read at** names a pin other "
            f"than `ENGINE.lock`: that line is the record that the change log was gone over at this pin, not a "
            f"formality.{NL}{NL}"
            f"## What this site relies on from the engine{NL}{NL}"
            f"TBD — which payload keys the frontend reads, which response headers it acts on, which KV keys and "
            f"routes it deploys, which commands the panel calls. Measure it off the live site; do not copy it "
            f"from the engine\u2019s documentation, because the documentation describes what could be read, not "
            f"what this site reads.{NL}{NL}"
            f"## Asks — site \u2192 engine{NL}{NL}"
            f"TBD — what hurts, what was tried, the command and its output. The engine answers with a tag number "
            f"in `SEAM.md`\u2019s change log; this site adopts the answer by bumping.{NL}{NL}"
            f"## Bump diary{NL}{NL}"
            f"TBD — one dated line per pin: what was re-checked, and what changed for a reader. A bump that "
            f"changed nothing for a reader is worth writing down too, because that is how a later agent learns "
            f"which bumps were routine.{NL}")


def read_seam_pin(dest):
    """The pin this site last went over the seam at, or None if the site carries no answer yet."""
    p = os.path.join(dest, SEAM_SITE)
    if not os.path.exists(p):
        return None
    for line in io.open(p, encoding="utf-8", newline=""):
        line = line.strip()
        # A person edits this file, and prose puts the emphasis wherever it likes. The first real seam note was
        # written `**Read at:** `v0.9.41`` — marker inside the bold, pin in backticks — and a parser that
        # demanded a line starting with `Read at:` read that as no answer at all, which would have made
        # `check-pin` call an answered seam unanswered. Take the label wherever it appears, then the text after
        # the colon, then strip the decoration: the pin is the fact, the asterisks are not.
        low = line.lower().replace("*", "").replace("`", "")
        if "read at" not in low:
            continue
        if ":" in line:
            tail = line.split(":", 1)[1]
        else:
            # a markdown table row: | **Read at** | `v0.9.41` |
            cells = [c for c in line.split("|") if c.strip()]
            tail = cells[-1] if len(cells) >= 2 else ""
        val = tail.strip().strip("*").strip().strip("`").strip().strip("*").strip()
        return val
    return ""


def ensure_seam_site(dest, pin):
    """Create the site's half of the seam when it has none; say what to do when its answer is stale.

    Writing into a site's existing copy is not on the menu, and neither is quietly moving `Read at:` forward to
    match a new pin: that line is a claim that a human or an agent read the change log at this pin, and a tool
    cannot make it true.
    """
    p = os.path.join(dest, SEAM_SITE)
    if not os.path.exists(p):
        io.open(p, "w", encoding="utf-8").write(seam_site_text(pin))
        return (f"{SEAM_SITE} written with the questions a site answers for itself (it had none). Its answers "
                f"are TBD; `check-pin` will keep failing until **Read at** names {pin['tag']} and the sections "
                f"are filled in from the live site")
    said = read_seam_pin(dest)
    if said == pin["tag"]:
        return f"{SEAM_SITE} already says this site read the seam at {pin['tag']}"
    return (f"\u26a0 {SEAM_SITE} still says \"{SEAM_READ_AT} {said or '?'}\" while the pin now says "
            f"{pin['tag']} — read the change log in SEAM.md for anything it says *a site must*, move that line, "
            f"and add a bump-diary line. `check-pin` refuses until then; this tool will not move the line for "
            f"you, because it cannot read the change log on your behalf")


def read_deploy_ref(dest):
    p = os.path.join(dest, DEPLOY_REF)
    if not os.path.exists(p):
        return None
    for line in io.open(p, encoding="utf-8", newline=""):
        line = line.strip()
        if line and not line.startswith("#"):
            return line
    return ""

# A path the engine used to place in sites and has stopped placing. Removal follows the same proof as
# TAKE_BACK below — the copy in the site must be byte-identical to what the previous pin shipped — and a
# file that is not is left alone and named, because "identical to what the tool would have written" is not
# proof the tool wrote it.
# A path the engine used to place in sites and has stopped placing. A *prefix* covers a directory the engine
# keeps for itself; a lone *name* (PLAN.md) needs naming too, or it sits in a site forever because no prefix
# matches it — measured the day it was introduced: the v0.9.34 copy of this tool performed the v0.9.35 bump
# and copied the engine's roadmap into the deployment, and the aware copy that came after left it there.
TAKE_BACK_NAMES = ENGINE_ONLY_NAMES
TAKE_BACK_PREFIXES = ENGINE_ONLY_PREFIXES


def _is_take_back(rel):
    return rel in TAKE_BACK_NAMES or any(rel.startswith(pfx) for pfx in TAKE_BACK_PREFIXES)

# The engine stores LF and ships .gitattributes to keep it that way. Dropping that file into a checkout
# that already stores CRLF makes git report every existing text file as modified, which buries an
# adoption commit in a line-ending diff nobody asked for. So it is offered rather than applied: the site
# adds it in a commit that is only about line endings, with `git add --renormalize .`.
DEFERRED = {".gitattributes": "this checkout keeps its own line endings, and adding this file changes "
                              "what git reports for every text file here"}


def revendor(args, dest, prev):
    """Move the engine in a site repository from one pin to another, without destroying site work.

    Two trees and the working copy decide what happens to each file: did the engine change it between
    the pins, and did this site change it since the last pin. Without the second question the answer to
    "update the engine" means "overwrite whatever the operator customised", and the file a site changed
    is exactly the file it will notice missing.
    """
    tree, pin = engine_tree(args)
    src = os.path.abspath(args.engine) if args.engine else (engine_checkout(ROOT)[0] or None)
    old_ref = prev.get("commit") or prev.get("tag")
    old = _tree_at(src, old_ref, "oldpin")
    if old is None:
        print(f"  \u26a0 the engine files as {old_ref or prev.get('tag')} had them are not obtainable "
              f"from {src or 'this checkout'}, so this update cannot tell an engine change from a "
              "site edit. Nothing that differs will be overwritten without --force.")

    updated, unchanged, added, both, only_site, dropped = [], [], [], [], [], []
    deferred_added = []
    for rel in sorted(_walk_files(tree) - SITE_OWNED):
        if is_engine_only(rel):
            continue                      # the engine's own file; it never enters a site
        if _is_site_owned(rel):
            # The engine ships a version of this file, and this directory owns the one in it: `app/` is a
            # finished frontend with this site's name and wording, `README.md` says what this repository
            # is. Comparing them to the engine's copy and writing a `<file>.new` beside them buries the
            # files that genuinely need reconciling, and `--force` would overwrite a site's frontend with
            # a marker template. Only the bare SITE_OWNED names were skipped here, so README.md and
            # app/app.js came through as "both sides changed this" on the bump that changed the served-from
            # header — a lie about who owns the file.
            continue
        src_p = os.path.join(tree, *(rel.split("/")))
        dst_p = os.path.join(dest, *(rel.split("/")))
        if not os.path.exists(dst_p):
            if rel in DEFERRED:
                deferred_added.append(rel)
                continue
            os.makedirs(os.path.dirname(dst_p), exist_ok=True)
            shutil.copyfile(src_p, dst_p)
            added.append(rel)
            continue
        if _same_bytes(src_p, dst_p, rel):
            unchanged.append(rel)
            continue
        old_p = os.path.join(old, *(rel.split("/"))) if old else None
        site_touched = bool(old_p) and os.path.exists(old_p) and not _same_bytes(old_p, dst_p, rel)
        # Two questions, and they have different answers. Did the engine change this file between the
        # pins? Did this site change it since the last pin? Only when both are true is there something to
        # reconcile, and only then does a <file>.new mean anything. Writing one for a file the engine never
        # touched buries the real ones in copies of files that are already up to date, which is a good way
        # to teach an operator to stop reading them.
        engine_touched = bool(old_p) and os.path.exists(old_p) and not _same_bytes(old_p, src_p, rel)
        if site_touched and not args.force:
            if engine_touched:
                with open(src_p, "rb") as fh:
                    new_bytes = fh.read()
                with open(dst_p, "rb") as fh:
                    if fh.read() != new_bytes:
                        io.open(dst_p + ".new", "wb").write(new_bytes)
                both.append(rel)
            else:
                only_site.append(rel)
        else:
            shutil.copyfile(src_p, dst_p)
            updated.append(rel)

    if old:
        for rel in sorted((_walk_files(old) - _walk_files(tree)) - SITE_OWNED):
            if _is_site_owned(rel) or is_engine_only(rel):
                continue
            if os.path.exists(os.path.join(dest, *(rel.split("/")))):
                dropped.append(rel)

    # A file the engine stopped shipping is reported, never deleted. Separately, a file the engine ships
    # but a site must not carry can be taken back — but only when the tool is the only thing that could
    # have put it there. That second rule was written too broadly and it destroyed a site's .gitignore:
    # the deployment's own ignore rules happened to match the engine's byte for byte, so "identical to
    # what the previous pin placed" was true, and the bump deleted the file that keeps app/data.json,
    # .state/, corpus/ and .locks/ out of git. Restored from HEAD; the rule is now a named list, and the
    # only entry in it is a file the engine writes and a site never should have.
    took_back, kept_because_mine, emptied = [], [], []
    # Walk the site, not the difference against the new tree: the engine still *ships* `examples/…` (it is
    # the engine's own documentation), it simply stops placing it in sites. Subtracting the new tree's files
    # therefore hid every copy an older pin had left in place — measured, the first version of this loop
    # removed nothing and the check caught it.
    for rel in sorted(_walk_site(dest)):
        if not _is_take_back(rel):
            continue
        dst = os.path.join(dest, *rel.split("/"))
        old_p = os.path.join(old, *rel.split("/")) if old else None
        if old_p and os.path.exists(old_p) and _same_bytes(old_p, dst, rel):
            os.remove(dst)
            took_back.append(rel)
        else:
            kept_because_mine.append(rel)
    for rel in sorted(TAKE_BACK):
        dst = os.path.join(dest, *rel.split("/"))
        if not os.path.exists(dst):
            continue
        old_p = os.path.join(old, *rel.split("/")) if old else None
        if old_p and os.path.exists(old_p) and _same_bytes(old_p, dst, rel):
            os.remove(dst)
            took_back.append(rel)
        else:
            kept_because_mine.append(rel)

    io.open(os.path.join(dest, "ENGINE.lock"), "w", encoding="utf-8").write(
        json.dumps(pin, ensure_ascii=False, indent=2))
    dref = write_deploy_ref(dest, pin)
    print(f"re-vendored: {prev.get('tag')} -> {pin['tag']}; {len(updated)} updated, "
          f"{len(unchanged)} unchanged, {len(added)} added, {len(both)} left because this site and the "
          f"engine both changed them, {len(only_site)} left because only this site changed them, "
          f"{len(dropped)} no longer shipped by the engine")
    if both:
        print("  left alone, the new version written beside as <file>.new:")
        for rel in both[:12]:
            print(f"    {rel}    -> {rel}.new")
        print("  read the diff and merge by hand: this site changed those files, so the engine may not.")
    if only_site:
        print("  left alone, and nothing was written beside them because the engine never touched them:")
        for rel in only_site[:12]:
            print(f"    {rel}")
    if dropped:
        print("  the engine no longer ships these, and they are still here:")
        for rel in dropped[:12]:
            print(f"    {rel}")
        print("  nothing was deleted. If this site does not use one, delete it yourself.")
    # A removed file leaves a directory behind, and an empty `examples/inspection-watch/` inside a site is
    # a claim that this site has something to show there when it has nothing. Prune only directories that
    # are empty, only below a take-back prefix, and never the site root.
    for rel in sorted(took_back):
        d = os.path.dirname(os.path.join(dest, *rel.split("/")))
        while len(d) > len(dest) and any(
                os.path.relpath(d, dest).replace(os.sep, "/").startswith(pfx)
                for pfx in TAKE_BACK_PREFIXES):
            if not os.path.isdir(d):
                break          # already pruned by an earlier file in the same directory
            if os.listdir(d):
                break
            os.rmdir(d)
            emptied.append(os.path.relpath(d, dest).replace(os.sep, "/"))
            d = os.path.dirname(d)

    if took_back:
        print("  removed, because this copy is byte-identical to what the previous pin placed here, so "
              "it was the tool's own file and not this site's:")
        for rel in took_back:
            print(f"    {rel}")
        if "AGENTS.md" in took_back:
            print("  the engine's AGENTS.md says how to work on the engine, which is not what a site "
                  "checkout is. Write this site's own if it wants instructions.")
    if emptied:
        print("  and the empty directories they left are gone too: "
              + ", ".join(sorted(emptied)))
    if kept_because_mine:
        print("  left alone because this site wrote or edited them, whatever the engine ships:")
        for rel in kept_because_mine:
            print(f"    {rel}")
    for rel in deferred_added:
        print(f"  {rel} was NOT added: {DEFERRED[rel]}")
    # A pin the update machine never receives is a pin that protects nobody: the deployment repository once
    # ran a day behind its own recorded pin because a bump was committed and never pushed, and both
    # batteries were green — each on its own tree, neither wrong. So a bump names the tag that makes the
    # deployment real.
    print("then commit ENGINE.lock, and mark the state you deploy so the update machine never follows a "
          "branch tip:")
    print(f"    git tag {read_deploy_ref(dest) or deploy_ref_name(pin['tag'])} && "
          f"git push origin {read_deploy_ref(dest) or deploy_ref_name(pin['tag'])}")
    # A bump is performed by the *previous* copy of this tool, so anything this version adds to what a site
    # records is missing from the bump that installed it. Measured on 2026-12-06: the v0.9.34 copy made the
    # v0.9.35 bump and did not know about DEPLOY_REF, so the site's pin existed with no deployment ref until
    # the same command was run a second time. Saying so beats discovering it in a check's failure.
    print(f"  note: this bump was performed by the copy of the tool that was pinned before it "
          f"({prev.get('tag') or 'an unrecorded pin'}). If the new copy records anything the old one did "
          f"not, run the same --revendor command again — it is a no-op except for what it writes.")
    report_eol()
    return pin


def start_here(site, slug, base, tag, langs, carried, missing, unread=(), read=0):
    L = []
    L.append(GENERATED_MARK)
    L.append(f"# {site} — a site built from the papertrail engine\n")
    L.append("This directory is a **site repository**: the engine pinned at one version, plus this site's")
    L.append("own config. The engine is a copy, not something fetched at run time — see `ENGINE.lock`.\n")
    L.append("```text")
    L.append(f"engine pinned at   {tag}")
    L.append(f"slug               {slug}")
    L.append(f"base_url           {base}")
    L.append(f"languages          {', '.join(langs)}")
    L.append("```")
    L.append("\n## Order of work — the last line is the only one that touches anything outside this machine\n")
    L.append("```bash")
    L.append("cp .env.example .env         # then set LLAMA_CPP_URL: the AI endpoint this site will use")
    L.append("python pt.py doctor          # what is missing, what is set, which engine version is pinned")
    L.append("python ai-analyze-prod.py --probe-feeds rss-feeds.json   # do the sources answer at all?")
    L.append("python pt.py run --fast --skip-upload     # a real run, published nowhere")
    L.append("python pt.py build                        # the deploy tree, from this site's own frontend")
    L.append("python pt.py serve --port 8770            # look at it")
    L.append("python tools/run-checks.py                # the engine's whole offline battery")
    L.append("git tag deploy/<engine-tag>               # the ref an update machine checks out, not a branch")
    L.append("```\n")
    L.append("Then, and only then, the outside world: a git remote, a Cloudflare Pages project, one KV")
    L.append("namespace **for this site alone** (the KV keys are not namespaced by site). Nothing in this")
    L.append("repository does that for you, and `pt` never will.\n")
    L.append("## Two things a new site cannot get around\n")
    L.append("- **Your history starts today.** RSS returns roughly the last week; the first run is the only")
    L.append("  backfill this site will ever have.")
    L.append("- **A social card is a picture.** `pt build` cannot draw one. Put a 1200x630 `og.png` in")
    L.append("  `app/`, or name one with `og_image` in `site.json`; until then a link preview shows no image.")
    if carried:
        L.append("\n## Config carried from another site directory\n")
        for f in carried:
            L.append(f"- `{f}` — copied as it was. Read it: it may name another site's subject, sources or words.")
    if missing:
        L.append("\n## Still only the shipped example\n")
        for f in missing:
            L.append(f"- `{f}` — the engine's example, not this site's. A run would follow somebody else's "
                     "subject from somebody else's sources.")
    L.append("\n## Configuration this pinned engine cannot read\n")
    if unread:
        L.append(f"`.env` sets keys that engine **{tag}** has never heard of. The copy ignores them and "
                 "says nothing, which is how a shared endpoint queue silently becomes two queues:")
        for k in unread:
            L.append(f"- `{k}`")
        L.append("\nEither bump the pin (`--revendor --tag <newer>`) or drop the key. `pt doctor` in a "
                 "checkout running 3.14.0 or later says the same thing out loud on every run.")
    elif read:
        L.append(f"None. This site's `.env` sets {read} `PT_`/`PP_` key(s) and engine **{tag}** reads every "
                 "one of them. That was checked when this pin was written, and it is written down because "
                 "a key a pinned copy ignores leaves no trace anywhere else: the run still prints that it "
                 "queued, and the queue it means is its own.")
    else:
        L.append(f"None: this site's `.env` sets no `PT_`/`PP_` keys, so engine **{tag}** has nothing to "
                 "ignore. The day you set one, `--revendor` re-checks this and `pt doctor` says it on "
                 "every run.")
    L.append("\n## Updating the engine here\n")
    L.append("`python tools/papertrail-vendor.py --revendor` re-copies the engine at a newer tag and keeps")
    L.append("this site's config, frontend and state. Then run `python tools/run-checks.py` before committing.")
    return "\n".join(L) + "\n"


def _flat_lang_text(v, prefer="en"):
    if isinstance(v, dict):
        return v.get(prefer) or next(iter(v.values()), "")
    return v or ""


def _top_sections(text):
    """Split a page into its '## ' sections, preamble first. Used to find what the tool did not write."""
    out, head, body = [], None, []
    for ln in text.split("\n"):
        if ln.startswith("## "):
            out.append((head, "\n".join(body)))
            head, body = ln.rstrip(), []
        else:
            body.append(ln)
    out.append((head, "\n".join(body)))
    return out


GENERATED_MARK = "<!-- generated by tools/papertrail-vendor.py: the pin and the unread-configuration " \
                 "answer below are written by the tool -->"


def refresh_start_here(dest, new_tag, old_tag, src, old_ref):
    """Rewrite START-HERE.md for the new pin, keeping anything this site wrote itself.

    Measured on this machine: a site created at v0.8.0 and re-vendored to v0.9.2 kept the START-HERE it
    was born with, so the page an operator reads said "engine pinned at v0.8.0" next to an ENGINE.lock
    saying v0.9.2, and the section naming keys this copy cannot read had never been written. A generated
    file that goes stale is a lie, so a pin bump regenerates it — and the marker at the top is what makes
    "is this the tool's prose or a human's?" answerable instead of guessed.
    """
    sp = os.path.join(dest, "site.json")
    if not os.path.exists(sp):
        return ("START-HERE.md not touched: this site has no site.json, so there is no identity to "
                "generate the page from")
    st = json.load(io.open(sp, encoding="utf-8", errors="replace"))
    name = _flat_lang_text(st.get("name")) or os.path.basename(dest)
    slug = st.get("slug") or os.path.basename(dest)
    base = st.get("base_url") or "(unset)"
    langs = list(st.get("languages") or ["en"])
    missing = [f for f in ("categories.json", "rss-feeds.json")
               if not os.path.exists(os.path.join(dest, f))]
    envp = os.path.join(dest, ".env")
    unread_new, keys_new = unread_for(dest, envp)
    new_text = start_here(name, slug, base, new_tag, langs, [], missing, unread_new, len(keys_new))
    p = os.path.join(dest, "START-HERE.md")
    if not os.path.exists(p):
        io.open(p, "w", encoding="utf-8").write(new_text)
        return f"START-HERE.md written for the new pin ({new_tag})"
    on_disk = io.open(p, encoding="utf-8", errors="replace").read()
    if not on_disk.strip() or GENERATED_MARK in on_disk:
        mine = {h for h, _ in _top_sections(new_text) if h}
        kept = [(h, b) for h, b in _top_sections(on_disk) if h and h not in mine]
        text = new_text
        if kept:
            text += "\n" + "\n\n".join(f"{h}\n{b.strip()}" for h, b in kept) + "\n"
        io.open(p, "w", encoding="utf-8").write(text)
        return (f"START-HERE.md regenerated for {new_tag}" +
                (f"; {len(kept)} section(s) this site wrote are kept word for word: "
                 + "; ".join(h[3:] for h, _ in kept) if kept else
                 " — the page is generated, so notes you want kept belong in a section of your own"))
    io.open(p + ".new", "w", encoding="utf-8").write(new_text)
    # Name the file that was actually written. The convention elsewhere in this tool is <file>.new, so
    # the real name is START-HERE.md.new; a message that says START-HERE.new sends an operator to look
    # for a file that does not exist, which is how "the tool wrote it somewhere" becomes a search.
    wrote = os.path.basename(p) + ".new"
    return ("START-HERE.md NOT overwritten — it carries no generated-marker, so this tool cannot "
            "tell its own prose from a human's. " + wrote + " holds the page for the new pin: "
            "read the difference and replace it yourself")


def _is_site_owned(rel):
    """Files a site owns even though the engine ships a version of them.

    `app/` is the clearest case: the engine ships a marker template, and a real site has a finished
    frontend of its own — its name, its fonts, its wording, its 404 page. `README.md` tells readers what
    *this* repository is, and `.gitignore` / `AGENTS.md` belong to whoever works in the directory.
    """
    return rel in SITE_OWNED or rel in SITE_OWNED_EXTRA or rel.startswith(SITE_OWNED_PREFIXES)


def adopt(args, dest):
    """Write the pin for a repository that already carries the engine as its own committed files.

    A deployment that grew next to the engine has engine code committed as if it were its own, and no
    record of which engine version it is. Without that record `--revendor` cannot tell an engine change
    from a site edit, because the first question it asks is "what did the previous pin hold?". Adoption
    answers that question for one tag, and refuses if the files beside it are not that tag's — a pin that
    misdescribes the code next to it is worse than no pin, because every later decision is made from it.

    Nothing is moved by default. Files the engine ships that the site lacks are added (that is how a site
    gains CONTRACT.md and docs/invariants.md); files the site owns are left exactly as they are; an engine
    file the site has genuinely changed stops the run and names the file, the difference, and the two
    ways forward.
    """
    if os.path.exists(os.path.join(dest, "ENGINE.lock")):
        sys.exit(f"❌ {dest} already has ENGINE.lock — move its engine with --revendor, not --adopt")
    if not args.tag:
        sys.exit("❌ --adopt needs --tag: the version this repository's engine copy actually is. "
                 "Guessing it would write a pin that might flatter the files beside it.")
    tree, pin = engine_tree(args)
    rels = sorted(_walk_files(tree))
    verified, added, site_own, site_missing, diverged = [], [], [], [], []
    deferred = []
    for rel in rels:
        if is_engine_only(rel):
            continue          # the engine's own files are not part of what a site is pinned to hold
        src_p = os.path.join(tree, *rel.split("/"))
        dst_p = os.path.join(dest, *rel.split("/"))
        if rel in DEFERRED and not os.path.exists(dst_p):
            deferred.append((rel, DEFERRED[rel]))
            continue
        own = _is_site_owned(rel)
        if not os.path.exists(dst_p):
            os.makedirs(os.path.dirname(dst_p), exist_ok=True)   # the tag ships docs/invariants.md
            shutil.copyfile(src_p, dst_p)
            (site_missing if own else added).append(rel)
            continue
        if own:
            site_own.append(rel)
            continue
        if _same_bytes(src_p, dst_p, rel):
            verified.append(rel)
        else:
            diverged.append(rel)

    here = {rel for rel in _walk_site(dest)} if os.path.isdir(dest) else set()
    extra = sorted(here - set(rels))

    if diverged and not args.take_engine:
        print(f"❌ not adopted: {len(diverged)} engine file(s) in {dest} are not {pin['tag']}'s. "
              "A pin written over that difference would describe code that is not there.")
        for rel in diverged[:20]:
            print(f"    {rel}")
        if len(diverged) > 20:
            print(f"    … and {len(diverged) - 20} more")
        print("  two ways forward: take the engine's copy (--take-engine; what is here now is kept "
              "beside each file as <file>.site-old), or bring these files back to "
              f"{pin['tag']} yourself and adopt again.")
        report_eol()
        return 1

    taken = []
    if diverged:
        for rel in diverged:
            dst_p = os.path.join(dest, *rel.split("/"))
            shutil.copyfile(dst_p, dst_p + ".site-old")
            shutil.copyfile(os.path.join(tree, *rel.split("/")), dst_p)
            taken.append(rel)

    pin["adopted"] = True
    pin["note"] = (f"adopted: this repository already carried the engine as its own files, and {pin['tag']} "
                   f"is the version they are. Engine files verified: {len(verified)}; site-owned files left "
                   f"alone: {len(site_own)}.")
    io.open(os.path.join(dest, "ENGINE.lock"), "w", encoding="utf-8").write(
        json.dumps(pin, ensure_ascii=False, indent=2))
    dref = write_deploy_ref(dest, pin)

    print(f"adopted: {dest} now records engine {pin['tag']} ({pin['commit'][:9]}) in ENGINE.lock")
    print(f"  {len(verified)} engine file(s) verified against the tag, {len(added)} added that this "
          f"repository did not have, {len(site_own)} left alone because they are the site's own")
    if taken:
        print(f"  ⚠ {len(taken)} engine file(s) this repository had changed were replaced with the tag's "
              "copy, and what was here is kept beside them as <file>.site-old:")
        for rel in taken[:12]:
            print(f"    {rel}  ->  {rel}.site-old")
    if added:
        print("  added: " + ", ".join(added[:12]) + (" …" if len(added) > 12 else ""))
    if site_own:
        print("  left alone because this site owns them: " + ", ".join(site_own[:8])
              + (" …" if len(site_own) > 8 else ""))
    for rel, why in deferred:
        print(f"  {rel} was NOT added: {why}")
    if extra:
        print(f"  {len(extra)} file(s) here are not engine files and were not touched "
              "(this repository's own tooling, admin panel, fixtures, config)")
    if UNWALKABLE:
        print(f"  ⚠ {len(UNWALKABLE)} entr(ies) could not be read as ordinary files and were passed "
              "over: " + ", ".join(sorted(UNWALKABLE)[:6]) +
              " — a reserved DOS name (`nul`, `con`) left by a shell that wrote `> nul`. Delete it with "
              '`cmd //c del "\\\\.\\<absolute path>"`.')
    unread, keys = report_unread(dest, pin["tag"], os.path.join(dest, ".env"))
    sh_p = os.path.join(dest, "START-HERE.md")
    src_of_engine = engine_checkout(ROOT, args.engine)[0]
    if not os.path.exists(sh_p):
        # Generated from the site's own site.json, the same way a pin bump regenerates it. Using the
        # directory name instead would write a page about a site called "peace-paths" with base_url
        # "(unset)" for a deployment whose real name is Peace Paths at a real domain — a generated page
        # that misdescribes the site is the failure this tool has already been burned by once.
        print("  " + refresh_start_here(dest, pin["tag"], pin["tag"],
                                       os.path.abspath(src_of_engine) if src_of_engine else None,
                                       pin["commit"]))
    else:
        print("  START-HERE.md left as this repository wrote it; the pin answer above is what it should "
              "say if you want it regenerated")
    print("  " + ensure_seam_site(dest, pin))
    report_eol()
    print("run `python tools/run-checks.py` here, then commit ENGINE.lock as the record of the pin")
    print(f"  then mark the state you are deploying, so the update machine does not follow a branch tip:")
    print(f"    git tag {read_deploy_ref(dest) or deploy_ref_name('TAG')} && "
          f"git push origin {read_deploy_ref(dest) or deploy_ref_name('TAG')}")
    return 0


def main():
    ap = argparse.ArgumentParser(description="create a site repository from the papertrail engine at a pinned tag")
    ap.add_argument("--dest", help="where the site repository goes")
    ap.add_argument("--slug", help="the site's slug; also the default directory name")
    ap.add_argument("--name", help="the site's name, as readers will see it")
    ap.add_argument("--tagline", default="what has actually changed")
    ap.add_argument("--base-url", dest="base", help="the address this site will live at")
    ap.add_argument("--languages", default="en")
    ap.add_argument("--engine", help="an engine checkout to take the files from (default: this tree)")
    ap.add_argument("--tag", help="which engine tag to pin (default: the newest version tag)")
    ap.add_argument("--config-from", dest="config_from",
                    help="a site directory whose config (site.json, categories.json, rss-feeds.json…) to carry")
    ap.add_argument("--no-git", action="store_true", help="do not `git init` and commit")
    ap.add_argument("--force", action="store_true",
                    help="create: overwrite a non-empty destination. revendor: replace engine files even "
                         "where this site edited them")
    ap.add_argument("--revendor", action="store_true",
                    help="move the engine in --dest from its pin to --tag. A file this site edited is "
                         "left alone and the new version written beside it as <file>.new")
    ap.add_argument("--adopt", action="store_true",
                    help="write ENGINE.lock for a repository that already carries the engine as its own "
                         "files, after checking those files really are --tag's. Nothing is moved by "
                         "default; an engine file that differs stops the run.")
    ap.add_argument("--take-engine", action="store_true",
                    help="with --adopt: where this repository changed an engine file, take the tag's "
                         "copy and keep what was here as <file>.site-old")
    args = ap.parse_args()

    if not args.dest:
        sys.exit("❌ --dest: where should the site repository be created?")
    dest = os.path.abspath(args.dest)

    if args.adopt:
        return adopt(args, dest)

    if args.revendor:
        if not os.path.exists(os.path.join(dest, "ENGINE.lock")):
            sys.exit(f"❌ {dest} has no ENGINE.lock — it is not a vendored site repository, so there is "
                     "nothing to re-vendor")
        prev = json.load(io.open(os.path.join(dest, "ENGINE.lock"), encoding="utf-8"))
        revendor(args, dest, prev)
        now = json.load(io.open(os.path.join(dest, "ENGINE.lock"), encoding="utf-8"))
        report_unread(dest, now["tag"])
        src = engine_checkout(ROOT, args.engine)[0]
        print("  " + ensure_seam_site(dest, now))
        print("  " + refresh_start_here(dest, now["tag"], prev.get("tag") or prev.get("commit") or "",
                                       os.path.abspath(src) if src else None,
                                       prev.get("commit") or prev.get("tag")))
        print("run `python tools/run-checks.py` in the site repository, then commit the change as an "
              "engine update")
        return 0

    langs = [x.strip().lower() for x in args.languages.split(",") if x.strip()]
    slug = args.slug or os.path.basename(dest)
    if not re.match(r"^[a-z0-9][a-z0-9-]{1,38}$", slug):
        sys.exit(f"❌ '{slug}' is not a usable slug — lower case letters, digits and single hyphens, "
                 "2-39 characters")
    if os.path.isdir(dest) and os.listdir(dest) and not args.force:
        sys.exit(f"❌ {dest} already has files in it. Nothing was written. (a site's own config and state "
                 "are precious: use --revendor to move the engine, or --force if you meant to rebuild it)")

    tree, pin = engine_tree(args)
    src_of_engine = args.engine or ROOT
    os.makedirs(dest, exist_ok=True)
    for base, dirs, names in os.walk(tree):
        rel_dir = os.path.relpath(base, tree)
        for n in names:
            rel = n if rel_dir == "." else os.path.join(rel_dir, n)
            rel_sl = rel.replace(os.sep, "/")
            if rel_sl in SITE_OWNED:
                continue      # the site's own: it writes its own ignore rules and its own instructions
            if is_engine_only(rel_sl):
                continue      # the engine's own: another site's recipe never enters this one
            dst = os.path.join(dest, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(os.path.join(base, n), dst)

    io.open(os.path.join(dest, "ENGINE.lock"), "w", encoding="utf-8").write(
        json.dumps(pin, ensure_ascii=False, indent=2))
    io.open(os.path.join(dest, ".gitignore"), "w", encoding="utf-8").write(site_gitignore())

    # The site's config. A site repository without it is an engine checkout with a different name.
    carried, missing, seeded = [], [], []
    src_cfg = os.path.abspath(args.config_from) if args.config_from else None
    if src_cfg:
        if not os.path.isdir(src_cfg):
            sys.exit(f"❌ --config-from {src_cfg} does not exist")
        for f in SITE_CONFIG:
            p = os.path.join(src_cfg, f)
            if os.path.exists(p):
                shutil.copyfile(p, os.path.join(dest, f))
                carried.append(f)
    if not os.path.exists(os.path.join(dest, "site.json")):
        if not args.name:
            sys.exit("❌ this site has no name. Give --name, or carry a site.json with --config-from: a "
                     "page has to say who it is")
        json.dump({"schema_version": 1, "slug": slug, "name": {"en": args.name},
                   "tagline": {args.languages.strip().lower() or "en": args.tagline},
                   "base_url": args.base or "", "languages": langs, "default_language": langs[0]},
                  io.open(os.path.join(dest, "site.json"), "w", encoding="utf-8"),
                  ensure_ascii=False, indent=2)
        seeded.append("site.json")
    for f in ("categories.json", "rss-feeds.json"):
        if not os.path.exists(os.path.join(dest, f)):
            missing.append(f)

    # The optional config starts as a copy of the shipped example, so the site's first run reads files of
    # its own rather than the engine's compiled-in fallbacks. `pt doctor` keeps calling each of them
    # "example only" until the operator writes their own.
    seeded_files = []
    for f in ("prompts.json", "vocabulary.json", "source-profiles.json", "stakeholders.json",
              "taxonomy.json"):
        ex = os.path.join(dest, f.replace(".json", ".example.json"))
        dst = os.path.join(dest, f)
        if os.path.exists(ex) and not os.path.exists(dst):
            shutil.copyfile(ex, dst)
            seeded_files.append(f)
    if seeded_files:
        print(f"  seeded from the shipped example: {', '.join(seeded_files)} — `pt doctor` will name "
              "these 'example only' until this site writes its own")

    # .env from the example, with no secret value carried anywhere.
    envp = os.path.join(dest, ".env")
    if not os.path.exists(envp):
        ex = io.open(os.path.join(dest, ".env.example"), encoding="utf-8").read()
        head = ("# This site's own settings. Not in git, on purpose.\n"
                "# CLOUDFLARE_KV_NAMESPACE_ID must be a namespace created for THIS SITE alone: the KV\n"
                "# keys (data.json, events/<id>.json, health.json) are not namespaced by site.\n")
        io.open(envp, "w", encoding="utf-8").write(head + ex)
        os.chmod(envp, 0o600)

    # ── configuration this pinned copy cannot read ───────────────────────────
    # An operator writes an instruction into .env; a pinned copy that predates the knob answers by
    # ignoring it. Measured, not imagined: PT_ENDPOINT_LOCK_DIR on a v0.8.0 copy produced two queue
    # files and one model, each run printing "AI endpoint queued". The pin is right and the instruction
    # is right, so the tool that makes the pin says which of the site's keys the copy cannot read.
    unread, keys = report_unread(dest, pin["tag"], envp)

    io.open(os.path.join(dest, "START-HERE.md"), "w", encoding="utf-8").write(
        start_here(args.name or slug, slug, args.base or "(unset)", pin["tag"], langs, carried, missing,
                   unread, len(keys)))

    dref = write_deploy_ref(dest, pin)
    seam_note = ensure_seam_site(dest, pin)

    print(f"\nwritten: {dest}")
    print(f"  {seam_note}")
    print(f"  engine pinned at {pin['tag']} ({pin['commit'][:9]}) — recorded in ENGINE.lock")
    print(f"  when this repository has a remote, mark the state you deploy so the update machine never"
          f" follows a branch tip:")
    print(f"    git tag {dref} && git push origin {dref}")
    print(f"  frontend: the engine's own marker template (app/index.html asks the build for identity)")
    print(f"  config carried: {', '.join(carried) if carried else 'nothing — this site writes its own'}")
    if seeded:
        print(f"  config written from flags: {', '.join(seeded)}")
    if missing:
        print(f"  ⚠ still only the shipped example: {', '.join(missing)} — the pipeline dies without them")
    print("  .env created from .env.example with no secret value copied; set LLAMA_CPP_URL in it")
    print("  nothing was published, and nothing here publishes: the remote, the Pages project and the KV "
          "namespace stay human")

    if not args.no_git:
        r = run(["git", "init", "-b", "main"], cwd=dest)
        if r.returncode != 0:
            print("  ⚠ git init failed: " + (r.stderr or r.stdout).strip())
        else:
            run(["git", "add", "-A"], cwd=dest)
            msg = (f"{args.name or slug}: a site repository built from papertrail {pin['tag']}\n\n"
                   f"The engine arrives as a pinned copy at {pin['tag']} ({pin['commit'][:9]}), recorded in "
                   "ENGINE.lock. Nothing is fetched at run time.")
            m = os.path.join(tempfile.mkdtemp(), "msg.txt")
            io.open(m, "w", encoding="utf-8").write(msg)
            # A first commit needs an identity, and this machine keeps it per repository rather than
            # globally. Take it from the repository the engine came from, say whose name is being used,
            # and write it into the new repository's LOCAL config. Leaving it out was meant to keep the
            # choice the operator's; in practice the next commit fails with "Author identity unknown"
            # on exactly the machines that have no global identity, which is the machine a stranger on
            # this path is most likely to be. A visible local default they can change beats that.
            ident = []
            for where in (src_of_engine, ROOT):
                nm = run(["git", "config", "user.name"], cwd=where).stdout.strip()
                em = run(["git", "config", "user.email"], cwd=where).stdout.strip()
                if nm and em:
                    a = run(["git", "config", "user.name", nm], cwd=dest, capture=True)
                    b = run(["git", "config", "user.email", em], cwd=dest, capture=True)
                    if a.returncode == 0 and b.returncode == 0:
                        print(f"  first commit authored as {nm} <{em}> — the identity configured in "
                              f"{where}, written into this repository's local config. Change it with "
                              f"`git -C {dest} config user.name ...`")
                    else:
                        ident = ["-c", f"user.name={nm}", "-c", f"user.email={em}"]
                        print(f"  first commit authored as {nm} <{em}> — the identity configured in "
                              f"{where}; this repository has no local identity, so set one before the "
                              "next commit")
                    break
            c = run(["git"] + ident + ["commit", "-F", m, "-q"], cwd=dest, capture=True)
            if c.returncode != 0:
                print("  ⚠ the first commit failed: " + (c.stderr or c.stdout)[-400:] +
                      "\n    the files are in place; commit it yourself once an identity is configured:")
                print("    git -C " + dest + " add -A && git -C " + dest +
                      " commit -m 'a site built from papertrail'")
            else:
                head = run(["git", "log", "--oneline", "-1"], cwd=dest)
                print("  committed: " + (head.stdout or "").strip())
    return 0


if __name__ == "__main__":
    # The report is buffered and written at the end, because a report is not the work. piping this tool
    # through `| head -2` used to close its stdout mid-run: the next print raised, the process died, and it
    # died after ENGINE.lock had moved to the new tag but before START-HERE.md was regenerated — so the
    # site's own operator page went on describing a pin that was no longer there, and no check had an
    # opinion about that page (check-pin compares engine files, and START-HERE.md is generated prose).
    _real_out = sys.stdout
    _buf = io.StringIO()
    sys.stdout = _buf
    _code = 0
    try:
        _code = main()
    except SystemExit as _e:
        _code = _e.code if _e.code is not None else 0
    finally:
        sys.stdout = _real_out
    try:
        _real_out.write(_buf.getvalue())
        _real_out.flush()
    except (BrokenPipeError, OSError):
        # The note about a lost report must not die on the same closed pipe: `2>&1 | head -2` is a normal
        # way to run this tool, and stderr is then the very pipe that hung up. The job has already
        # finished, so a lost echo is not a failure and the exit code stays the one the tool meant.
        # (Measured on Windows: with the note unguarded, the exit code here was still 0 — the guard is
        # defence in depth, not the explanation for a chain that once stopped after this tool ran. Do not
        # believe that a broken pipe is harmless in general: unbuffered prints into a closed pipe killed
        # this tool mid-job once already, which is why the report is buffered at all.)
        try:
            sys.stderr.write("note: the report could not be shown (stdout was closed early); the work itself "
                             "finished. Re-run without `| head` to read it.\n")
            sys.stderr.flush()
        except (BrokenPipeError, OSError):
            pass
    sys.exit(_code)
