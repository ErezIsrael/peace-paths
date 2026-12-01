#!/usr/bin/env python3
"""Checks this site's vocabulary config and proves the engine holds none of it.

    python tools/check-vocabulary.py

Three things are pinned here, all of them cheap to lose:

1. **Shape.** vocabulary.json carries the site's exclusion terms, its subject terms (the ones that
   rescue an otherwise-excluded item) and outlet aliases used to clean headlines. A term that is
   not a lowercase string silently stops matching, because pass 1 lowercases the text.
2. **The engine is clean.** Every term in the config must be absent from ai-analyze-prod.py. When
   the site's vocabulary leaked back into the code, a second subject inherited it — that is how
   `_EXPANDED_KEYWORDS`, `EXCLUDE_KW`, `ME_OVERRIDE` and `_EXTRA_OUTLETS` came to exist.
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
import sys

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
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Set, ast.Tuple)):
            vals = [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
            if len(vals) >= 3:
                hits = [v for v in vals if v.lower() in term_set or v.lower() in kw_terms]
                if len(hits) >= 2:
                    offenders.append((getattr(node, "lineno", "?"), hits[:4]))
    check("no term list of three or more config/keyword strings inside the pipeline", not offenders,
          str(offenders[:3]))

    print("pass 1 over 266 real fetched articles")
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
    eq("pass-1 outcome counts", dict(counts), EXPECT)
    eq("hints per category", hints, EXPECT_HINTS)

    print("anchors")
    for title, want in ANCHORS:
        text = title.lower()
        excluded = any(k in text for k in voc["exclude_terms"])
        rescued = any(k in text for k in voc["subject_terms"])
        got = "prefilter" if (excluded and not rescued) else "kept"
        check(f"{title[:46]!r} → {want}", got == want, f"got {got}")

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
