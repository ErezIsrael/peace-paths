#!/usr/bin/env python3
"""Every number that decides what a reader sees is configuration, and the knobs are wired (PLAN.md: thresholds in config now).

The engine used to carry its measurement decisions as constants in the source: how far back a run
looks, when two reports are one development, when a re-proposed turning point is the same turning
point, how many rows travel inline, when the site admits it is out of date. A site about a subject
with 300 reports a week and a site about a subject with 20 are not served by the same similarity
cut, and whoever operates a site could not see the numbers, let alone fit them.

So `site.json → tuning` now sets them. This checker proves three things about that, and each is
deliberately annoying to fake:

  1. the table of knobs, the constants, and the shipped example agree — a documented default that is
     not the default is worse than no documentation;
  2. a knob is not merely read into a variable: turning it **changes what the engine does**, proved by
     running the engine's own functions;
  3. a typo, a wrong type, and an impossible value are each reported and left at the default — a
     config file must not silently change what counts as one development.

Run: python tools/check-tuning.py
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import time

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
    ok(name, got == want, f"got {got!r}, wanted {want!r}")


def fresh():
    spec = importlib.util.spec_from_file_location("pt_engine", os.path.join(ROOT, "ai-analyze-prod.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    # W4: the drift assertion is about the engine's source constants against the documented
    # defaults — site config is irrelevant to it. Capture before ptconfig points the module at a
    # deployment's config: load_site() is what applies the tuning block, and a deployment that
    # legitimately sets one knob is not drift. Measured 2026-12-17: setting translation_cache_max
    # in a site's site.json turned this check red, and reverting it turned it green.
    mod._PRISTINE = {v["const"]: vars(mod)[v["const"]]
                     for v in getattr(mod, "TUNABLES", {}).values()
                     if v["const"] in vars(mod)}
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import ptconfig  # reads the deployment's config, or the shipped examples
    ptconfig.point_at_config(mod, quiet=True)
    with contextlib.redirect_stdout(io.StringIO()):
        mod.PROMPTS = mod.load_prompts()
    return mod


def site(P, cfg):
    d = tempfile.mkdtemp(prefix="pt-tune-")
    path = os.path.join(d, "site.json")
    io.open(path, "w", encoding="utf-8").write(json.dumps(cfg, ensure_ascii=False))
    P.SITE_FILE = path
    P._SITE = None
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        P.load_site()
    return buf.getvalue()


def ev(P, title, date="2026-11-25T09:00:00+00:00", snippet="", extra=None):
    row = {"date": date, "title": title, "text": {"en": title}, "snippet": snippet,
           "source": "Example Times",
           "link": "https://example.test/x", "sentiment": "neutral", "type": "reporting",
           "tier": "initiative", "signal_score": 6, "signal_level": "notable", "source_weight": 2,
           "effective_signal": 12, "attestations": []}
    row.update(extra or {})
    return row


def main():
    print("the knobs, the constants and the shipped example agree")
    P = fresh()
    knobs = P.TUNABLES
    ok("the engine carries a table of knobs", len(knobs) >= 12, f"{len(knobs)} knobs")
    drifted, missing = [], []
    for key, knob in knobs.items():
        const, default = knob["const"], knob["default"]
        if const not in P._PRISTINE:
            missing.append(const)
        elif P._PRISTINE[const] != default:
            drifted.append(f"{key}: {const}={P._PRISTINE[const]!r} documented {default!r}")
        for field in ("default", "range", "kind", "const", "up"):
            if field not in knob:
                drifted.append(f"{key} has no {field}")
    ok("every knob names a constant that exists", not missing, ", ".join(missing))
    ok("every documented default is the value the engine actually starts with", not drifted,
       "; ".join(drifted[:4]))

    print("\na deployment that tunes does not fail the engine's own drift assertion (W4)")
    Pt = fresh()
    site(Pt, {"slug": "tuned", "name": "Tuned Subject", "base_url": "https://tuned.example",
              "languages": ["en"], "tuning": {"feed_body_stale_days": 30}})
    ok("the tuning block moved the constant the engine starts with — tuning works",
       vars(Pt).get("FEED_BODY_STALE_DAYS") == 30,
       f"FEED_BODY_STALE_DAYS={vars(Pt).get('FEED_BODY_STALE_DAYS')}")
    ok("and the drift verdict still reads the engine's source, not the deployment",
       Pt._PRISTINE.get("FEED_BODY_STALE_DAYS") == knobs["feed_body_stale_days"]["default"],
       f"pristine={Pt._PRISTINE.get('FEED_BODY_STALE_DAYS')} documented="
       f"{knobs['feed_body_stale_days']['default']}")

    example_path = os.path.join(ROOT, "site.example.json")
    example = json.load(io.open(example_path, encoding="utf-8"))
    tuning = example.get("tuning")
    ok("site.example.json shows every knob, so a clone can see what exists",
       isinstance(tuning, dict) and set(tuning) == set(knobs),
       f"example has {len(tuning or {})} of {len(knobs)}")
    wrong = [k for k, v in (tuning or {}).items() if k in knobs and v != knobs[k]["default"]]
    ok("and shows each one at its default, not at some other number", not wrong, ", ".join(wrong))

    print("\nno tuning block leaves every number where it is")
    P2 = fresh()
    out = site(P2, {"slug": "quiet", "name": "Quiet Subject", "base_url": "https://quiet.example",
                    "languages": ["en"]})
    same = {k: vars(P2)[knob["const"]] for k, knob in knobs.items()}
    eq("nothing moved", [v for k, v in same.items() if v != knobs[k]["default"]], [])

    print("\na knob changes what the engine does, not just what it stores")
    # 1. how far apart in time two reports may be and still be recognised as one development
    A = "Qatar and Egypt told the delegation the ceasefire text was final"
    B = "Qatar and Egypt told the delegation the ceasefire text was final on Tuesday"
    P3 = fresh()
    site(P3, {"slug": "x", "name": "X", "languages": ["en"]})
    same_day = P3._dedupe_events([ev(P3, A), ev(P3, B, "2026-11-25T18:00:00+00:00")], None)
    far = P3._dedupe_events([ev(P3, A), ev(P3, B, "2026-12-05T09:00:00+00:00")], None)
    ok("at the default window, one development reported hours later is one row",
       same_day[1] == 1 and len(same_day[0]) == 1, f"merged {same_day[1]}")
    eq("and the same pair ten days on is outside the window, so it stays two rows", far[1], 0)
    P4 = fresh()
    site(P4, {"slug": "x", "name": "X", "languages": ["en"], "tuning": {"archive_window_hours": 24 * 30}})
    eq("raising archive_window_hours to a month brings that pair back into one row",
       P4._dedupe_events([ev(P4, A), ev(P4, B, "2026-12-05T09:00:00+00:00")], None)[1], 1)
    eq("and the engine really did move the number",
       P4.ARCHIVE_DEDUP_WINDOW_HOURS, 24 * 30)

    # 2. how many rows travel in data.json instead of being fetched per tracker
    P5, P6 = fresh(), fresh()
    site(P5, {"slug": "x", "name": "X", "languages": ["en"]})
    # 2b. the lower folding tier, on two outlets' phrasings of one Board of Peace briefing taken
    # from the published archive. The plain rule keeps them apart (0.35 of their weighted words
    # match, the bar is 0.55); the tier decides, and each of its two knobs moves the outcome.
    P5b = fresh()
    brief = lambda mod: [ev(mod, "Board of Peace officials brief Trump and U.N. on Gaza developments",
                             "2026-11-30T06:00:00+00:00"),
                         ev(mod, "Board of Peace officials brief Trump as Israel approves deployment "
                                 "of foreign forces", "2026-11-30T09:00:00+00:00")]
    kw = ["gaza", "hamas", "hostage"]

    def tier_rows(mod, cfg):
        site(mod, dict(cfg, slug="x", name="X", languages=["en"]))
        return len(mod._dedupe_events(brief(mod), kw_terms=kw)[0])

    eq("archive_gate_words off (the default): two rows",
       tier_rows(P5b, {"tuning": {"archive_gate_sim": 0.30, "archive_gate_words": 0}}), 2)
    eq("archive_gate_words 2: one row — the knob folds real published phrasings",
       tier_rows(P5b, {"tuning": {"archive_gate_sim": 0.30, "archive_gate_words": 2}}), 1)
    eq("archive_gate_sim 0.5 with the word test on: back to two rows — the knob sets where the "
       "tier starts",
       tier_rows(P5b, {"tuning": {"archive_gate_sim": 0.50, "archive_gate_words": 2}}), 2)
    eq("and with this tracker's own vocabulary the pair refuses to fold: brief/official are not "
       "story words there",
       len(P5b._dedupe_events(brief(P5b), kw_terms=["board", "peace", "official", "brief",
                                                    "gaza", "trump"])[0]), 2)

    site(P6, {"slug": "x", "name": "X", "languages": ["en"], "tuning": {"recent_events_inline": 3}})
    body = {"solutions": [{"id": "one", "name": {"en": "One"}, "frame": "process", "phases": [],
                           "phaseIndex": None, "events": [ev(P5, f"Development number {i}") for i in range(20)],
                           "initiativeCount": 20, "contextCount": 0,
                           "keyMetric": {"label": "Developments", "value": "20"}}],
            "overallMomentum": {"direction": "stable", "label": "Mixed Signals"}}
    with contextlib.redirect_stdout(io.StringIO()):
        payload_default, _ = P5._publish_view(json.loads(json.dumps(body)))
        payload_tuned, _ = P6._publish_view(json.loads(json.dumps(body)))
    eq("the default ships the activity feed inline up to its own ceiling",
       len(payload_default["recentEvents"]), min(20, P5.RECENT_EVENTS_INLINE))
    eq("lowering the ceiling ships fewer rows and says how many there really are",
       (len(payload_tuned["recentEvents"]), payload_tuned["recentEventsTotal"]), (3, 20))

    # 3. how sure the engine has to be that an event belongs to a second facet as well
    cats = {"talks": {"id": "talks", "name": "The talks", "keywords": ["ceasefire", "delegation"],
                      "phases": [{"en": "Talks"}], "core": True},
            "rules": {"id": "rules", "name": "Rules & policy", "frame": "facet",
                      "keywords": ["sanction", "legislation"], "core": False}}
    P.CATEGORIES_FILE = os.path.join(tempfile.mkdtemp(), "categories.json")
    io.open(P.CATEGORIES_FILE, "w", encoding="utf-8").write(json.dumps(list(cats.values())))
    with contextlib.redirect_stdout(io.StringIO()):
        cat_map, _, _, _ = P.load_categories()
    row = [ev(P, "Sanction talk reached the delegation.", snippet="sanction")]
    P._cross_list(row, "talks", cat_map, P._build_keyword_map(cat_map))
    ok("at the default, one term of another facet is not enough to cross-list", "also_in" not in row[0],
       row[0].get("also_in"))
    P7 = fresh()
    site(P7, {"slug": "x", "name": "X", "languages": ["en"], "tuning": {"cross_list_min_terms": 1}})
    with contextlib.redirect_stdout(io.StringIO()):
        P7.CATEGORIES_FILE = P.CATEGORIES_FILE
        cm7, _, _, _ = P7.load_categories()
    row7 = [ev(P7, "Sanction talk reached the delegation.", snippet="sanction")]
    P7._cross_list(row7, "talks", cm7, P7._build_keyword_map(cm7))
    eq("lowering cross_list_min_terms to one does cross-list it — which is exactly why the default is two",
       row7[0].get("also_in"), ["rules"])

    print("\nthe staleness promise the reader sees is a number a site can set")
    P8 = fresh()
    site(P8, {"slug": "x", "name": "X", "languages": ["en"], "tuning": {"stale_after_hours": 50}})
    eq("stale_after_hours moves the constant the health report writes", P8.STALE_AFTER_HOURS, 50)
    code = io.open(os.path.join(ROOT, "ai-analyze-prod.py"), encoding="utf-8").read()
    ok("and the health report writes that constant rather than a number of its own",
       '"staleAfterHours": STALE_AFTER_HOURS' in code, "source pin")

    print("\na bad knob is reported, not obeyed")
    P9 = fresh()
    out = site(P9, {"slug": "x", "name": "X", "languages": ["en"],
                    "tuning": {"archive_sim_thresholds": 0.9,        # typo: no such knob
                               "archive_sim_threshold": "strict",    # wrong kind
                               "cross_list_min_terms": 999,          # outside the range
                               "milestone_sim_threshold": True}})    # a bool is not a number
    ok("a name that is not a knob is reported and ignored", "no knob named 'archive_sim_thresholds'" in out,
       out.strip().splitlines()[0][:120] if out.strip() else "nothing printed")
    ok("a value of the wrong kind is reported and keeps the default",
       "is not a float" in out and P9.ARCHIVE_SIM_THRESHOLD == 0.55, P9.ARCHIVE_SIM_THRESHOLD)
    ok("a value outside the range where it means anything is reported and keeps the default",
       "outside 1..8" in out and P9.CROSS_LIST_MIN_TERMS == 2, P9.CROSS_LIST_MIN_TERMS)
    ok("a boolean is not accepted in place of a number", P9.MILESTONE_SIM_THRESHOLD == 0.20,
       P9.MILESTONE_SIM_THRESHOLD)
    P10 = fresh()
    out10 = site(P10, {"slug": "x", "name": "X", "languages": ["en"], "tuning": [1, 2]})
    ok("a tuning block that is not an object is reported and nothing moves",
       "'tuning' is not an object" in out10 and P10.FAST_AGE_HOURS == 6, P10.FAST_AGE_HOURS)

    print("\ncorpus_retention_days decides whether a fetched item is still recoverable")
    # The knob is not decoration. The same 20-day-old stored item is memory for a site that says
    # "keep three weeks" and garbage for one that says "keep a week". Proved with the engine's own
    # open and prune code, on a scratch file, against the schema the engine itself creates.
    P11 = fresh()
    scratch = tempfile.mkdtemp(prefix="pt-tuning-corpus-")
    P11.CORPUS_FILE = os.path.join(scratch, "articles.sqlite")
    P11._CORPUS_CONN = None
    conn = P11._corpus_open()
    ok("the engine's own open path creates the corpus file",
       conn is not None and os.path.exists(P11.CORPUS_FILE), os.path.relpath(P11.CORPUS_FILE, scratch))
    now_ts = int(time.time())

    def seed(age_days):
        conn.execute(
            """INSERT OR REPLACE INTO articles
               (key, feed_url, feed, publisher, url, title, snippet, published, pub_ts, fetched_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (f"k{age_days}", "http://wire.example/feed", "Wire", "Wire",
             f"http://wire.example/{age_days}", "Corridor step", "a freight agreement", "",
             now_ts - age_days * 86400, ""))
        conn.commit()

    def held(key):
        return conn.execute("SELECT COUNT(*) FROM articles WHERE key = ?", (key,)).fetchone()[0] == 1

    P11._apply_tuning({"tuning": {"corpus_retention_days": 7}})
    seed(20)
    P11._corpus_prune(conn)
    ok("a 20-day-old item is dropped when the site shortens its memory to a week",
       not held("k20"), f"retention 7, constant now {P11.CORPUS_RETENTION_DAYS}")
    seed(20)
    P11._apply_tuning({"tuning": {"corpus_retention_days": 30}})
    P11._corpus_prune(conn)
    ok("the same item survives at the documented default",
       held("k20"), f"retention 30, constant now {P11.CORPUS_RETENTION_DAYS}")
    seed(3)
    P11._corpus_prune(conn)
    ok("and pruning does not sweep the whole corpus", held("k3") and held("k20"),
       "a 3-day and a 20-day item both survive a 30-day horizon")
    try:
        conn.close()
    except Exception:
        pass
    shutil.rmtree(scratch, ignore_errors=True)

    print("\nno knob can be captured as a function default, where it would freeze at import")
    # Read with the AST, not as text. `timedelta(days=ARCHIVE_RETENTION_DAYS)` is a call, and a call
    # reads whatever the global holds when it runs — that is the behaviour we want. Only a default
    # *argument* is evaluated once, at import, and is the trap this rule exists for.
    import ast as _ast
    frozen = set()
    for _n in _ast.walk(_ast.parse(code)):
        if isinstance(_n, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
            for _d in list(_n.args.defaults) + [x for x in _n.args.kw_defaults if x]:
                for _x in _ast.walk(_d):
                    if isinstance(_x, _ast.Name):
                        frozen.add(_x.id)
    bad = [knob["const"] for knob in knobs.values() if knob["const"] in frozen]
    ok("no tunable constant appears as a function's default argument, where it would freeze at import",
       not bad, f"{len(knobs)} knobs, none captured at import")

    print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} problem(s)")
    for f in fails:
        print("  -", f)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
