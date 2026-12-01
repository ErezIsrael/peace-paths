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
import importlib.util
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)


def load_pipeline():
    spec = importlib.util.spec_from_file_location(
        "pipeline", os.path.join(ROOT, "ai-analyze-prod.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FEAT = [
    {"title": "Plan adopted by cabinet", "tier": "initiative", "type": "reporting"},
    {"title": "Fresh strikes on the capital", "tier": "context", "type": "reporting"},
    {"title": "What the plan means", "tier": "initiative", "type": "opinion"},
    {"title": "Aid convoy blocked", "tier": "context", "type": "reporting"},
]


def main():
    P = load_pipeline()
    fails = []

    def check(name, got, want):
        ok = got == want
        print(f"  {'ok ' if ok else 'FAIL'} {name}")
        if not ok:
            print(f"        got  {got}\n        want {want}")
            fails.append(name)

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
        "narrative_select": ["SOLUTION_NAME", "CURRENT_PHASE", "PHASE_INDEX",
                             "PHASE_COUNT", "DIRECTION", "EVENTS_TEXT"],
        "narrative_prose": ["SOLUTION_NAME", "PREV_LONG_TERM", "MILESTONES_TEXT",
                            "WEEKLY_HISTORY_TEXT", "EVENTS_TEXT"],
        "research": ["CATEGORY_ID", "CATEGORY_NAME", "CATEGORY_DESCRIPTION",
                     "CATEGORY_PHASES", "CATEGORY_KEYWORDS", "ARTICLES_TEXT"],
        "taxonomy": ["CORE_BLOCK", "ARTICLES_TEXT"],
        "generate_category": ["CATEGORY_NAME"],
    }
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
        sources.append(("prompts.json", local_prompts))
    example_path = os.path.join(ROOT, "prompts.example.json")
    if os.path.exists(example_path):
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
            # kwargs are passed by name, so only the set matters, never the order they appear in
            fields = sorted(f for _, f, _, _ in string.Formatter().parse(prompts[key][field]) if f)
            check(f"{label} / {key}.{field} accepts exactly its placeholders",
                  fields, sorted(placeholders))
        if "translation" in prompts:
            check(f"{label} / translation has both glossaries",
                  sorted(prompts["translation"]), ["ar_glossary", "he_glossary"])

    print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} problem(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
