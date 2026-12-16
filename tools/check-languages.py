#!/usr/bin/env python3
"""What a site's language list actually controls (PLAN.md M0 0-4).

Every case points the engine at a site.json of this checker's own and then asks the engine what it
does: which languages it translates into, what its translator asks the model for, and how many times
it reaches for the model at all. The milestone criterion is measurable — an English-only site must
publish with **zero** translation batches and no foreign-language fields — so it is tested here, not
asserted in a comment.

Run: python tools/check-languages.py
"""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

fails = []


def ok(name, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    if not cond:
        fails.append(name)


def eq(name, got, want):
    ok(name, got == want, f"{got!r}" if got != want else f"{got!r}")


def load_pipeline():
    spec = importlib.util.spec_from_file_location("pt_engine", os.path.join(ROOT, "ai-analyze-prod.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import ptconfig  # reads the deployment's config, or the shipped examples
    ptconfig.point_at_config(mod, quiet=True)
    return mod


def site(P, cfg):
    """Point the engine at a site.json of our own and let it read it for real, warnings and all."""
    d = tempfile.mkdtemp(prefix="pt-site-")
    path = os.path.join(d, "site.json")
    io.open(path, "w", encoding="utf-8").write(json.dumps(cfg, ensure_ascii=False))
    P.SITE_FILE = path
    P._SITE = None
    P._translation_cache = {}
    for key in list(P._TRANSLATION_STATS):
        P._TRANSLATION_STATS[key] = 0
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        P.load_site()
    P.PROMPTS = P.load_prompts() if not P.PROMPTS else P.PROMPTS
    return buf.getvalue()


def no_llm(P, why):
    """Any model call in these cases is the behaviour under test, so make it loud."""
    def boom(*a, **k):
        raise AssertionError(f"the engine asked the model when it should not have: {why}")
    P._llm_chat = boom


def main():
    print("an English-only site never asks the translator anything")
    P = load_pipeline()
    out = site(P, {"slug": "one", "name": "One Subject", "base_url": "https://one.example",
                   "languages": ["en"]})
    eq("the site publishes one language", P._langs(), ("en",))
    eq("so there is nothing to translate into", P._target_langs(), ())
    eq("and a reader-facing text carries one field", P._text_fields(), ("en",))
    no_llm(P, "a site that publishes only the language the engine writes in")
    got = P._batch_translate_langs(["A withdrawal began.", "Talks resumed."])
    eq("the translator returns text maps in the site's own languages",
       got, {"A withdrawal began.": {"en": "A withdrawal began."},
             "Talks resumed.": {"en": "Talks resumed."}})
    eq("and it ran no batch at all", P._TRANSLATION_STATS["batches"], 0)

    sol = {"id": "x", "name": "One Subject",
           "narrative": {"longTerm": "It began in spring.", "weeklyHighlight": "Nothing moved.",
                         "keyEvents": [{"title": "Talks resumed."}], "keyOpinions": [], "shifts": []},
           "events": [{"text": "A withdrawal began."}]}
    P._translate_narrative_fields([sol])
    ok("the narrative stage asked for nothing and changed nothing", isinstance(sol["narrative"]["longTerm"], str))
    P._translate_events_to_trilingual({"x": sol["events"]}, [])
    eq("event texts still became text maps, just single-language ones",
       sol["events"][0]["text"], {"en": "A withdrawal began."})
    P._localize_memory([sol])
    eq("the memory stage localised nothing either", P._TRANSLATION_STATS["batches"], 0)
    eq("the built-in narrative ask asks for the sentence once, in English",
       P._text_shape("sentence"), '{"en": "<one short sentence>"}')

    sample = {"solutions": [{"name": "Geneva", "phases": [{"en": "Announced"}],
                             "events": [{"text": {"en": "e"}}],
                             "narrative": {"longTerm": "x", "keyEvents": [],
                                           "keyOpinions": [], "shifts": []}}]}
    P._validate_and_fix_data(sample)
    fields = set(sample["solutions"][0]["name"]) | set(sample["solutions"][0]["phases"][0]) \
        | set(sample["solutions"][0]["events"][0]["text"]) | set(sample["solutions"][0]["narrative"]["longTerm"])
    eq("the validator invented no foreign-language field", fields, {"en"})
    eq("and it put the bare English sentence into a text map before publishing it",
       sample["solutions"][0]["narrative"]["longTerm"], {"en": "x"})
    meta = P._site_meta()
    eq("the payload declares one language", meta["languages"], ["en"])
    eq("and its default", meta["defaultLanguage"], "en")

    print("a site.json that says nothing about languages says one language, loudly")
    P2 = load_pipeline()
    out = site(P2, {"slug": "quiet", "name": "Quiet", "base_url": "https://quiet.example"})
    eq("it publishes one language", P2._langs(), ("en",))
    ok("and it says so on the console", "no 'languages'" in out, out.strip().splitlines()[-1][:90] if out else "(silent)")

    print("a site with languages the engine has never heard of")
    P3 = load_pipeline()
    site(P3, {"slug": "multi", "name": "Many Tongues", "base_url": "https://multi.example",
              "languages": ["en", "ru", "he"], "language_names": {"ru": "Russian"},
              "default_language": "ru"})
    eq("the targets follow the site, in its order", P3._target_langs(), ("ru", "he"))
    eq("the model is addressed by the names the site chose", P3._lang_name("ru"), "Russian")
    shape = P3._translation_shape()
    ok("the answer shape asks for an array per target", '"ru": [' in shape and '"he": [' in shape,
        shape.splitlines()[-1][:70])
    ok("and counts the targets, not the languages", "exactly two keys" in shape)
    eq("the ask names its two targets with the word it has always used for two",
       P3._translation_target_phrase(), "BOTH Russian and Hebrew")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        block = P3._translation_glossary_block()
    ok("a language the site publishes but never named terms for is reported",
       "Russian" in buf.getvalue(), buf.getvalue().strip()[:110])
    ok("the languages the site did name still reach the ask",
       all(f"{l}_glossary" in (json.dumps(P3.PROMPTS.get("translation"))) for l in ("he",)),
       "he term list present")
    answers = {"ru": ["отказ от плана"], "he": ["ביטול התוכנית"]}
    P3._llm_chat = lambda msgs, **k: dict(answers)
    got = P3._batch_translate_langs(["The plan was cancelled."])
    eq("one answer fills every published language",
       got, {"The plan was cancelled.": {"en": "The plan was cancelled.",
                                         "ru": "отказ от плана", "he": "ביטול התוכנית"}})
    eq("one call, not one per language", P3._TRANSLATION_STATS["batches"], 1)
    P3._llm_chat = lambda msgs, **k: {"ru": ["The plan was cancelled."], "he": ["The plan was cancelled."]}
    before = P3._TRANSLATION_STATS["singleFallbacks"]
    P3._batch_translate_langs(["A second line."])
    ok("an answer that copies the source is rejected per language, not accepted",
       P3._TRANSLATION_STATS["singleFallbacks"] - before == 2,
       f"+{P3._TRANSLATION_STATS['singleFallbacks'] - before}")
    ok("a quote between Cyrillic characters is repaired for a site that publishes Russian",
       P3._repair_json('{"a": "Росс"ии"}') == '{"a": "Росс\\"ии"}', P3._repair_json('{"a": "Росс"ии"}'))
    eq("the payload carries the site's own default", P3._site_meta()["defaultLanguage"], "ru")

    print("a site with four languages, where the ask has to count in English")
    P5 = load_pipeline()
    site(P5, {"slug": "four", "name": "Four Tongues", "base_url": "https://four.example",
              "languages": ["en", "he", "ru", "el"],
              "language_names": {"ru": "Russian", "el": "Greek"}})
    eq("three targets", P5._target_langs(), ("he", "ru", "el"))
    ok("the shape counts three", "exactly three keys" in P5._translation_shape())
    eq("and the ask stops saying BOTH", P5._translation_target_phrase(),
       "all of: Hebrew, Russian, Greek")
    P5._llm_chat = lambda msgs, **k: {"he": ["ביטול התוכנית"], "ru": ["отказ от плана"],
                                      "el": ["ακύρωση του σχεδίου"]}
    got5 = P5._batch_translate_langs(["The plan was cancelled."])
    eq("one answer fills all three published languages",
       got5, {"The plan was cancelled.": {"en": "The plan was cancelled.", "he": "ביטול התוכנית",
                                          "ru": "отказ от плана", "el": "ακύρωση του σχεδίου"}})
    ok("a Cyrillic line is not contamination for a site that publishes Russian",
       got5["The plan was cancelled."]["ru"] == "отказ от плана")
    P5._llm_chat = lambda msgs, **k: {"he": ["ביטול"], "ru": ["计划取消"], "el": ["ακύρωση"]}
    fallback = P5._batch_translate_langs(["A second line."])["A second line."]
    ok("a line in a script no language of this site's is written in is rejected per language",
       fallback["ru"] != "计划取消", f"ru came back as {fallback['ru']!r}")
    ok("the always-foreign ranges stand down for the script a declared language is written in",
       len(P5._foreign_ranges()) == 1, str(P5._foreign_ranges()))

    print("a site that publishes no English at all")
    P4 = load_pipeline()
    site(P4, {"slug": "not-english", "name": {"he": "ענין", "ar": "شأن"},
              "base_url": "https://notenglish.example", "languages": ["he", "ar"]})
    eq("it translates from the working language into both of its own", P4._target_langs(), ("he", "ar"))
    ok("the engine still keeps its working-language field internally",
       set(P4._text_map("text")) == {"en", "he", "ar"}, str(sorted(P4._text_map("text"))))
    eq("readers are offered only what the site publishes", P4._site_meta()["languages"], ["he", "ar"])

    print("\nthe working-language field carries the working language (W3)")
    P6 = load_pipeline()
    site(P6, {"slug": "w3site", "name": "W3 Subject", "base_url": "https://w3.example",
              "languages": ["en", "he", "ar"]})
    for k in P6._HEADLINE_STATS:
        P6._HEADLINE_STATS[k] = 0
    calls = []

    def _w3_stub(msgs, **kw):
        calls.append(msgs)
        return {"translations": ["An Arabic headline in English", "A Hebrew headline in English"]}

    P6._llm_chat = _w3_stub
    arts = [
        {"title": "An English headline stays", "snippet": "", "source": "T"},
        {"title": "عنوان عربي بالكامل", "snippet": "", "source": "T"},
        {"title": "חדשה בעברית", "snippet": "", "source": "T"},
    ]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        P6._normalise_work_lang_titles(arts)
    ok("a foreign-script headline is normalised into the working language, in one batched ask",
       arts[1]["title"] == "An Arabic headline in English"
       and arts[2]["title"] == "A Hebrew headline in English"
       and arts[0]["title"] == "An English headline stays"
       and len(calls) == 1 and P6._HEADLINE_STATS["normalized"] == 2,
       f"stats={P6._HEADLINE_STATS}, calls={len(calls)}")
    P6._HEADLINE_STATS["normalized"] = 0
    P6._HEADLINE_STATS["kept"] = 0
    calls.clear()
    threw = []

    def _w3_boom(*a, **k):
        threw.append(1)

    P6._llm_chat = _w3_boom
    with contextlib.redirect_stdout(buf):
        P6._normalise_work_lang_titles([{"title": "Plain English", "snippet": ""}])
    ok("an all-English window asks the model no one: zero extra asks",
       not threw and P6._HEADLINE_STATS["normalized"] == 0, "no call for an English window")
    P6._HEADLINE_STATS["normalized"] = 0
    P6._HEADLINE_STATS["kept"] = 0
    P6._llm_chat = lambda msgs, **kw: {"translations": ["עוד עברית"]}
    arts2 = [{"title": "عنوان لم يعد نظيف", "snippet": ""}]
    with contextlib.redirect_stdout(buf):
        P6._normalise_work_lang_titles(arts2)
    ok("a title the ask did not clean keeps its original, and the counter says so",
       arts2[0]["title"] == "عنوان لم يعد نظيف" and P6._HEADLINE_STATS["kept"] == 1,
       f"stats={P6._HEADLINE_STATS}")

    print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} problem(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
