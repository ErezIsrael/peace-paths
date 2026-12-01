#!/usr/bin/env python3
"""What a tracker's `frame` actually controls, and what `also_in` does not do (PLAN.md M0 0-5).

A site is cut either into `process`es — things that move through stages and have a ladder to report —
or `facet`s — slices of the subject with no such thing. And one event may be *read* from a second
facet without being *counted* twice. Those are measurable claims, so they are tested here against the
engine with synthetic categories of this checker's own:

  * what the payload says about a tracker with no ladder,
  * whether the engine asks the model what stage a facet reached (it must not),
  * whether a facet can report a stage change (it must not),
  * whether cross-listing changes any count the reader sees (it must not),
  * how weak a keyword match has to be before it stops counting as a second facet.

Run: python tools/check-frames.py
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
    ok(name, got == want, f"got {got!r}, wanted {want!r}")


def load_pipeline():
    spec = importlib.util.spec_from_file_location("pt_engine", os.path.join(ROOT, "ai-analyze-prod.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import ptconfig  # reads the deployment's config, or the shipped examples
    ptconfig.point_at_config(mod, quiet=True)
    with contextlib.redirect_stdout(io.StringIO()):
        mod.PROMPTS = mod.load_prompts()      # the engine's main() does this; the checker must too
        mod.load_site()
    return mod


def cats(P, rows):
    """Point the engine at a categories.json of our own and let it read it for real, warnings included."""
    d = tempfile.mkdtemp(prefix="pt-cats-")
    path = os.path.join(d, "categories.json")
    io.open(path, "w", encoding="utf-8").write(json.dumps(rows, ensure_ascii=False))
    P.CATEGORIES_FILE = path
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        cat_map, all_ids, core_ids, all_kws = P.load_categories()
    return cat_map, all_ids, all_kws, buf.getvalue()


def ev(title, snippet="", tier="initiative", day="2026-11-20", source="Example Times", extra=None):
    out = {
        "date": f"{day}T09:00:00+00:00",
        "title": title,
        "text": {"en": title},
        "snippet": snippet,
        "source": source,
        "link": "https://example.test/1",
        "sentiment": "positive",
        "type": "reporting",
        "tier": tier,
        "signal_score": 7,
        "signal_level": "notable",
        "source_weight": 2,
        "effective_signal": 14,
        "attestations": [],
    }
    out.update(extra or {})
    return out


PROCESS = {
    "id": "talks", "icon": "🕊️", "name": "The talks", "description": "A process with stages",
    "phases": [{"en": "Talks"}, {"en": "Agreement"}], "keywords": ["ceasefire", "delegation", " mediator "],
    "core": True,
}
FACET = {
    "id": "rules", "icon": "🧩", "name": "Rules & policy", "description": "A facet, no stages",
    "frame": "facet", "keywords": ["sanction", "legislation", "trade law", "trade law dispute"],
    "core": False,
}
OTHER = {
    "id": "humanitarian", "icon": "🩹", "name": "Humanitarian access", "description": "Another facet",
    "frame": "facet", "keywords": ["aid convoy", "crossing"], "core": False,
}


def main():
    print("the frame a category declares decides whether the tracker has a ladder at all")
    P = load_pipeline()
    cat_map, all_ids, all_kws, out = cats(P, [PROCESS, FACET, OTHER])
    eq("a category with no frame is a process", P._frame_of(cat_map["talks"]), "process")
    eq("a category that says facet is a facet", P._frame_of(cat_map["rules"]), "facet")
    ok("the run reports how many trackers have no ladder", "facets" in out, out.strip().splitlines()[-1:])

    bad = dict(PROCESS, id="weird", frame="ladder")
    _, _, _, out = cats(P, [bad])
    ok("a frame that is not one of the two is reported, not swallowed",
       "not one of process / facet" in out, out.strip()[:160])
    eq("and the tracker still runs as a process", P._frame_of(bad), "process")

    with_ladder = dict(FACET, phases=[{"en": "Started"}, {"en": "Done"}])
    _, _, _, out = cats(P, [with_ladder])
    ok("a facet that declares stages is told it has none",
       "is a facet but declares 2 stage(s)" in out, out.strip()[:160])

    print("\nwhat the payload says about a facet")
    clustered = {"talks": [ev("The delegation signed a framework.", snippet="the delegation and the mediator")],
                 "rules": [ev("Parliament passed a trade law.", snippet="legislation on sanctions")],
                 "humanitarian": [ev("Aid convoy turned back at the crossing, after new legislation "
                                    "extended the sanction list.",
                                    snippet="aid convoy at the crossing, legislation, sanction list")]}
    data = None
    with contextlib.redirect_stdout(io.StringIO()):
        data = P.build_output(clustered, cat_map, {}, ai_phases={"talks": 1, "rules": 1, "humanitarian": 1})
    sols = {s["id"]: s for s in data["solutions"]}
    eq("a process keeps its ladder and its rung", (sols["talks"]["frame"], sols["talks"]["phaseIndex"]),
       ("process", 1))
    eq("a facet publishes no ladder", sols["rules"]["phases"], [])
    eq("and no rung", sols["rules"]["phaseIndex"], None)
    ok("and the counts of this run still exist for it",
       all(k in sols["rules"] for k in ("keyMetric", "initiativeCount", "contextCount", "confidence")),
       sorted(k for k in ("keyMetric", "initiativeCount", "contextCount", "confidence")
              if k not in sols["rules"]))
    eq("a facet with no ladder is not given a rung to be wrong about",
       P._frame_stats(data)["facet"], 2)

    print("\nthe model is never asked what stage a facet reached")
    asked = []

    def fake_phases(messages, **kw):
        asked.append(messages[1]["content"])
        # _llm_chat hands back a parsed object, not a string: the stub answers the same way.
        return {"phases": {"talks": 1}}

    P._llm_chat = fake_phases
    with contextlib.redirect_stdout(io.StringIO()):
        phases = P.determine_phases_ai(clustered, cat_map)
    ok("the phases prompt carries only the staged tracker",
       len(asked) == 1 and "talks" in asked[0] and "rules" not in asked[0]
       and "humanitarian" not in asked[0], f"{len(asked)} call(s)")
    eq("and it is answered once, because there is nothing to repair", P._PHASE_STATS["calls"], 1)
    eq("the staged tracker got its rung", (phases or {}).get("talks"), 1)

    # A model that answers anyway about a facet is refused, and the refusal is counted.
    asked.clear()
    P._llm_chat = lambda messages, **kw: {"phases": {"talks": 1, "rules": 1, "humanitarian": 1}}
    with contextlib.redirect_stdout(io.StringIO()):
        phases2 = P.determine_phases_ai(clustered, cat_map)
    eq("an answer naming a facet is not applied to it",
       {k: v for k, v in (phases2 or {}).items() if k in ("rules", "humanitarian")}, {})
    ok("and the extra answers are counted as rejected, not dropped quietly",
       P._PHASE_STATS["rejected"] >= 2, P._PHASE_STATS)

    print("\na facet cannot report a stage change")
    with contextlib.redirect_stdout(io.StringIO()):
        shifts = P.detect_shifts(
            [{"id": "rules", "frame": "facet", "phases": [], "phaseIndex": None,
              "direction": "advancing", "events": [ev("Parliament passed a trade law.")]},
             {"id": "talks", "frame": "process", "phases": [{"en": "Talks"}, {"en": "Agreement"}],
              "phaseIndex": 1, "direction": "advancing", "events": [ev("The delegation signed.")]}],
            [{"id": "rules", "frame": "facet", "phases": [], "phaseIndex": None,
              "direction": "advancing", "events": []},
             {"id": "talks", "frame": "process", "phases": [{"en": "Talks"}, {"en": "Agreement"}],
              "phaseIndex": 0, "direction": "advancing", "events": []}])
    phase_shifts = [s for s in shifts if s.get("type") == "phase"]
    eq("one stage change, for the process that has rungs", len(phase_shifts), 1)
    eq("and it is the process's change", [s["solutionId"] for s in phase_shifts], ["talks"])

    print("\none event read from two facets, counted once")
    kw_map = P._build_keyword_map(cat_map)
    # Thresholds measured on the site's own archive: two terms or one phrase of three words puts
    # 11 of 123 rows in a second facet and each sample reads correctly; allowing a single short term
    # put 63 of 123 there, most of them wrong.
    rows = [ev("Delegations met while sanctions and legislation were discussed.",
               snippet="the delegation, the mediator, sanction relief on the table"),
            ev("A one-word mention.", snippet="sanction"),
            ev("A two-word phrase of another facet, on its own.", snippet="under the trade law"),
            ev("A three-word phrase of another facet.", snippet="the trade law dispute"),
            ev("Nothing else's business.", snippet="an unrelated municipal matter")]
    hits = P._cross_list(rows, "talks", cat_map, kw_map)
    eq("two of the other facet's own terms qualify it", rows[0]["also_in"], ["rules"])
    ok("a single short term does not cross-list", "also_in" not in rows[1], rows[1].get("also_in"))
    ok("neither does one two-word phrase of its own", "also_in" not in rows[2], rows[2].get("also_in"))
    eq("a phrase of three words does", rows[3]["also_in"], ["rules"])
    eq("so two rows out of five are cross-listed", hits, 2)
    ok("and a row that touches nothing else carries no field at all", "also_in" not in rows[4],
       rows[4].get("also_in"))

    three = dict(cat_map, maritime={"id": "maritime", "name": "Ports & shipping", "frame": "facet",
                                    "keywords": ["port", "maritime"], "core": False})
    wide = ev("Sanctions and legislation at the port and the crossing.",
              snippet="maritime sanction legislation port aid convoy crossing")
    P._cross_list([wide], "talks", three, P._build_keyword_map(three))
    ok("a row that touches three other facets names at most two of them",
       len(wide["also_in"]) == 2, wide["also_in"])
    eq("listed in the order the site lists its trackers", wide["also_in"], ["rules", "humanitarian"])

    owned = ev("Delegations met while sanctions and legislation were discussed.",
               snippet="the delegation, the mediator")
    P._cross_list([owned], "talks", cat_map, kw_map)
    ok("the tracker that owns a row is never among its other facets",
       "talks" not in (owned.get("also_in") or []), owned.get("also_in"))
    eq("and an unknown facet id can never be written into also_in",
       P._cross_list([x := ev("Aid convoy at the crossing.", snippet="aid convoy crossing")],
                     "rules", cat_map, {}), 0)
    ok("…so no field is invented for it either", "also_in" not in x, x.get("also_in"))
    eq("the primary facet is never listed among the others",
       P._cross_list([r := ev("Sanction law, sanction list, sanction committee.", snippet="sanction law "
                              "sanction list")], "rules", cat_map, kw_map), 0)
    ok("…even when its own terms fill the text", "also_in" not in r, r.get("also_in"))

    print("\ncross-listing changes no number a reader sees")
    before = {k: sols["rules"][k] for k in ("keyMetric", "initiativeCount", "contextCount", "confidence")}
    mixed = {"rules": [ev("Parliament passed a trade law.", snippet="legislation on sanctions"),
                       ev("Aid convoy and the crossing, under the same trade law.",
                          snippet="aid convoy at the crossing, the trade law",
                          extra={"also_in": ["humanitarian"]})]}
    with contextlib.redirect_stdout(io.StringIO()):
        data2 = P.build_output(mixed, {k: cat_map[k] for k in ("rules", "humanitarian")}, {}, ai_phases=None)
    two = {s["id"]: s for s in data2["solutions"]}["rules"]
    eq("the developments count does not move", two["keyMetric"]["value"], "2")
    eq("neither does the tier split", (two["initiativeCount"], two["contextCount"]), (2, 0))
    eq("and the row appears in exactly one tracker's events",
       sum(1 for s in data2["solutions"] for e in s["events"]
           if "Aid convoy and the crossing" in e["text"]["en"]), 1)
    eq("the number of cross-listed rows is published", two["crossListed"], 1)

    print("\nwhat the narrative model is told about stages")
    tmpl = P._DEFAULT_PROMPTS["narrative_select"]["user"]
    ok("the built-in ask carries one stage sentence, not three placeholders", "{STAGE_LINE}" in tmpl)
    staged = tmpl.format(SOLUTION_NAME="The talks", STAGE_LINE="current stage: Talks (index 0 of 2)",
                         CURRENT_PHASE="Talks", PHASE_INDEX=0, PHASE_COUNT=2, DIRECTION="advancing",
                         EVENTS_TEXT="")
    facet_ask = tmpl.format(SOLUTION_NAME="Rules & policy", STAGE_LINE=P.NO_LADDER,
                            CURRENT_PHASE=P.NO_LADDER, PHASE_INDEX=0, PHASE_COUNT=0,
                            DIRECTION="advancing", EVENTS_TEXT="")
    ok("a staged tracker is told which rung it stands on",
       "The talks — current stage: Talks (index 0 of 2). Direction so far: advancing." in staged,
       staged.split("\n")[0])
    ok("a facet is told it has no rungs, so it cannot be described as moving between them",
       "no stage ladder" in facet_ask.split("\n")[0], facet_ask.split("\n")[0])

    seen_asks = []

    def fake_narr(messages, **kw):
        content = messages[1]["content"]
        seen_asks.append(content)
        if "keyEventIndices" in content:
            return {"keyEventIndices": [1], "keyOpinionIndices": [], "milestoneUpdates": []}
        return {"longTerm": "It began quietly.", "weeklyHighlight": "2026-11-20: one law passed.",
                "shifts": []}

    P._llm_chat = fake_narr
    P._target_langs = lambda: ("en",)
    P._langs = lambda: ("en",)
    P._text_fields = lambda: ("en",)
    with contextlib.redirect_stdout(io.StringIO()):
        P.generate_narratives({"rules": clustered["rules"]}, cat_map, None)
    ok("the narrative ask for a facet says there is no ladder",
       any("no stage ladder" in a for a in seen_asks), seen_asks[0].split("\n")[0] if seen_asks else "no ask")

    print("\nthe frame survives an admin round-trip and reaches the reader")
    d = tempfile.mkdtemp(prefix="pt-cats2-")
    P.CATEGORIES_FILE = os.path.join(d, "categories.json")
    with contextlib.redirect_stdout(io.StringIO()):
        P.save_categories({"rules": dict(FACET), "talks": dict(PROCESS)})
    again = json.load(io.open(P.CATEGORIES_FILE, encoding="utf-8"))
    eq("save_categories keeps the frame", [c.get("frame") for c in again if c["id"] == "rules"], ["facet"])
    eq("…and keeps a process unmarked, which is what absent has always meant",
       [ "frame" in c for c in again if c["id"] == "talks"], [False])

    payload, archives = P._publish_view(data)
    psols = {s["id"]: s for s in payload["solutions"]}
    eq("the published payload says which kind of tracker each one is",
       {k: v.get("frame") for k, v in psols.items()}, {"talks": "process", "rules": "facet",
                                                       "humanitarian": "facet"})
    hum = archives["humanitarian"]["events"]
    ok("a cross-listed row keeps its also_in into the archive the reader opens",
       any(e.get("also_in") == ["rules"] for e in hum), [e.get("also_in") for e in hum])
    ok("and the published solution reports how many of its archived rows are shared",
       psols["humanitarian"]["crossListed"] == 1, psols["humanitarian"].get("crossListed"))
    eq("naming the facet it shares them with, and how many",
       psols["humanitarian"]["sharedWith"], [{"id": "rules", "count": 1}])
    eq("a tracker whose rows nobody else reads names nobody", psols["rules"]["sharedWith"], [])
    # Three other facets, each matched by two of its own terms: a row keeps the two the site lists
    # first, and the shared list is ordered by how much is shared and then by id — so the same corpus
    # gives the same order run after run instead of shuffling the cards a reader just learned.
    three = {"talks": cat_map["talks"], "rules": cat_map["rules"],
             "maritime": {"id": "maritime", "name": "Ports & shipping", "frame": "facet",
                          "keywords": ["port", "maritime"]},
             "aid": {"id": "aid", "name": "Aid access", "frame": "facet",
                     "keywords": ["crossing", "aid convoy"]}}
    kw_three = P._build_keyword_map(three)
    tied = [ev("Sanction law reached the maritime port and the crossing.",
               snippet="legislation port maritime crossing aid convoy"),
            ev("The maritime port was blockaded; an aid convoy turned back at the crossing.",
               snippet="sanction legislation port crossing aid convoy"),
            ev("Aid convoy and crossing reopened under the new sanction law.",
               snippet="maritime port legislation")]
    P._cross_list(tied, "talks", three, kw_three)
    eq("a row touching three other facets keeps the two the site lists first",
       tied[0]["also_in"], ["rules", "maritime"])
    eq("and the shared list counts a row once per facet, ordered by amount shared then by id",
       P._shared_with(tied, "talks"), [{"id": "maritime", "count": 3}, {"id": "rules", "count": 3}])

    st = P._frame_stats(data)
    eq("the health report counts the cut of the site and the pairs across facets",
       (st["process"], st["facet"]), (1, 2))
    ok("and it counts cross-listed rows, not membership",
       st["crossListedEvents"] == sum(len(e.get("also_in") or []) > 0
                                      for s in data["solutions"] for e in s["events"]), st)

    print("\nwhat the build path writes has to reach a tracker that already existed")
    # The published payload is the previous payload's solution object with this run's events appended
    # to it. A field the build path invents therefore never reaches a tracker that already has a
    # published history — the first 3.7.0 publish on this site reported `crossListed` for all seven
    # trackers and `frame` for none of them. The site's configuration, not the older payload, has to
    # say what kind of tracker each one is, on every run, dormant ones included.
    archived_row = {"date": "2026-11-14T09:00:00+00:00",
                    "text": {"en": "Sanction law and new legislation reached the maritime port",
                             "he": "חוק הסנקצבות והחוק החדש הגיעו לנמל"},
                    "source": "Example Times", "link": "https://example.test/2", "tier": "initiative",
                    "sentiment": "neutral", "type": "reporting", "signal_level": "notable",
                    "signal_score": 6, "effective_signal": 12, "attestations": []}
    previous = {
        "solutions": [
            {"id": "rules", "name": FACET["name"], "icon": "🧩", "direction": "stable",
             # the engine's generic ladder, handed to a facet before frames existed
             "phases": [{"en": "Emerged"}, {"en": "Developing"}], "phaseIndex": 1,
             "events": [dict(archived_row)], "initiativeCount": 1, "contextCount": 0,
             "keyMetric": {"label": "Developments", "value": "1"}},
            {"id": "talks", "name": PROCESS["name"], "icon": "🕊️", "direction": "stable",
             "phases": [{"en": "Talks"}, {"en": "Agreement"}], "phaseIndex": 7,   # a rung that left its ladder
             "events": [ev("The delegation met twice.", snippet="the delegation, the mediator")],
             "initiativeCount": 1, "contextCount": 0,
             "keyMetric": {"label": "Developments", "value": "1"}},
        ],
        "overallMomentum": {"direction": "stable", "label": "Mixed Signals"},
    }
    fresh = {"solutions": [
        {"id": "rules", "frame": "facet", "phases": [], "phaseIndex": None, "events": [],
         "initiativeCount": 0, "contextCount": 0},
    ]}
    with contextlib.redirect_stdout(io.StringIO()):
        merged = P._merge_with_existing(fresh, previous, cat_map=cat_map)
    msols = {x["id"]: x for x in merged["solutions"]}
    eq("an existing tracker is told its frame from the site's configuration, not from the older payload",
       msols["rules"]["frame"], "facet")
    eq("and loses the ladder a facet never had", (msols["rules"]["phases"], msols["rules"]["phaseIndex"]),
       ([], None))
    eq("a process keeps its own ladder, and its rung is brought back inside it",
       (msols["talks"]["frame"], msols["talks"]["phaseIndex"]), ("process", 1))
    ok("a tracker with nothing new this run is still classified",
       all(x.get("frame") for x in merged["solutions"]),
       [x.get("frame") for x in merged["solutions"]])

    # A quiet tracker carried into a new payload (the daily path) is carried as an object, not built,
    # so it needs the same restatement — otherwise a facet that had a week of nothing keeps a ladder a
    # facet does not have, for as long as it stays quiet.
    old_shape = {"id": "rules", "name": FACET["name"], "icon": "🧩", "direction": "stable",
                 "phases": [{"en": "Emerged"}, {"en": "Developing"}], "phaseIndex": 1,
                 "events": [dict(archived_row)], "initiativeCount": 1, "contextCount": 0}
    quiet = {"solutions": [old_shape]}
    empty = {"solutions": [{"id": "talks", "frame": "process", "phases": [{"en": "Talks"}],
                            "phaseIndex": 0, "events": [], "initiativeCount": 0, "contextCount": 0}]}
    P._carry_quiet_solutions(empty, quiet, cat_map)
    carried = [x for x in empty["solutions"] if x["id"] == "rules"]
    eq("a quiet tracker carried into a new payload is classified too",
       [(x["frame"], x["phases"], x["phaseIndex"]) for x in carried], [("facet", [], None)])
    ok("and the payload keeps the quiet tracker rather than deleting its history",
       any(x["id"] == "talks" for x in empty["solutions"]), [x["id"] for x in empty["solutions"]])
    print("\ncross-listing is decided over the archive, at the publish boundary")
    body = {"solutions": [
        {"id": "rules", "frame": "facet", "phases": [], "phaseIndex": None, "events": [dict(archived_row)],
         "initiativeCount": 1, "contextCount": 0, "keyMetric": {"label": "Developments", "value": "1"}},
        {"id": "maritime", "frame": "facet", "phases": [], "phaseIndex": None, "events": [],
         "initiativeCount": 0, "contextCount": 0, "keyMetric": {"label": "Developments", "value": "0"}},
    ], "overallMomentum": {"direction": "stable", "label": "Mixed Signals"}}
    three = {"rules": cat_map["rules"], "maritime": {"id": "maritime", "name": "Ports", "frame": "facet",
                                                     "keywords": ["maritime", "port"], "core": False}}
    with contextlib.redirect_stdout(io.StringIO()):
        plain, plain_archives = P._publish_view(json.loads(json.dumps(body)))
        listed, archives2 = P._publish_view(json.loads(json.dumps(body)), three)
    eq("a published row with no `title` — only `text`, as every carried-over row is written — is read",
       [e.get("also_in") for e in plain_archives["rules"]["events"]], [None])
    eq("and with the site's categories in hand, the same row is cross-listed",
       [e.get("also_in") for e in archives2["rules"]["events"]], [["maritime"]])
    eq("the count of shared rows follows the rows, not this run's window",
       [x["crossListed"] for x in listed["solutions"] if x["id"] == "rules"], [1])
    eq("and the other side names the facet and the number",
       [x["sharedWith"] for x in listed["solutions"] if x["id"] == "rules"],
       [[{"id": "maritime", "count": 1}]])

    print("\nthe tracked mock config shows a clone both frames")
    mock = json.load(io.open(os.path.join(ROOT, "categories.example.json"), encoding="utf-8"))
    eq("a process and a facet are both in categories.example.json",
       sorted({c.get("frame", "process") for c in mock}), ["facet", "process"])
    facet_row = next(c for c in mock if c.get("frame") == "facet")
    eq("and the facet example has no ladder to be misled by", facet_row.get("phases", []), [])

    print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} problem(s)")
    for f in fails:
        print("  -", f)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
