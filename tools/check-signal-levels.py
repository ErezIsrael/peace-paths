#!/usr/bin/env python3
"""The importance scale, checked instead of eyeballed.

    python tools/check-signal-levels.py                    # offline: helpers + payload shape
    python tools/check-signal-levels.py --payload app/data.json
    python tools/check-signal-levels.py --archive events/iran-us-peace-process.json
    python tools/check-signal-levels.py --live             # anchors through the router

Why this exists: the classifier used to grade every article 1-10. Measured over 158 published
events, 25% sat exactly on 5, 9 and 10 were never used, and the one consumer that looked for
"something big" (signal_score >= 9) had never once fired - while a drone attack that killed two
people scored 8 and a signed stabilisation-force deployment scored 8 too. The pipeline now asks
for one of three levels against a written rubric. That is only better if the model uses the
rubric the way an editor would, so the rubric gets the same treatment as the clustering rules:
named cases that must fold one way and must not fold the other, run before anything ships.
"""
import argparse
import importlib.util
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

spec = importlib.util.spec_from_file_location("pipeline", os.path.join(ROOT, "ai-analyze-prod.py"))
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ptconfig  # reads the deployment's config, or the shipped examples
ptconfig.point_at_config(P, quiet=False)

# (title, source, expected tier, expected level) — real headline shapes the site has published.
# `expected` is an editor's answer, not the model's; the point of the two directions is that a
# scale can be too eager as well as too blind.
ANCHORS = [
    # (title, source, expected tier, levels an editor would accept, why)
    ("Israel authorises pilot deployment of the Gaza stabilisation force",
     "Times of Israel", {"initiative"}, {"major"},
     "a signed decision that changes what the plan can do: only major will do"),
    ("US and Iran sign a framework understanding on nuclear inspections before the Vienna round",
     "Reuters", {"initiative"}, {"major"},
     "a document that changes the process: only major will do"),
    ("Security cabinet approves the first phase of the 20-point ceasefire implementation plan",
     "Israel Hayom", {"initiative"}, {"major", "notable"},
     "a phased approval: major if the phase binds, notable if it only authorises talking"),
    ("France begins drafting a law to ban trade with Israeli settlements",
     "Haaretz", {"initiative"}, {"notable"},
     "a draft, not a law: real movement that can still be dropped"),
    ("Municipal elections in the West Bank postponed for a third time",
     "WAFA", {"initiative"}, {"notable", "minor"},
     "implementation friction, small in itself"),
    ("Iran fires drones at a US radar in Bahrain for the third time in five days",
     "The National", {"context"}, {"minor", "notable"},
     "must NOT be major: a strike is context however often it repeats"),
    ("Two Italians killed in Iranian drone attack on Kuwait, officials say",
     "Reuters", {"context"}, {"minor"},
     "must NOT be major: casualties are not initiative movement"),
    ("Far-right minister hails death penalty sought against Palestinian attackers",
     "Jerusalem Post", {"initiative", None}, {"minor", "notable"},
     "one official's statement is noise around the initiative"),
]

MUST_NOT_BE_MAJOR = [t for t, _, _, _, why in ANCHORS if "NOT be major" in why]


def offline_checks():
    """The helpers, with no model and no network."""
    fails = []

    def eq(got, want, label):
        if got != want:
            fails.append(f"{label}: got {got!r} want {want!r}")

    # A verdict with a level wins, and the number is derived from it.
    v = {"signal_level": "Major"}
    eq(P._signal_of(v), "major", "level normalised to lower case")
    eq(v["signal_score"], 9, "major -> 9")
    v = {"signal_level": "notable"}
    eq(P._signal_of(v), "notable", "notable kept")
    eq(v["signal_score"], 5, "notable -> 5")
    v = {"signal_level": "huge"}
    eq(P._signal_of(v), "notable", "unknown level falls back, never crashes")

    # Archived rows carry only a number: fold it, and never let a context row look major.
    eq(P._level_from_score(9), "major", "9 -> major")
    eq(P._level_from_score(8, "initiative"), "major", "8 initiative -> major")
    eq(P._level_from_score(8, "context"), "notable", "8 context stays notable (old rows)")
    eq(P._level_from_score(5), "notable", "5 -> notable")
    eq(P._level_from_score(4), "minor", "4 -> minor")
    eq(P._level_from_score(None), "notable", "no number -> notable (the old default)")
    eq(P._level_from_score("seven"), "notable", "junk -> notable")

    # A legacy row gains its level at publish time, so the archive renders a chip for every row.
    row = {"signal_score": 9, "tier": "initiative"}
    P._signal_of(row, row["tier"])
    eq(row["signal_level"], "major", "legacy row repaired")

    # The cap the prompt states, enforced in code: a context verdict cannot be major.
    v = {"signal_level": "major", "tier": "context"}
    eq(P._signal_of(v, "context"), "notable", "context verdict capped at notable")
    eq(P._signal_of({"signal_level": "major", "tier": "initiative"}, "initiative"), "major",
       "initiative verdict keeps major")

    counts = P._signal_counts([{"signal_level": "major", "tier": "initiative"},
                               {"signal_score": 3, "tier": "context"},
                               {"signal_score": 6, "tier": "context"},
                               {"signal_level": "huge"}])
    eq(counts, {"major": 1, "notable": 2, "minor": 1}, "counts over mixed rows")

    # The rubric lives in two places and must say the same thing in both.
    local_prompts = os.path.join(ROOT, "prompts.json")
    # a clone has no prompts.json (it is local config), so the shipped example is checked instead
    prompts = json.load(io.open(local_prompts if os.path.exists(local_prompts)
                                else os.path.join(ROOT, "prompts.example.json"), encoding="utf-8"))
    for key, field in (("classifier", "system"), ("batch_user", "user")):
        txt = prompts[key][field]
        if "signal_score" in txt:
            fails.append(f"prompts.json {key}.{field} still asks for signal_score")
        if "SIGNAL LEVEL RUBRIC" not in txt or "signal_level" not in txt:
            fails.append(f"prompts.json {key}.{field} is missing the level rubric")
    dflt = P._DEFAULT_PROMPTS["classifier"]["system"]
    if "signal_score" in dflt or "SIGNAL LEVEL RUBRIC" not in dflt:
        fails.append("_DEFAULT_PROMPTS classifier system does not match prompts.json on levels")
    if "SIGNAL LEVEL RUBRIC" not in P._DEFAULT_PROMPTS["batch_user"]["user"]:
        fails.append("_DEFAULT_PROMPTS batch_user does not carry the level rubric")
    # The two copies must carry the same tie-breakers, or the server (local prompts.json) and a
    # machine without it classify different news. These two are mechanism, not subject matter, so
    # they belong in the built-in defaults as well as in a deployment's own prompt.
    shared = ("Violence and casualties are never major on their own",
              "are independent. An initiative-tier article can be minor")
    for frag in shared:
        if not all(frag in prompts[k][f] for k, f in (("classifier", "system"), ("batch_user", "user")))            or frag not in dflt:
            fails.append(f"rubric fragment missing from one of the prompt copies: {frag!r}")
    if "signal_score" in P._DEFAULT_PROMPTS["article_user"] or \
       "signal_score" in P._DEFAULT_PROMPTS["batch_user"]:
        fails.append("_DEFAULT_PROMPTS output contract still asks for signal_score")

    # The frontend reads the level, so it must survive the publish trim.
    if "signal_level" in P._DROP_EVENT or "signal_level" in P._DROP_ITEM:
        fails.append("signal_level is being dropped from published rows")
    if "signal_level" not in P._DROP_ATTESTATION:
        fails.append("signal_level should not ride on every attestation")
    return fails


def payload_check(paths):
    """Every published row must carry a real level, and the scale must not be mush again."""
    problems = []
    dist = {}
    for path in paths:
        data = json.load(io.open(path, encoding="utf-8"))
        rows = []
        if isinstance(data, dict) and "events" in data:
            rows = data["events"]
        elif isinstance(data, dict) and "solutions" in data:
            for sol in data["solutions"]:
                rows.extend(sol.get("events", []))
                for key in ("keyEvents", "keyOpinions"):
                    rows.extend((sol.get("narrative") or {}).get(key, []))
            rows.extend(data.get("recentEvents", []))
        elif isinstance(data, list):
            rows = data
        for ev in rows:
            lvl = P._signal_of(ev, ev.get("tier"))
            dist[lvl] = dist.get(lvl, 0) + 1
        print(f"  {os.path.basename(path)}: {len(rows)} rows")
    total = sum(dist.values()) or 1
    print("\n  distribution:", "  ".join(f"{k}:{dist.get(k, 0)}" for k in P.SIGNAL_LEVELS))
    for level in P.SIGNAL_LEVELS:
        share = dist.get(level, 0) / total
        if level == "major" and dist.get(level, 0) == 0 and total >= 20:
            problems.append("major is never used - the rubric is being ignored")
        if level == "minor" and share < 0.15 and total >= 20:
            problems.append(f"minor is under-used ({share:.0%}) - the scale is mush again")
    return problems, dist


def live_checks():
    """Run the anchors through the production classifier and judge the answers."""
    P.PROMPTS = P.load_prompts()
    cat_map, all_ids, core_ids, all_kws = P.load_categories()
    system_prompt, valid_ids = P._make_classifier_prompt(cat_map)
    profiles = P.load_source_profiles()
    arts = [{"title": t, "link": f"https://example.test/{i}", "date": "2026-11-30T08:00:00+00:00",
             "source": s, "snippet": t + "."} for i, (t, s, _, _, _) in enumerate(ANCHORS)]
    res = P._batch_classify(arts, system_prompt, valid_ids, profiles, batch_size=len(arts), hints={})
    if not res or len(res) != len(ANCHORS):
        return [f"classifier returned {0 if not res else len(res)} verdicts for {len(ANCHORS)} anchors"]
    problems, notes = [], []
    majors = 0
    print(f"{'levels an editor accepts':>26} {"got":>8}  {"tier":>28}  case")
    for (title, src, tiers, levels, why), got in zip(ANCHORS, res):
        glvl = got.get("signal_level")
        gtier = got.get("tier")
        if glvl == "major":
            majors += 1
        flag = "ok " if glvl in levels else "!! "
        print(f"{"/".join(sorted(levels)):>16} {str(glvl):>8}  {"|".join(str(t) for t in tiers):>16}"
              f"/{str(gtier):<11}  {flag}{title[:52]}")
        if title in MUST_NOT_BE_MAJOR and glvl == "major":
            problems.append(f"{why}: got major for {title!r}")
        if glvl not in levels:
            notes.append(f"{why}: wanted {'/'.join(sorted(levels))}, got {glvl} ({title[:48]})")
        if gtier not in tiers and got.get("me_relevant") is not False:
            notes.append(f"tier wanted {'/'.join(str(t) for t in tiers)}, got {gtier} ({title[:48]})")
    if majors == 0:
        problems.append("no anchor came back major - the top of the scale is unreachable again")
    if not any(r.get("signal_level") in P.SIGNAL_LEVELS for r in res):
        problems.append("classifier output has no valid signal_level")
    print(f"\n  major used on {majors}/{len(ANCHORS)} anchors")
    return problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--payload", action="append", default=[], help="published payload or archive to inspect")
    ap.add_argument("--live", action="store_true", help="run the anchors through the router")
    args = ap.parse_args()

    print("helpers and contracts:")
    fails = offline_checks()
    for f in fails:
        print("  FAIL", f)
    print("  ", "ok - helpers, prompts and publish contract" if not fails else f"{len(fails)} problem(s)")

    problems = list(fails)
    dist = {}
    if args.payload:
        print("\npublished rows:")
        p, dist = payload_check(args.payload)
        problems += p
        for m in p:
            print("  WARN", m)

    if args.live:
        print("\nanchors through the classifier:")
        p = live_checks()
        problems += p
        for m in p:
            print("  FAIL", m)

    print("\nresult:", "PASS" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
