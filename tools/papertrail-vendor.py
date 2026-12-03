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
    return (os.path.exists(os.path.join(dirpath, "ai-analyze-prod.py"))
            and os.path.exists(os.path.join(dirpath, "pt.py"))
            and os.path.isdir(os.path.join(dirpath, "functions")))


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
    src = args.engine or (ROOT if is_engine(ROOT) else None)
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
        sys.exit(f"❌ {ref} does not resolve to a commit in {src}: the pin would record something other "
                 "than the tree it copied")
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


def _same_bytes(a, b):
    try:
        with open(a, "rb") as fa, open(b, "rb") as fb:
            return fa.read() == fb.read()
    except OSError:
        return False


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


def _walk_files(root):
    out = set()
    for base, _dirs, names in os.walk(root):
        for n in names:
            rel = os.path.relpath(os.path.join(base, n), root).replace("\\", "/")
            out.add(rel)
    return out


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


def revendor(args, dest, prev):
    """Move the engine in a site repository from one pin to another, without destroying site work.

    Two trees and the working copy decide what happens to each file: did the engine change it between
    the pins, and did this site change it since the last pin. Without the second question the answer to
    "update the engine" means "overwrite whatever the operator customised", and the file a site changed
    is exactly the file it will notice missing.
    """
    tree, pin = engine_tree(args)
    src = os.path.abspath(args.engine) if args.engine else None
    old_ref = prev.get("commit") or prev.get("tag")
    old = _tree_at(src, old_ref, "oldpin")
    if old is None:
        print(f"  \u26a0 the engine files as {old_ref or prev.get('tag')} had them are not obtainable "
              f"from {src or 'this checkout'}, so this update cannot tell an engine change from a "
              "site edit. Nothing that differs will be overwritten without --force.")

    updated, unchanged, added, both, only_site, dropped = [], [], [], [], [], []
    for rel in sorted(_walk_files(tree) - SITE_OWNED):
        src_p = os.path.join(tree, *(rel.split("/")))
        dst_p = os.path.join(dest, *(rel.split("/")))
        if not os.path.exists(dst_p):
            os.makedirs(os.path.dirname(dst_p), exist_ok=True)
            shutil.copyfile(src_p, dst_p)
            added.append(rel)
            continue
        if _same_bytes(src_p, dst_p):
            unchanged.append(rel)
            continue
        old_p = os.path.join(old, *(rel.split("/"))) if old else None
        site_touched = bool(old_p) and os.path.exists(old_p) and not _same_bytes(old_p, dst_p)
        # Two questions, and they have different answers. Did the engine change this file between the
        # pins? Did this site change it since the last pin? Only when both are true is there something to
        # reconcile, and only then does a <file>.new mean anything. Writing one for a file the engine never
        # touched buries the real ones in copies of files that are already up to date, which is a good way
        # to teach an operator to stop reading them.
        engine_touched = bool(old_p) and os.path.exists(old_p) and not _same_bytes(old_p, src_p)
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
            if os.path.exists(os.path.join(dest, *(rel.split("/")))):
                dropped.append(rel)

    # A file the engine stopped shipping, or one the engine ships but a site must own: if the copy in the
    # site is byte-identical to what the old pin placed there, the tool put it there and the tool can
    # take it back. If it differs, this site wrote or edited it, and nothing here may touch it.
    took_back, kept_because_mine = [], []
    for rel in sorted(SITE_OWNED):
        dst = os.path.join(dest, *rel.split("/"))
        if not os.path.exists(dst):
            continue
        old_p = os.path.join(old, *rel.split("/")) if old else None
        if old_p and os.path.exists(old_p) and _same_bytes(old_p, dst):
            os.remove(dst)
            took_back.append(rel)
        else:
            kept_because_mine.append(rel)

    io.open(os.path.join(dest, "ENGINE.lock"), "w", encoding="utf-8").write(
        json.dumps(pin, ensure_ascii=False, indent=2))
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
    if took_back:
        print("  removed, because this copy is byte-identical to what the previous pin placed here, so "
              "it was the tool's own file and not this site's:")
        for rel in took_back:
            print(f"    {rel}")
        print("  the engine's AGENTS.md says how to work on the engine, which is not what a site "
              "checkout is. Write this site's own if it wants instructions.")
    if kept_because_mine:
        print("  left alone because this site wrote or edited them, whatever the engine ships:")
        for rel in kept_because_mine:
            print(f"    {rel}")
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
    args = ap.parse_args()

    if not args.dest:
        sys.exit("❌ --dest: where should the site repository be created?")
    dest = os.path.abspath(args.dest)

    if args.revendor:
        if not os.path.exists(os.path.join(dest, "ENGINE.lock")):
            sys.exit(f"❌ {dest} has no ENGINE.lock — it is not a vendored site repository, so there is "
                     "nothing to re-vendor")
        prev = json.load(io.open(os.path.join(dest, "ENGINE.lock"), encoding="utf-8"))
        revendor(args, dest, prev)
        now = json.load(io.open(os.path.join(dest, "ENGINE.lock"), encoding="utf-8"))
        report_unread(dest, now["tag"])
        src = args.engine or (ROOT if is_engine(ROOT) else None)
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
            if rel.replace(os.sep, "/") in SITE_OWNED:
                continue      # the site's own: it writes its own ignore rules and its own instructions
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

    print(f"\nwritten: {dest}")
    print(f"  engine pinned at {pin['tag']} ({pin['commit'][:9]}) — recorded in ENGINE.lock")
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
    sys.exit(main())
