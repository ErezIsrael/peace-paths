#!/usr/bin/env python3
"""Checks the narrative and phase contracts without touching the LLM.

    python tools/check-narrative-contract.py

Every case below is a shape the model really produced on 2026-11-30, when 21 narrative
calls were measured against the live router: none returned keyEventIndices or
milestoneUpdates, each copied whole event objects back instead. The validators exist
because that failure is silent — the pipeline takes its own defaults, the milestone
timeline stops growing, and the page still looks fine.

Exit code 0 means every contract still holds.
"""
import contextlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)


def load_pipeline():
    spec = importlib.util.spec_from_file_location(
        "pipeline", os.path.join(ROOT, "ai-analyze-prod.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import ptconfig  # reads the deployment's config, or the shipped examples
    ptconfig.point_at_config(mod, quiet=True)
    return mod


def speak_in(mod, langs):
    """Give the engine under test a language list of its own.

    Everything below asks about text maps with more than one language in them — a shift description
    carrying `en`, `he` and `ar`, a marker scrubbed in each. What a site that publishes one language
    does is `tools/check-languages.py`'s business. Pinning the site here rather than reading the
    checkout's own means this checker says the same thing on a clone as on a deployment.
    """
    path = os.path.join(tempfile.mkdtemp(), "site.json")
    io.open(path, "w", encoding="utf-8").write(json.dumps(
        {"slug": "narrative-check", "name": "Narrative Check", "base_url": "https://example.test",
         "languages": langs, "default_language": langs[0]}))
    mod.SITE_FILE = path
    mod._SITE = None
    mod.load_site()
    return mod


FEAT = [
    {"title": "Plan adopted by cabinet", "tier": "initiative", "type": "reporting"},
    {"title": "Fresh strikes on the capital", "tier": "context", "type": "reporting"},
    {"title": "What the plan means", "tier": "initiative", "type": "opinion"},
    {"title": "Aid convoy blocked", "tier": "context", "type": "reporting"},
]


def main():
    P = load_pipeline()
    with contextlib.redirect_stdout(io.StringIO()):
        speak_in(P, ["en", "he", "ar"])
    fails = []

    def check(name, got, want):
        ok = got == want
        print(f"  {'ok ' if ok else 'FAIL'} {name}")
        if not ok:
            print(f"        got  {got}\n        want {want}")
            fails.append(name)

    def yes(label, ok, detail=""):
        print(f"  {'ok  ' if ok else 'FAIL'} {label}{(' — ' + detail) if detail and not ok else ''}")
        if not ok:
            fails.append(label)

    def has(name, problems, needle):
        hit = any(needle in p for p in problems)
        print(f"  {'ok ' if hit else 'FAIL'} {name}")
        if not hit:
            print(f"        problems: {problems}\n        wanted a problem containing: {needle!r}")
            fails.append(name)

    print("selection contract")
    # The exact shape the model produced in all 21 measured calls: materialised objects.
    ans, problems = P._validate_select(
        {"keyEvents": [{"title": "Plan adopted by cabinet", "link": "http://x"}],
         "keyOpinions": [{"quote": "What the plan means"}],
         "milestones": [{"date": "2026-11-20", "en": "...", "he": "...", "ar": "..."}],
         "weeklyHistory": []}, FEAT)
    check("materialised answer yields no usable key events", ans["keyEventIndices"], [])
    check("materialised answer yields no milestones", ans["milestoneUpdates"], [])
    has("materialised answer is reported as answering the wrong keys", problems, "not asked for")
    has("missing keyEventIndices is reported", problems, "keyEventIndices is missing")
    has("missing milestoneUpdates is reported", problems, "milestoneUpdates is missing")

    ans, problems = P._validate_select(
        {"keyEventIndices": [2, "3", 9, 1, 2, 4, 1], "keyOpinionIndices": ["two"],
         "milestoneUpdates": [{"index": 2, "date": "2026-11-21", "en": "Strikes"},
                              {"index": 1, "date": "2026-11-20", "en": "Plan adopted"},
                              {"date": "2026-11-19", "en": "no index at all"},
                              {"index": 77, "en": "invented event"}]}, FEAT)
    check("numbers only, in range, de-duplicated, capped at 5", ans["keyEventIndices"], [2, 3, 1, 4])
    check("a non-numeric opinion index is dropped", ans["keyOpinionIndices"], [])
    check("a milestone on a [context] event is refused",
          [m["index"] for m in ans["milestoneUpdates"]], [1])
    has("the context-tier milestone is explained", problems, "not an [initiative] event")
    has("an out-of-range milestone is explained", problems, "outside 1..4")
    has("a milestone with no event is explained", problems, "names no event")
    has("a non-numeric index is explained", problems, "is not an event number")

    print("prose contract")
    long_ok = " ".join(["The initiative moved, stalled, and moved again through a long arc."] * 2)
    # 0 of 21 measured weekly reports carried a real date; they said "on Sunday".
    ans, problems = P._validate_prose(
        {"longTerm": long_ok,
         "weeklyHighlight": "On Sunday the cabinet met. On Monday the strikes resumed and "
                            "on Tuesday an aid convoy was blocked at the crossing again.",
         "shifts": []})
    has("weekday dating is rejected", problems, "no date written as YYYY-MM-DD")

    ans, problems = P._validate_prose(
        {"longTerm": "Too short.",
         "weeklyHighlight": " ".join(["The cabinet met on 2026-11-20 and then on 2026-11-23 it met again."] * 4),
         "shifts": [{"desc": {"en": "The [initiative] plan was adopted", "he": "ה'תוכנית' [context]",
                              "ar": "خطة signal=5"}, "type": "nonsense", "direction": "sideways",
                     "date": "2026-11-20T14:00:00Z"}] * 5})
    check("shifts capped at 3", len(ans["shifts"]), 3)
    has("too many shifts is reported", problems, "more than 3 shifts")
    has("too short a longTerm is reported", problems, "longTerm is missing or under 20 words")
    check("pipeline markers stripped from English",
          ans["shifts"][0]["desc"]["en"], "The plan was adopted")
    check("pipeline markers stripped from Hebrew",
          ans["shifts"][0]["desc"]["he"], "ה'תוכנית'")
    check("pipeline markers stripped from Arabic",
          ans["shifts"][0]["desc"]["ar"], "خطة")
    check("unknown shift type falls back to political", ans["shifts"][0]["type"], "political")
    check("unknown direction falls back to negative", ans["shifts"][0]["direction"], "negative")
    check("date truncated to a day", ans["shifts"][0]["date"], "2026-11-20")

    ans, problems = P._validate_prose({"longTerm": long_ok, "weeklyHighlight": 5, "shifts": {}})
    has("a non-string weekly is reported", problems, "weeklyHighlight is missing or under 30 words")
    has("a non-list shifts is reported", problems, "shifts is not a list")

    print("phase contract")
    allowed = {"geneva-initiative": 4, "abraham-accords": 3}
    check("valid phases kept", P._validate_phases(
        {"phases": {"geneva-initiative": 2, "abraham-accords": "3"}}, allowed)[0],
        {"geneva-initiative": 2, "abraham-accords": 3})
    phases, problems = P._validate_phases(
        {"phases": {"not-a-tracker": 1, "geneva-initiative": 9, "abraham-accords": "second"}}, allowed)
    check("nothing usable survives bad phases", phases, {})
    has("unknown tracker reported", problems, "not a tracker this site publishes")
    has("out-of-range phase reported", problems, "phase 9 is outside 0..4")
    has("non-numeric phase reported", problems, "'second' is not a phase number")
    phases, problems = P._validate_phases({"solution": {}}, allowed)
    has("missing phases key reported", problems, "no 'phases' object")
    phases, problems = P._validate_phases("a string", allowed)
    has("non-object answer reported", problems, "not a JSON object")

    print("prompt contract")
    # Which placeholders each prompt must accept is a fact about the code, not about taste: a
    # missing or renamed placeholder raises KeyError inside a running pipeline, usually at 2 a.m.
    want = {
        "classifier": ["CATEGORIES_BLOCK", "CATEGORY_IDS"],
        "article_user": ["TITLE", "SOURCE", "SOURCE_PROFILE", "SNIPPET"],
        "batch_user": ["BATCH_SIZE", "ARTICLES_TEXT", "CATEGORY_IDS"],
        "phases": ["SOLUTIONS_TEXT"],
        # STAGE_LINE is the one sentence that says where a tracker stands: a staged tracker is told
        # its rung, a facet is told it has none. The three older placeholders are still filled — a
        # site's own copy of this ask, written before frames existed, may keep using them.
        "narrative_select": ["SOLUTION_NAME", "STAGE_LINE", "CURRENT_PHASE", "PHASE_INDEX",
                             "PHASE_COUNT", "DIRECTION", "EVENTS_TEXT"],
        "narrative_prose": ["SOLUTION_NAME", "PREV_LONG_TERM", "MILESTONES_TEXT",
                            "WEEKLY_HISTORY_TEXT", "EVENTS_TEXT", "SHIFT_DESC"],
        "research": ["CATEGORY_ID", "CATEGORY_NAME", "CATEGORY_DESCRIPTION",
                     "CATEGORY_PHASES", "CATEGORY_KEYWORDS", "ARTICLES_TEXT"],
        "taxonomy": ["CORE_BLOCK", "ARTICLES_TEXT"],
        "generate_category": ["CATEGORY_NAME"],
        # the wizard asks this before a site exists: the subject and the probed headlines go in,
        # and the answer is checked against those same headlines afterwards
        "new_site_trackers": ["SUBJECT", "HEADLINES"],    }
    # Every prompt key the code actually reads must exist in the built-in defaults and in the
    # shipped example, and each prompt that goes through .format() must accept exactly the
    # placeholders the call site passes.
    import re
    import string
    code = io.open(os.path.join(ROOT, "ai-analyze-prod.py"), encoding="utf-8").read()
    used = sorted(set(re.findall(r'PROMPTS\["([a-z_]+)"\]', code)))
    check("the built-in prompts cover every key the code reads",
          sorted(set(P._DEFAULT_PROMPTS) & set(used)), used)

    def renders(label, prompts, key, field, placeholders):
        """A prompt that raises on .format() is a crash inside a live run, found here instead."""
        text = prompts[key][field]
        try:
            text.format(**{p: "x" for p in placeholders})
            return "ok"
        except Exception as e:
            print(f"  FAIL {label} / {key}.{field} cannot be rendered: {e}")
            fails.append(f"{label}:{key}:{field}:format")
            return None

    sources = [("built-in defaults", P._DEFAULT_PROMPTS)]
    local_prompts = P.load_prompts()
    if local_prompts is not P._DEFAULT_PROMPTS:
        sources.append((os.path.basename(P.PROMPTS_FILE), local_prompts))
    example_path = os.path.join(ROOT, "prompts.example.json")
    if os.path.exists(example_path) and os.path.abspath(example_path) != os.path.abspath(P.PROMPTS_FILE):
        with io.open(example_path, encoding="utf-8") as f:
            sources.append(("prompts.example.json", json.load(f)))
    for label, prompts in sources:
        for key, placeholders in want.items():
            # the classifier is a system prompt with no user turn; the call site puts the article
            # text in the user message and never formats it
            field = "system" if key == "classifier" else "user"
            if key not in prompts or field not in prompts[key]:
                print(f"  FAIL {label} is missing {key}.{field}")
                fails.append(f"{label}:{key}:{field}")
                continue
            if renders(label, prompts, key, field, placeholders) is None:
                continue
            # A prompt may ask for fewer of them than the call site passes (a site is free to drop a
            # section it has no use for), but it may not ask for a name the code never passes — that
            # is a KeyError inside a live run, usually at 2 a.m.
            fields = sorted(f for _, f, _, _ in string.Formatter().parse(prompts[key][field]) if f)
            unknown = [f for f in fields if f not in placeholders]
            check(f"{label} / {key}.{field} asks only for values the code passes", unknown, [])
            unused = [p for p in placeholders if p not in fields]
            if unused:
                print(f"  ok   {label} / {key}.{field} ignores {unused} (the code still passes them)")
        if "translation" in prompts:
            tr = prompts["translation"] or {}
            # Which term lists matter is the deployment's business: they are the languages the site
            # publishes, from site.json, not a pair written into this checker.
            want_gloss = [f"{l}_glossary" for l in P._target_langs()]
            have_keys = all(isinstance(tr.get(k), str) for k in want_gloss)
            yes(f"{label} / translation has a term list per published language "
                f"({', '.join(P._target_langs()) or 'none'})", have_keys, f"keys: {sorted(tr)}")
            if label != "built-in defaults":
                # the built-in glossaries are deliberately empty — the engine owns no vocabulary.
                # A real site config that leaves them empty gets no terms, and should say so.
                yes(f"{label} / translation term lists are not empty",
                    all(tr.get(k, "").strip() for k in want_gloss),
                    "a site with no term list will translate with the model's own vocabulary")
            for key in ("system", "rules", "user"):
                if key in tr:
                    yes(f"{label} / translation.{key} is real text",
                        isinstance(tr[key], str) and len(tr[key].strip()) > 40,
                        f"{type(tr[key]).__name__}, {len(str(tr[key]))} chars")
            if "user" in tr and isinstance(tr["user"], str):
                yes(f"{label} / translation.user sends the texts", "{input_json}" in tr["user"],
                    "a template without {input_json} would translate nothing at all")
                named = [f"{{{l}_glossary}}" for l in P._target_langs() if f"{{{l}_glossary}}" in tr["user"]]
                yes(f"{label} / translation.user shows a term list",
                    "{glossaries}" in tr["user"] or bool(named),
                    "the site's vocabulary would never reach the translator")

    print("the translation ask the mechanism assembles")
    P.PROMPTS = P.load_prompts()

    ix = '["A test line about a withdrawal.", "Another line."]'
    ask = P._translation_prompt(ix, "THE SITE'S TERM LIST")
    yes("the ask carries the texts themselves", ix in ask)
    yes("the ask carries the term list", "THE SITE'S TERM LIST" in ask)
    yes("the ask states the output shape in the codes this site's languages use",
        all(f'"{l}": [' in ask for l in P._target_langs()), f"targets: {P._target_langs()}")
    yes("the ask asks for exactly one rules section", ask.count("Rules:") == 1,
        f"{ask.count('Rules:')} occurrences")
    site_rules = P._translation_rules()
    yes("this site's rules reached the ask", site_rules in ask and len(site_rules) > 0)
    bare = load_pipeline()
    bare.PROMPTS = dict(bare._DEFAULT_PROMPTS)
    ask_bare = bare._translation_prompt(ix, "")
    scriptish = re.compile(r"[\u0590-\u05ff]{2,}|[\u0600-\u06ff]{2,}")
    yes("the built-in fallback rules hold no site vocabulary", not scriptish.search(ask_bare),
        scriptish.findall(ask_bare)[:4])
    yes("the fallback ask is shorter than a configured one", len(ask_bare) < len(ask),
        f"{len(ask_bare)} vs {len(ask)} chars")

    print("a kept phase label gets the site's terms, in the shape the payload really has")
    rep = P.load_vocabulary()["calque_repairs"]
    if rep.get("he") and rep.get("ar"):
        src_he, dst_he = rep["he"][0]
        src_ar, dst_ar = rep["ar"][0]
        sample = {"solutions": [{
            "name": {"en": "Annexation debate", "he": "shinui al " + src_he, "ar": ""},
            "phases": [{"en": "Annexation plan", "he": "tkhnit " + src_he, "ar": "khtt " + src_ar}],
            "events": [],
            "narrative": {"longTerm": {"en": "x", "he": "y", "ar": "z"},
                          "keyEvents": [], "keyOpinions": [], "shifts": []},
        }]}
        P._validate_and_fix_data(sample)
        ph = sample["solutions"][0]["phases"][0]
        yes("phase labels are flat {en, he, ar} dicts, the shape the published payload carries",
            sorted(ph) == ["ar", "en", "he"], str(sorted(ph)))
        yes("the Hebrew phase label no longer carries the forbidden term", src_he not in ph["he"],
            ph["he"])
        yes("the Arabic phase label no longer carries the forbidden term", src_ar not in ph["ar"],
            ph["ar"])
        yes("both labels carry the site's word instead", dst_he in ph["he"] and dst_ar in ph["ar"],
            f"{ph['he']} | {ph['ar']}")
        yes("the labels were not replaced by their English", ph["he"] != ph["en"] and ph["ar"] != ph["en"],
            f"{ph['he']} | {ph['ar']}")
    else:
        print("  skip  this site configures no calque_repairs, so there is no term to enforce")

    print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} problem(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
