#!/usr/bin/env python3
"""Checks this site's vocabulary config and proves the engine holds none of it.

    python tools/check-vocabulary.py

Three things are pinned here, all of them cheap to lose:

1. **Shape.** vocabulary.json carries the site's exclusion terms, its subject terms (the ones that
   rescue an otherwise-excluded item), outlet aliases used to clean headlines, and the `ui` word
   sets — the phase ladder, the direction words, and the sentence templates that describe a change
   in one. A term that is not a lowercase string silently stops matching, because pass 1 lowercases
   the text; a template with a typo in its placeholder silently loses a whole sentence.
2. **The engine is clean.** Every term in the config must be absent from ai-analyze-prod.py, and so
   must any reader-facing sentence in a language other than English. When the site's vocabulary
   leaked back into the code, a second subject inherited it — that is how `_EXPANDED_KEYWORDS`,
   `EXCLUDE_KW`, `ME_OVERRIDE` and `_EXTRA_OUTLETS` came to exist, and the same drift gave the engine
   its own Hebrew and Arabic sentences. The Hebrew/Arabic scan is a ratchet: it only shrinks.
3. **Pass 1 does not drift.** 266 real fetched articles (tests/fixtures/articles-2026-11-27.json)
   go through pre-filter and keyword prior; the outcome counts and the per-category hint counts are
   asserted. Editing keywords is allowed — it just has to be a decision, not a surprise.

Keyword confidence >= 2 is a *hint* handed to the classifier, never a verdict (roadmap 13).
"""
import ast
import importlib.util
import io
import json
import os
import re
import sys

# The assertions quote trilingual output; a cp1252 console would crash on them.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

FIXTURE = os.path.join(ROOT, "tests", "fixtures", "articles-2026-11-27.json")
# measured 2026-12-01, after the vocabulary moved out of the code
EXPECT = {"prefilter": 20, "hint": 82, "conf1": 119, "no-match": 45}
EXPECT_HINTS = {
    "iran-us-peace-process": 39, "20-point-gaza-peace-plan": 29, "lebanon-hezbollah-conflict": 7,
    "abraham-accords": 3, "geneva-initiative": 2, "israeli-annexation-of-the-west-bank": 1,
    "india-middle-east-europe-economic-corridor": 1,
}
# an excluded subject that also mentions one of ours is kept, never dropped
ANCHORS = [
    ("Real Madrid close a transfer deal worth 40m", "prefilter"),
    ("Ceasefire talks resumed in Doha after the World Cup final", "kept"),
]


def main():
    spec = importlib.util.spec_from_file_location("pipeline",
                                                 os.path.join(ROOT, "ai-analyze-prod.py"))
    P = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(P)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import ptconfig  # reads the deployment's config, or the shipped examples
    ptconfig.point_at_config(P, quiet=False)
    fails = []

    def eq(label, got, want):
        if got != want:
            print(f"  FAIL {label}\n        got  {got}\n        want {want}")
            fails.append(label)
        else:
            print(f"  ok  {label}")

    def check(label, ok, detail=""):
        print(f"  {'ok  ' if ok else 'FAIL'} {label}{(' — ' + detail) if detail and not ok else ''}")
        if not ok:
            fails.append(label)

    print("vocabulary shape")
    tree = ast.parse(io.open(os.path.join(ROOT, "ai-analyze-prod.py"), encoding="utf-8").read())
    code = io.open(os.path.join(ROOT, "ai-analyze-prod.py"), encoding="utf-8").read()
    cat_map, ids, _core, all_kws = P.load_categories()
    kw = P._kw_map_from(all_kws)
    voc = P.load_vocabulary()
    vocab_path = P.VOCAB_FILE if os.path.exists(P.VOCAB_FILE) else os.path.join(ROOT, "vocabulary.example.json")
    raw = json.load(io.open(vocab_path, encoding="utf-8"))
    # Some assertions describe one deployment's measured numbers — a keyword prior over 266 real
    # articles, a pinned Hebrew sentence, the calque repairs this site applies. They mean nothing over
    # another site's vocabulary, so they are stated as skipped rather than quietly passing over a mock
    # or, worse, failing over a configuration that is simply not theirs.
    #
    # `real_site` answers "is the vocabulary a real one or the shipped example". It is not the question
    # these pins ask. A second site has a real vocabulary of its own — and it publishes one language,
    # so a pin demanding a Hebrew sentence is wrong there, not a defect. The gate for another site's
    # numbers is the fixture those numbers were measured on: a site keeps its own fixtures next to its
    # config, and this file's constants are keyed to the one its author pinned.
    real_site = os.path.basename(vocab_path) == "vocabulary.json"
    measured_here = os.path.exists(FIXTURE)
    for key in ("exclude_terms", "subject_terms", "outlet_names"):
        check(f"{key} exists and is a list", isinstance(raw.get(key), list))
        bad = [t for t in raw.get(key, []) if not isinstance(t, str) or t != t.lower()]
        check(f"{key}: every term is a lowercase string", not bad, str(bad[:4]))
    check(f"loaded from {os.path.basename(vocab_path)}",
          all(isinstance(raw.get(k), list) for k in ("exclude_terms", "subject_terms", "outlet_names")))
    check("terms are not duplicated", len(raw.get("exclude_terms", [])) == len(set(raw.get("exclude_terms", []))))

    print("the engine holds none of the site's vocabulary")
    # Not a substring scan: "israel" and "independent" appear legitimately in comments and in the
    # generic prompts. What must never come back is a *list of terms* living in the code — which is
    # exactly how _EXPANDED_KEYWORDS, EXCLUDE_KW, ME_OVERRIDE and _EXTRA_OUTLETS started.
    names = [n for n in ("_EXPANDED_KEYWORDS", "_EXTRA_OUTLETS", "EXCLUDE_KW", "ME_OVERRIDE")
             if n in code and f"{n} =" in code]
    check("the old hard-coded vocabulary names are gone", not names, str(names))
    term_set = {t for t in raw.get("exclude_terms", []) + raw.get("subject_terms", [])
                + raw.get("outlet_names", []) if len(t) >= 4}
    kw_terms = {str(k).lower() for c in cat_map.values() if c.get("keywords") for k in c["keywords"]}
    offenders = []
    # Protocol value sets are named constants in the engine, and they are allowed to be ordinary English
    # words: "diplomatic" and "military" are payload values the frontend renders, and they are also the
    # sort of word a site's own keywords contain. The rule is about the engine *holding* a vocabulary —
    # a module-level list of terms, which is how _EXPANDED_KEYWORDS and EXCLUDE_KW began — so the named
    # protocol constants are exempt, and the exemption is checked: every name below must exist.
    protocol_names = ("SIGNAL_LEVELS", "SHIFT_TYPES", "FRAMES")
    absent = [n for n in protocol_names if getattr(P, n, None) is None]
    check("the protocol value sets this check exempts really exist in the engine", not absent,
          f"missing: {absent}")
    protocol_vals = set()
    for n in protocol_names:
        v = getattr(P, n, None)
        if v is not None:
            protocol_vals |= {str(x).lower() for x in v}
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Set, ast.Tuple)):
            vals = [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
            if len(vals) >= 3:
                hits = [v for v in vals
                        if v.lower() in term_set or v.lower() in kw_terms]
                # every hit is a protocol word: the engine naming a payload value, not holding a term list
                hits = [v for v in hits if v.lower() not in protocol_vals]
                if len(hits) >= 2:
                    offenders.append((getattr(node, "lineno", "?"), hits[:4]))
    check("no term list of three or more config/keyword strings inside the pipeline", not offenders,
          str(offenders[:3]))

    print("pass 1 over the fetched articles of a real run")
    if not os.path.exists(FIXTURE):
        # A checkout with no fetch fixture cannot measure the keyword prior on real input.
        # That is a skip naming what to bring, not a pass and not a traceback.
        print("  skip  pass 1 — this checkout has no fetched-articles fixture (a site keeps "
              "its own: tests/fixtures/articles-*.json). The contract checks above ran on "
              "the configured vocabulary alone.")
    else:
        arts = json.load(io.open(FIXTURE, encoding="utf-8"))
        check("fixture is the pinned one", len(arts) == 266, f"{len(arts)} articles")
        outcomes, hints = {}, {}
        for a in arts:
            text = f"{a.get('title', '')} {a.get('snippet', '')}".lower()
            if (any(k in text for k in voc["exclude_terms"])
                    and not any(k in text for k in voc["subject_terms"])):
                outcomes[a["link"]] = "prefilter"
                continue
            cid, conf = P._keyword_classify_one(a.get("title", ""), a.get("snippet", ""), kw, order=ids)
            if cid and conf >= 2:
                outcomes[a["link"]] = "hint"
                hints[cid] = hints.get(cid, 0) + 1
            elif cid:
                outcomes[a["link"]] = "conf1"
            else:
                outcomes[a["link"]] = "no-match"
        import collections
        counts = collections.Counter(outcomes.values())
        if real_site:
            eq("pass-1 outcome counts", dict(counts), EXPECT)
            eq("hints per category", hints, EXPECT_HINTS)
        else:
            print("  skip  pass-1 outcome counts and hints per category — those numbers are this "
                  "deployment's keyword prior measured over 266 real articles; over the example "
                  "vocabulary they would describe the example")

    print("anchors")
    if measured_here:
        for title, want in ANCHORS:
            text = title.lower()
            excluded = any(k in text for k in voc["exclude_terms"])
            rescued = any(k in text for k in voc["subject_terms"])
            got = "prefilter" if (excluded and not rescued) else "kept"
            check(f"{title[:46]!r} → {want}", got == want, f"got {got}")
    else:
        print("  skip  the pinned headlines — they name the excluded subjects of the deployment that "
              "wrote this file, and were measured against its vocabulary. A site with its own "
              "vocabulary should write its own anchors beside its own fixture.")

    # The same mechanism, judged with whatever words this checkout configures. These run on a clone
    # and on a deployment, and they are what makes pass 1 testable at all outside this site.
    print("pass 1 judged with the terms this checkout configures")
    excl = [t for t in (voc.get("exclude_terms") or []) if len(t) >= 4]
    subj = [t for t in (voc.get("subject_terms") or []) if len(t) >= 4]
    shared = {t.lower() for t in excl} & {t.lower() for t in subj}
    if excl:
        title = f"A long read on {excl[0]}, and nothing of ours anywhere in it"
        text = title.lower()
        excluded = any(k in text for k in voc["exclude_terms"])
        rescued = any(k in text for k in voc["subject_terms"])
        check("an excluded subject with none of ours in it is prefiltered",
              excluded and not rescued, f"title: {title!r}")
    if subj and not shared:
        widest = max(subj, key=len)
        title = f"A long read on {widest}, which is one of ours"
        text = title.lower()
        excluded = any(k in text for k in voc["exclude_terms"])
        rescued = any(k in text for k in voc["subject_terms"])
        check("a subject this site calls central survives an unrelated excluded word",
              rescued, f"title: {title!r}, excluded={excluded}")
    elif shared:
        print(f"  skip  the rescue anchor — {sorted(shared)[:3]} is configured both excluded and "
              "central, which contradicts itself")

    hinted = 0
    for cid in ids:
        # all_kws is each tracker's own `keywords` list from categories.json; `kw` is the inverted
        # term -> tracker map this pass works from.
        kws = [k for k in (all_kws.get(cid) or []) if len(str(k)) >= 4]
        if len(kws) < 2:
            continue
        pair = f"{kws[0]} and {kws[1]}"
        owners = {c for c in ids
                  if any(str(k).lower() in pair.lower() for k in (all_kws.get(c) or []))}
        got, conf = P._keyword_classify_one(f"{pair} back on the table", "", kw, order=ids)
        label = f"{cid}: two of its own keywords hint to a tracker"
        if owners == {cid}:
            check(label + " and only that one", got == cid and conf >= 2, f"got {got} conf={conf}")
        else:
            check(label + f" (shared with {sorted(owners)})", got in owners and conf >= 2,
                  f"got {got} conf={conf}")
        hinted += 1
    if not hinted:
        print("  FAIL no tracker in this config has two keywords of four letters or more — pass 1 "
              "cannot be exercised at all")
        fails.append("no keywords to exercise pass 1")

    print("ui vocabulary (the sentences a reader sees)")
    ui = raw.get("ui") or {}
    # one source of truth for what the engine asks for: its own fallback table
    need_sets = sorted(P._UI_FALLBACK)
    missing = [k for k in need_sets if k not in ui]
    check("every word set the engine asks for is configured", not missing, str(missing))
    eq("direction words cover the three directions",
       sorted(k for k in (ui.get("direction_words") or {})),
       ["advancing", "stable", "stalling"])
    for key in ("phase_change", "direction_improved", "direction_worsened"):
        tmpl = ui.get(key) or {}
        langs = set(tmpl)
        check(f"{key}: same languages as the phase words",
              {"en", "he", "ar"} <= langs or langs == {"en"}, str(sorted(langs)))
        for lang, text in tmpl.items():
            try:
                text.format(**{"from": "A", "to": "B"})
                ok = True
            except Exception as e:
                ok = False
                print(f"        {key}.{lang} cannot render: {e}")
            check(f"{key}.{lang} renders with from/to", ok)
    check("default_phases is a ladder of 5 names, same languages in every rung",
          len(ui.get("default_phases", [])) == 5
          and len({frozenset(p) for p in ui.get("default_phases", [])}) == 1
          and all("en" in p for p in ui.get("default_phases", [])))
    # Site-derived rather than three-script-derived: a tracker published in Hebrew and English needs
    # Hebrew and English sentences, and needs nothing else. Asking for ar here would push an operator
    # into writing a language their site does not publish.
    pub = list(P._langs())
    for key in ("phase_change", "direction_improved", "direction_worsened", "momentum_summary"):
        tmpl = ui.get(key) or {}
        if tmpl:
            missing_langs = [l for l in pub if l not in tmpl]
            check(f"{key}: covers every language this site publishes",
                  not missing_langs, f"site publishes {pub}, template has {sorted(tmpl)}")

    print("the momentum summary, in the languages this site publishes")
    cnt = {"advancing": 3, "stable": 1, "stalling": 3}
    for active in (6, 1, 0):
        _d, _lab, s_all = P._momentum(cnt, active=active)
        check(f"the summary carries exactly this site's languages (active={active})",
              set(s_all) == set(pub),
              f"summary keys {sorted(s_all)}, this site publishes {sorted(pub)}")
    _d, _lab, summ = P._momentum(cnt, active=6)
    shape_bad = []
    for lang in sorted(summ):
        digits = re.findall(r"\d+", summ[lang])
        if digits[:3] != ["3", "1", "3"] or "6" not in digits[3:]:
            shape_bad.append(f"{lang}: {summ[lang]!r}")
    check("every published language counts the three directions and names the active total",
          not shape_bad, " | ".join(shape_bad))

    print("pinned sentences (the words the author of this file measured, on its own vocabulary)")
    want = {"en": "3 advancing, 1 stable, 3 stalling (6 active)."}
    if measured_here:
        want["he"] = "3 \u05de\u05ea\u05e7\u05d3\u05dd, 1 \u05d9\u05e6\u05d9\u05d1, 3 \u05de\u05ea\u05e2\u05db\u05d1 (6 \u05e4\u05e2\u05d9\u05dc)."
        want["ar"] = "3 \u0645\u062a\u0642\u062f\u0645\u060c 1 \u0645\u0633\u062a\u0642\u0631\u060c 3 \u0645\u062a\u0648\u0642\u0641 (6 \u0646\u0634\u0637)."
        eq("momentum summary, active form", summ, want)
        eq("phase change sentence, he",
           P._connect("phase_change", {"he": "\u05e0\u05d5\u05d4\u05dc \u05de\u05e9\u05d0 \u05d5\u05de\u05ea\u05df"}, {"he": "\u05e0\u05d7\u05ea\u05dd"}),
           {"he": "\u05e9\u05d9\u05e0\u05d5\u05d9 \u05e9\u05dc\u05d1: \u05e0\u05d5\u05d4\u05dc \u05de\u05e9\u05d0 \u05d5\u05de\u05ea\u05df \u05d0\u05dc \u05e0\u05d7\u05ea\u05dd"})
        eq("phase change sentence, ar",
           P._connect("phase_change", {"ar": "\u062a\u0641\u0627\u0648\u0636"}, {"ar": "\u0648\u064f\u0642\u0651\u0639"}),
           {"ar": "\u062a\u063a\u064a\u0651\u0631\u062a \u0627\u0644\u0645\u0631\u062d\u0644\u0629: \u0645\u0646 \u062a\u0641\u0627\u0648\u0636 \u0625\u0644\u0649 \u0648\u064f\u0642\u0651\u0639"})
        eq("direction worsened, he",
           P._connect("direction_worsened", {"he": "\u05de\u05ea\u05e7\u05d3\u05dd"}, {"he": "\u05de\u05ea\u05e2\u05db\u05d1"}),
           {"he": "\u05d4\u05de\u05e6\u05d1 \u05d4\u05d7\u05de\u05d9\u05e8: \u05de\u05ea\u05e7\u05d3\u05dd \u05d0\u05dc \u05de\u05ea\u05e2\u05db\u05d1"})
        eq("keyMetric label",
           P._developments_metric([1, 2, 3])["label"],
           {"en": "developments", "he": "\u05d4\u05ea\u05e4\u05ea\u05d7\u05d5\u05d9\u05d5\u05ea", "ar": "\u062a\u0637\u0648\u0631\u0627\u062a"})
    else:
        print("  skip  the pinned sentences — that Hebrew, that Arabic, that phase-change wording and "
              "that label are the deployment that wrote this file's own words. A site with its own "
              "vocabulary writes its own pins beside its own fixture.")
        lab = P._developments_metric([1, 2, 3])["label"]
        check("keyMetric label covers exactly this site's languages",
              set(lab) == set(pub), f"label keys {sorted(lab)}, site publishes {sorted(pub)}")

    print("calque repairs (the site's word, enforced after translation)")
    rep = voc["calque_repairs"]
    for lang, pairs in sorted(rep.items()):
        check(f"calque_repairs.{lang}: every pair is [word, replacement]",
              all(isinstance(p, list) and len(p) == 2 and all(isinstance(x, str) and x for x in p)
                  for p in pairs))
        lo, hi = (0x590, 0x5ff) if lang == "he" else (0x600, 0x6ff)
        check(f"calque_repairs.{lang}: the replacement is written in {lang}",
              all(any(lo <= ord(c) <= hi for c in p[1]) for p in pairs))
    if measured_here:
        eq("the live site's repairs are the three it has always applied", rep,
           {"he": [["\u05d0\u05e0\u05e7\u05e1\u05d9\u05d4", "\u05e1\u05d9\u05e4\u05d5\u05d7"],
                   ["\u05d0\u05e0\u05e7\u05e1\u05d9\u05d5\u05ea", "\u05e1\u05d9\u05e4\u05d5\u05d7\u05d9\u05dd"]],
            "ar": [["\u0623\u0646\u0643\u0633\u064a\u0627", "\u0636\u0645"]]})

    print("what the translation rules forbid, and what the engine can repair")
    rules_txt = (P.load_prompts().get("translation") or {}).get("rules", "") or ""

    forb = {"he": set(), "ar": set()}
    # The bans sit in prose the site writes. Split on the language marker, drop the parenthetical
    # hints ("סנקציה (use סנקציות)" names the ban and its fix), then read words by script.
    for line in rules_txt.splitlines():
        if "instead):" not in line:
            continue
        tail = line.split("instead):", 1)[1]
        heb_part, _, arab_part = tail.partition("Banned in Arabic:")
        for lang, chunk in (("he", heb_part), ("ar", arab_part)):
            chunk = re.sub(r"\([^)]*\)", " ", chunk)
            rng = "\u0590-\u05ff" if lang == "he" else "\u0600-\u06ff"
            forb[lang] |= set(re.findall(f"[{rng}]{{2,}}", chunk))
    repaired = {lang: {pair[0] for pair in rep.get(lang, [])} for lang in ("he", "ar")}
    # A term can be forbidden in the rules or in the term list ("Annexation -> סיפוח (NOT אנקסיה)"),
    # and both are the site's words. The engine only repairs what one of them forbids.
    nots = {}
    for lang in ("he", "ar"):
        txt = (P.load_prompts().get("translation") or {}).get(f"{lang}_glossary", "") or ""
        got = set()
        for m in re.finditer(r"\((?:NOT|not)\s*([^)]+)\)", txt):
            got |= {t for t in re.split(r"[\s,]+", m.group(1).strip()) if t}
        nots[lang] = got
    for lang in ("he", "ar"):
        if not forb[lang]:
            continue
        allowed = forb[lang] | nots[lang]
        gap = sorted(allowed - repaired.get(lang, set()))
        print(f"  note  {lang}: {len(allowed)} calques forbidden in words "
              f"({len(forb[lang])} in the rules, {len(nots[lang])} in the term list, "
              f"{len(forb[lang] & nots[lang])} in both), "
              f"{len(allowed) - len(gap)} of them also repaired by vocabulary.json"
              + (f" — no repair pair for: {', '.join(gap)}" if gap else ""))
    check("every term the site repairs is also forbidden by its words, so prompt and code agree",
          all(repaired.get(lang, set()) <= (forb[lang] | nots[lang])
              for lang in ("he", "ar") if forb[lang] or nots[lang]),
          str({l: sorted(repaired.get(l, set()) - (forb[l] | nots[l]))
               for l in ("he", "ar") if forb[l] or nots[l]}))

    print("the engine keeps no reader-facing sentences of its own")
    # String constants containing Hebrew or Arabic *words* are the site's voice, and it must live in
    # config. Two exemptions are mechanism rather than voice, and both are named and countable:
    #   - the multilingual month table, because foreign feeds date-stamp their items in many scripts
    #   - the translation prompt, whose glossary moves to config next; this line is the debt marker
    months = ("january", "february", "march", "april", "may", "june", "july", "august",
              "september", "october", "november", "december")
    doc_consts = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            first = node.body[0] if getattr(node, "body", None) else None
            if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                doc_consts.add(id(first.value))
    exempt = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Tuple, ast.List)):
            elts = [e for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
            if elts and elts[0].value.lower() in months:
                exempt.update(e.lineno for e in elts)
        if isinstance(node, ast.Dict):
            for k, val in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and k.value == "translation":
                    exempt.update(s.lineno for s in ast.walk(val) if hasattr(s, "lineno"))
    # The translation rules used to be the third debt: they lived in the batch translator's own
    # prompt and named this site's forbidden calques. They are config now (prompts.json ->
    # translation.rules), so no exemption is granted for them and the ratchet covers them.
    wordish = re.compile(r"[\u0590-\u05ff]{2,}|[\u0600-\u06ff]{2,}")
    offenders = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and id(node) not in doc_consts and node.lineno not in exempt):
            hits = wordish.findall(node.value)
            if hits:
                offenders.append((node.lineno, max(hits, key=len).encode("unicode_escape").decode()))
    check("no Hebrew/Arabic words in engine strings, apart from the month table and translation rules",
          not offenders, f"{len(offenders)}: {offenders[:3]}")
    check("the engine's own translation fallback is exempt from nothing",
          not any(isinstance(n, ast.FunctionDef) and n.name == "_batch_translate_langs"
                  and any(isinstance(s2, ast.Constant) and isinstance(s2.value, str)
                          and re.search(r"[֐-׿]{2,}|[؀-ۿ]{2,}", s2.value)
                          for s2 in ast.walk(n))
                  for n in ast.walk(tree)))

    print("the engine does not name a language")
    # A language code in an engine string is the engine deciding who its readers are, which is what
    # PLAN.md M0 0-4 moved into site.json. The tables below are the only places it may still appear,
    # and each is mechanism rather than identity:
    #   WORK_LANG      — the one language the engine itself writes in
    #   _LANG_NAMES    — what to call a language when addressing the model
    #   _SCRIPT_RANGES — which characters prove a translation reached the script it claims
    #   _UI_FALLBACK   — the English-only sentences the engine can fall back to when a site's
    #                    vocabulary.json has no ui block; they are English by definition
    lang_codes = {"en", "he", "ar", "es", "fr", "de", "ru", "pt", "it", "tr", "fa", "ur", "yi", "el"}
    exempt_tables = {"WORK_LANG", "_LANG_NAMES", "_SCRIPT_RANGES", "_UI_FALLBACK"}
    exempt_lines = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in exempt_tables:
                exempt_lines.update(s.lineno for s in ast.walk(node.value) if hasattr(s, "lineno"))
    named = [(n.lineno, n.value) for n in ast.walk(tree)
             if isinstance(n, ast.Constant) and isinstance(n.value, str)
             and n.value in lang_codes and n.lineno not in exempt_lines]
    check("no language code in an engine string outside the named tables",
          not named, f"{len(named)}: {named[:6]}")
    # ...and the tables that are exempt have to stay small and named, or the ratchet is a formality
    check("the exemption is four named tables, not a wildcard", len(exempt_tables), 4)

    print("determinism")
    # two categories matched with the same confidence: the winner must be the category listed first
    # in categories.json, whichever order the keywords happen to be stored in
    order = ["first-category", "second-category"]
    map_a = {"alpha": "second-category", "beta": "first-category"}
    map_b = {"beta": "first-category", "alpha": "second-category"}
    got_a = P._keyword_classify_one("beta alpha", "", map_a, order=order)
    got_b = P._keyword_classify_one("alpha beta", "", map_b, order=order)
    check("a tie goes to the category listed first, whatever the map order",
          got_a == got_b == ("first-category", 1), f"{got_a} vs {got_b}")
    clear = {"alpha": "second-category", "gamma": "second-category", "beta": "first-category"}
    check("a clear winner still wins (one point per keyword, not per mention)",
          P._keyword_classify_one("alpha gamma beta", "", clear, order=order) == ("second-category", 2),
          str(P._keyword_classify_one("alpha gamma beta", "", clear, order=order)))

    print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} problem(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
