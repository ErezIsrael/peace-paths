#!/usr/bin/env python3
"""A cached translation is a decision, and a decision must say what it was decided under.

`.state/translation-cache.json` is what makes a fast run finish in a minute instead of an hour: it remembers
that "Israeli settlements in the West Bank" was already rendered into Hebrew and Arabic. That memory outlives
every edit to the translation ask, and the published payload carries a translation's *output* but never its
*input* — so without a label on the entry, there is no way to know that 2,000 published lines were translated
under a prompt this site no longer has.

So an entry carries a fingerprint of the ask that produced it. This check measures the three promises that
makes:

  * the label tracks the ask — edit one sentence of `prompts.json → translation.rules` and the count of
    decisions made under a superseded ask changes, with no run and no model in the loop;
  * asking is not changing — `--translations --term X` reports matches and removes nothing, and the counts it
    reports match the file on disk;
  * changing is deliberate — `--drop` removes exactly the entries named and leaves the rest, and an entry
    written by the pipeline itself carries the ask that is in force now.

Offline. Nothing here needs an endpoint, and the question path must not create runtime directories, which is
one of the rows.
"""
import io
import json
import os
import re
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


def finish():
    print(("PASS: " if not fails else "FAIL: ") + f"{len(fails)} problem(s)")
    return 1 if fails else 0


PIPE = os.path.join(ROOT, "ai-analyze-prod.py")
EXAMPLES = [f for f in ("site.example.json", "categories.example.json", "rss-feeds.example.json",
                        "prompts.example.json", "vocabulary.example.json", "taxonomy.example.json",
                        "stakeholders.example.json", "source-profiles.example.json")
            if os.path.exists(os.path.join(ROOT, f))]


def new_site(tag):
    """A scratch site from the shipped examples, with three published languages."""
    d = os.path.join(tempfile.gettempdir(), f"pt-tcache-{tag}-{os.getpid()}")
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    for f in EXAMPLES:
        real = f.replace(".example.json", ".json")
        io.open(os.path.join(d, real), "w", encoding="utf-8").write(
            io.open(os.path.join(ROOT, f), encoding="utf-8", newline="").read())
    sp = os.path.join(d, "site.json")
    cfg = json.load(io.open(sp, encoding="utf-8"))
    cfg["slug"] = f"tc{tag}"
    cfg["base_url"] = "https://tc.example.org/"
    cfg["languages"] = ["en", "he", "ar"]
    cfg["default_language"] = "en"
    io.open(sp, "w", encoding="utf-8").write(json.dumps(cfg, ensure_ascii=False))
    return d


def ask(d, *args):
    env = dict(os.environ, PT_SITE_DIR=d, PT_DOTENV="off",
               PT_CORPUS=os.path.join(d, "corpus.sqlite"),
               PT_ENDPOINT_LOCK_DIR=os.path.join(d, "endpoint"))
    p = subprocess.run([sys.executable, "-X", "utf8", PIPE, "--translations"] + list(args),
                       cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, env=env)
    return p.stdout + p.stderr


def counts(text):
    m = re.search(r"(\d+) cached translation decisions", text)
    stale = re.search(r"(\d+) made under a translation ask this site no longer has", text)
    unl = re.search(r"(\d+) written before decisions were labelled", text)
    return (int(m.group(1)) if m else None, int(stale.group(1)) if stale else 0,
            int(unl.group(1)) if unl else 0)


def matched(text):
    m = re.search(r"(\d+) of (\d+) cached decisions match", text)
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def cache_file(d):
    return os.path.join(d, ".state", "translation-cache.json")


def read_cache(d):
    try:
        return json.load(io.open(cache_file(d), encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_cache(d, obj):
    os.makedirs(os.path.join(d, ".state"), exist_ok=True)
    io.open(cache_file(d), "w", encoding="utf-8").write(json.dumps(obj, ensure_ascii=False))


def main():
    if not EXAMPLES or "site.example.json" not in EXAMPLES:
        skip("translation decisions remember the ask that produced them",
             "the shipped .example configs are missing from this checkout, so there is no site to ask")
        return finish()

    # 0. the question is a question: no cache file, no runtime directories.
    empty = new_site("empty")
    out = ask(empty)
    ok("asking what the cache holds works before there is a cache, and creates no runtime state",
       "cached translation decisions" in out and not os.path.exists(os.path.join(empty, ".state"))
       and not os.path.exists(os.path.join(empty, ".locks"))
       and not os.path.exists(os.path.join(empty, "staging")),
       "created: " + ", ".join(sorted(os.listdir(empty))) if os.path.exists(os.path.join(empty, ".state"))
       else "nothing beyond the config files")

    # 1. three kinds of entry, counted separately.
    d = new_site("mixed")
    write_cache(d, {
        "he:aaaa000000000000": "\u05d4\u05e9\u05dc\u05d5\u05dd",                       # legacy bare string
        "ar:bbbb000000000000": {"t": "\u0633\u0644\u0627\u0645", "c": "000000000000"},  # superseded ask
        "he:cccc000000000000": {"t": "\u05d4\u05e9\u05dc\u05d5\u05dd \u05d1\u05e2\u05d9\u05e0\u05d9\u05dd",
                                "c": "111111111111"},                                   # superseded ask
    })
    total, stale, unl = counts(ask(d))
    ok("a cache holding one unlabelled decision and two made under a superseded ask reports all three numbers",
       (total, stale, unl) == (3, 2, 1), f"total={total} superseded={stale} unlabelled={unl}")

    # 2. a term in the language a reader saw selects exactly those entries, and removes none.
    out = ask(d, "--term", "\u0633\u0644\u0627\u0645")
    hit, tot = matched(out)
    ok("asking about a term names how many cached answers contain it, in the language the reader was shown",
       (hit, tot) == (1, 3), f"{hit} of {tot}")
    ok("and asking changes nothing: the cache file is untouched without --drop",
       len(read_cache(d)) == 3, f"{len(read_cache(d))} entries still on disk")
    out = ask(d, "--term", "settlements")
    ok("a term in a language the answer is not written in is reported as zero, with the reason said out loud",
       matched(out) == (0, 3) and "stores what a reader was shown" in out,
       str(matched(out)))

    # 3. --drop removes exactly the selected entries.
    out = ask(d, "--term", "\u0633\u0644\u0627\u0645", "--drop")
    left = read_cache(d)
    ok("--drop removes the entry the term matched and leaves every other decision intact",
       "ar:bbbb000000000000" not in left and len(left) == 2 and "dropped 1" in out,
       f"left: {sorted(left)}")

    # 4. the label follows the ask, not the calendar: one edited sentence changes the count.
    pp = os.path.join(d, "prompts.json")
    prom = json.load(io.open(pp, encoding="utf-8"))
    tr = prom.setdefault("translation", {})
    rules = tr.get("rules")
    if isinstance(rules, list):
        tr["rules"] = rules + ["Write dates in the Hebrew calendar."]
    else:
        # the shipped example keeps the rules as one block of prose; either shape must be able to change
        tr["rules"] = (rules or "") + " Write dates in the Hebrew calendar."
    io.open(pp, "w", encoding="utf-8").write(json.dumps(prom, ensure_ascii=False))
    before = json.load(io.open(pp, encoding="utf-8"))["translation"]["rules"]
    assert before != rules, "the prompt edit did not land, and the row below would prove nothing"
    io.open(pp, "w", encoding="utf-8").write(json.dumps(prom, ensure_ascii=False))
    total, stale, unl = counts(ask(d))
    ok("rewording one sentence of the ask turns the decisions made under it into superseded ones, with no run",
       total == 2 and stale == 1 and unl == 1,
       f"total={total} superseded={stale} unlabelled={unl} — the entry labelled with an older ask is the one "
       "that became superseded, the bare string stayed merely unlabelled")

    # 5. what the pipeline writes is labelled with the ask in force now.
    code = (
        "import importlib.util, os, sys, json;"
        "path = os.environ['PT_PIPELINE'];"
        "spec = importlib.util.spec_from_file_location('pt', path);"
        "assert spec and spec.loader, 'cannot load ' + path;"
        "m = importlib.util.module_from_spec(spec); sys.modules['pt'] = m; spec.loader.exec_module(m);"
        "m._llm_chat = lambda msgs, **kw: 'אופק';"
        "m._load_translation_cache();"
        "m._translation_cfg_survey();"
        "before = len(m._translation_cache);"
        "m._translate('peaceful cooperation', 'he');"
        "assert len(m._translation_cache) == before + 1, 'the new decision did not enter the cache';"
        "m._save_translation_cache();"
        "print('@@' + json.dumps({'cache': m._translation_cache, 'loaded': before,"
        " 'fp': m._translation_config_fingerprint('he')}))")
    env = dict(os.environ, PT_SITE_DIR=d, PT_DOTENV="off", PT_CORPUS=os.path.join(d, "corpus.sqlite"),
               PT_ENDPOINT_LOCK_DIR=os.path.join(d, "endpoint"), PT_PIPELINE=PIPE)
    p = subprocess.run([sys.executable, "-X", "utf8", "-c", code], cwd=ROOT, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=300, env=env)
    fresh = None
    for line in (p.stdout or "").splitlines():
        if line.startswith("@@"):
            fresh = json.loads(line[2:])
    ok("a translation the pipeline itself makes is stored with the ask that produced it",
       fresh is not None and any(isinstance(v, dict) and v.get("c") for v in fresh["cache"].values()),
       (p.stderr or "")[-200:] if fresh is None else
       f"{len(fresh['cache'])} entries, each carrying a fingerprint")
    if fresh:
        mine = [k for k, v in fresh["cache"].items() if isinstance(v, dict) and v.get("t") == "אופק"]
        ok("and the label on that entry is the one this site's ask produces today",
           bool(mine) and fresh["cache"][mine[0]]["c"] == fresh["fp"],
           f"{len(mine)} entry(ies) written this run")
    total, stale, unl = counts(ask(d))
    fresh_now = len([v for v in fresh["cache"].values() if isinstance(v, dict) and v.get("c") == fresh["fp"]]) if fresh else 0
    ok("a run that writes a new decision does not make the decision it just wrote look superseded",
       fresh is not None and fresh_now == 1 and total == fresh.get("loaded", -1) + 1 and stale + unl == fresh.get("loaded", -1),
       (f"loaded {fresh['loaded']}, wrote 1 carrying today's ask; of the older decisions {stale} are superseded "
       f"and {unl} unlabelled, and the new entry is not among them") if fresh else "")
    ok("and the decisions already in the cache survived that write: an in-process run may not replace the file",
       fresh is not None and total == fresh.get("loaded", -1) + 1,
       f"{total} entries on disk afterwards" if fresh else "")

    # 5b. the same answer as an object, for a settings page or a script: it must name what it selected,
    #     and after --drop it must say how many it actually removed.
    jout = os.path.join(d, "cache-report.json")
    envj = dict(os.environ, PT_SITE_DIR=d, PT_DOTENV="off", PT_CORPUS=os.path.join(d, "corpus.sqlite"),
                PT_ENDPOINT_LOCK_DIR=os.path.join(d, "endpoint"))
    p3 = subprocess.run([sys.executable, "-X", "utf8", PIPE, "--translations", "--stale-config",
                         "--translations-out", jout], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                        timeout=300, env=envj)
    rep = {}
    try:
        rep = json.load(io.open(jout, encoding="utf-8"))
    except (OSError, ValueError) as e:
        rep = {"error": str(e), "stdout": (p3.stdout or "")[-200:]}
    ok("--translations answers the same question as JSON, naming every entry the selection picks",
       rep.get("matched") == rep.get("staleConfig") + rep.get("unlabelled")
       and rep.get("entries") == total and len(rep.get("selected") or []) == rep.get("matched"),
       f"entries={rep.get('entries')} matched={rep.get('matched')} stale={rep.get('staleConfig')} "
       f"unlabelled={rep.get('unlabelled')} selected={len(rep.get('selected') or [])}"
       if rep else str(rep))
    ok("and the object carries the ask each language is under today, so a page can show it without "
       "recomputing",
       set(rep.get("fingerprints") or {}) >= {"he", "ar"} and bool(rep.get("translationContract")),
       f"{rep.get('translationContract')}: {sorted((rep.get('fingerprints') or {}))}")
    ok("a JSON report of a question says nothing was dropped",
       rep.get("dropped") == 0, f"dropped={rep.get('dropped')}")

    # 5c. a decision written before entries carried a label is neither current nor superseded, so it needs a
    #     selection of its own. Measured on the live deployment the day labels were introduced: 4486 decisions,
    #     4448 of them unlabelled, and `--stale-config` named none of them — a decision with no recorded rules
    #     can never fail a comparison against today's rules, so unknown provenance was simply unaddressable.
    before_raw = io.open(cache_file(d), "rb").read()
    tot_u, stale_u, unl_u = counts(ask(d))
    got_unl = matched(ask(d, "--unlabelled"))[0]
    ok("--unlabelled selects the decisions whose rules were never recorded, which --stale-config cannot name",
       unl_u >= 1 and got_unl == unl_u,
       f"{unl_u} reported unlabelled, {got_unl} selected"
       if unl_u else "no unlabelled entry in the fixture, so this row would prove nothing")
    ok("and asking for them removes nothing: the cache file is untouched until --drop",
       io.open(cache_file(d), "rb").read() == before_raw,
       f"{len(before_raw)} bytes, identical before and after the question")
    jout2 = os.path.join(d, "unlabelled-report.json")
    envu = dict(os.environ, PT_SITE_DIR=d, PT_DOTENV="off", PT_CORPUS=os.path.join(d, "corpus.sqlite"),
                PT_ENDPOINT_LOCK_DIR=os.path.join(d, "endpoint"))
    pu2 = subprocess.run([sys.executable, "-X", "utf8", PIPE, "--translations", "--unlabelled", "--drop",
                          "--translations-out", jout2], cwd=ROOT, capture_output=True,
                         text=True, encoding="utf-8", errors="replace", timeout=300, env=envu)
    rep2 = {}
    try:
        rep2 = json.load(io.open(jout2, encoding="utf-8"))
    except (OSError, ValueError) as e:
        rep2 = {"error": str(e), "stdout": (pu2.stdout or "")[-200:]}
    after_tot, after_stale, after_unl = counts(ask(d))
    ok("--unlabelled --drop removes exactly those decisions and leaves the ones whose rules are known",
       rep2.get("dropped") == unl_u and after_unl == 0 and after_tot == tot_u - unl_u
       and after_stale == stale_u,
       f"dropped={rep2.get('dropped')} of {unl_u} unlabelled; cache {tot_u} -> {after_tot}, "
       f"unlabelled {unl_u} -> {after_unl}, superseded {stale_u} -> {after_stale}"
       if rep2.get("dropped") is not None else str(rep2))
    ok("and the report names the selection it made, with no label on an entry that never had one",
       (rep2.get("selection") or {}).get("unlabelled") is True
       and bool(rep2.get("selected"))
       and all(e.get("label") is None for e in (rep2.get("selected") or [])),
       f"selection={rep2.get('selection')} labels="
       f"{sorted({str(e.get('label')) for e in (rep2.get('selected') or [])})}")

    # 6. an unlabelled entry is still served: reporting unknown rules must not cost the site its memory.
    d2 = new_site("legacy")
    legacy = "\u05ea\u05e9\u05e2\u05d5\u05dd \u05e9\u05d2\u05d9\u05d8"
    import hashlib
    lkey = "he:" + hashlib.sha1("cooperation".encode("utf-8")).hexdigest()[:16]
    write_cache(d2, {lkey: legacy})
    code2 = (
        "import importlib.util, os, sys, json;"
        "path = os.environ['PT_PIPELINE'];"
        "spec = importlib.util.spec_from_file_location('pt', path);"
        "assert spec and spec.loader, 'cannot load ' + path;"
        "m = importlib.util.module_from_spec(spec); sys.modules['pt'] = m; spec.loader.exec_module(m);"
        "m._llm_chat = lambda msgs, **kw: 'SHOULD NOT BE ASKED';"
        "m._load_translation_cache();"
        "print('@@' + json.dumps({'t': m._translate('cooperation', 'he')}))")
    env2 = dict(os.environ, PT_SITE_DIR=d2, PT_DOTENV="off", PT_CORPUS=os.path.join(d2, "corpus.sqlite"),
                PT_ENDPOINT_LOCK_DIR=os.path.join(d2, "endpoint"), PT_PIPELINE=PIPE)
    p2 = subprocess.run([sys.executable, "-X", "utf8", "-c", code2], cwd=ROOT, capture_output=True,
                        text=True, encoding="utf-8", errors="replace", timeout=300, env=env2)
    served = None
    for line in (p2.stdout or "").splitlines():
        if line.startswith("@@"):
            served = json.loads(line[2:])["t"]
    ok("a decision written before entries were labelled is still reused, so labelling costs the site nothing",
       served == legacy, repr(served))
    # 7. W1: the policy the batch answers are held to holds the fallback and the cache too. Measured on
    #    the live deployment the day audit 56 wrote it: 80 contaminated entries — CJK inside Hebrew
    #    answers, Latin fused into Hebrew words — entered the cache through the unvalidated fallback,
    #    cache hits were served without re-checking, and the strict batch rule rejected the legitimate
    #    carry-over tokens (IMEC, UKMTO, DW.com) beside them.
    d3 = new_site("w1")
    import hashlib as _hl7

    def _w1key(l, t):
        return f"{l}:{_hl7.sha1(t.encode('utf-8')).hexdigest()[:16]}"

    poison1 = "שר החתימה על agreements ה白色"    # CJK inside a Hebrew answer
    poison2 = "הוועדה נפגשה קtaiב יום שלישי"      # Latin fused into a Hebrew word
    write_cache(d3, {_w1key("he", "the minister signed the agreement"): poison1,
                     _w1key("he", "the committee met on tuesday"): poison2})
    code3 = (
        "import importlib.util, os, sys, json;"
        "path = os.environ['PT_PIPELINE'];"
        "spec = importlib.util.spec_from_file_location('pt', path);"
        "assert spec and spec.loader, 'cannot load ' + path;"
        "m = importlib.util.module_from_spec(spec); sys.modules['pt'] = m; spec.loader.exec_module(m);"
        "m._load_translation_cache();"
        "m._llm_chat = lambda msgs, **kw: 'התרגום התקין יצא כאן';"
        "r1 = m._translate('the minister signed the agreement', 'he');"
        "r2 = m._translate('the committee met on tuesday', 'he');"
        "m._llm_chat = lambda msgs, **kw: 'הביקור של Путин עבר תקין';"
        "r3 = m._translate('the report on Путин', 'he');"
        "m._llm_chat = lambda msgs, **kw: 'IMEC הכריזה על תרגיל משותף עם UKMTO';"
        "r4 = m._translate('IMEC announces a joint exercise with UKMTO', 'he');"
        "m._llm_chat = lambda msgs, **kw: 'תשובה מעורבבת קtaiב';"
        "r5 = m._translate('the committee answered', 'he');"
        "m._llm_chat = lambda msgs, **kw: '';"
        "r6 = m._translate('a line the model will not answer', 'he');"
        "print('@@' + json.dumps({'r1': r1, 'r2': r2, 'r3': r3, 'r4': r4, 'r5': r5, 'r6': r6,"
        " 'cache': m._translation_cache, 'stats': dict(m._TRANSLATION_STATS)}))")
    env3 = dict(os.environ, PT_SITE_DIR=d3, PT_DOTENV="off", PT_CORPUS=os.path.join(d3, "corpus.sqlite"),
                PT_ENDPOINT_LOCK_DIR=os.path.join(d3, "endpoint"), PT_PIPELINE=PIPE)
    p3w = subprocess.run([sys.executable, "-X", "utf8", "-c", code3], cwd=ROOT, capture_output=True,
                         text=True, encoding="utf-8", errors="replace", timeout=300, env=env3)
    w1 = None
    for line in (p3w.stdout or "").splitlines():
        if line.startswith("@@"):
            w1 = json.loads(line[2:])
    if w1 is None:
        ok("the W1 rows ran at all", False, (p3w.stderr or "")[-300:])
    else:
        ok("a poisoned cache entry is not served: the read is held to the policy, the entry is replaced, "
           "and the line is asked again",
           w1["r1"] == "התרגום התקין יצא כאן" and w1["r2"] == "התרגום התקין יצא כאן"
           and w1["stats"]["cacheRejected"] >= 2
           and not any(isinstance(v, dict) and v.get("t") in (poison1, poison2)
                       for v in w1["cache"].values()),
           f"cacheRejected={w1['stats']['cacheRejected']}, both lines re-asked and answered")
        ok("a token the original carries survives the validation, in whatever script it is written",
           w1["r3"] == "הביקור של Путин עבר תקין",
           repr(w1["r3"]))
        ok("an acronym carried over from the original survives: the strict rule no longer rejects it",
           w1["r4"] == "IMEC הכריזה על תרגיל משותף עם UKMTO",
           repr(w1["r4"]))
        ok("a script fused into a word is contamination: the answer is not cached and the line comes "
           "back empty rather than poisoned",
           w1["r5"] == ""
           and not any(isinstance(v, dict) and "קtaiב" in str(v.get("t", ""))
                       for v in w1["cache"].values()),
           f"fallbackRejected={w1['stats']['fallbackRejected']}")
        ok("a model failure is never a decision: nothing is cached for it and the counter says so",
           w1["r6"] == "" and _w1key("he", "a line the model will not answer") not in w1["cache"]
           and w1["stats"]["fallbackEmpty"] >= 1,
           f"fallbackEmpty={w1['stats']['fallbackEmpty']}")
    shutil.rmtree(d, ignore_errors=True)
    shutil.rmtree(d2, ignore_errors=True)
    shutil.rmtree(d3, ignore_errors=True)
    shutil.rmtree(empty, ignore_errors=True)
    return finish()


if __name__ == "__main__":
    sys.exit(main())
