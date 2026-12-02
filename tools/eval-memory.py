#!/usr/bin/env python3
"""Judge whether the published milestone timeline contains turning points or day reports.

The narrative prompt asks for "ONLY events from the last 7 days that are genuine turning
points for the long-term arc", and what lands instead is mostly the loudest report of the
day: for the Iran-US *peace process* the live timeline led with "Iran fired drones at a US
radar in Bahrain for the third time in five days".

    python tools/eval-memory.py                     # judge what is live now
    python tools/eval-memory.py --save memory.json  # and keep it as a fixture
    python tools/eval-memory.py --fixture memory.json
    python tools/eval-memory.py --since 2026-11-29  # only milestones from that date

The judge is the model, against each tracker's own description from categories.json, at
temperature 0. Expect ±1 item of movement between runs; single-digit differences are noise.
"""
import argparse
import gzip
import hashlib
import importlib.util
import io
import json
import os
import sys
import urllib.request
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
# Both are set at run time: SITE from site.json's base_url, TRACKERS from this checkout's
# categories.json. The ids used to be typed in from one site, so the tool could only ever judge
# that site's milestones and would silently judge nobody else's.
SITE = None
TRACKERS = []


def load_pipeline():
    spec = importlib.util.spec_from_file_location("peace_paths_pipeline",
                                                  os.path.join(ROOT, "ai-analyze-prod.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "papertrail-eval",
                                               "Accept-Encoding": "gzip"})
    body = urllib.request.urlopen(req, timeout=40).read()
    return json.loads(gzip.decompress(body))


def collect(since=None):
    rows = []
    for sid in TRACKERS:
        try:
            arc = get_json(f"{SITE}/events/{sid}.json")
        except Exception as e:
            print(f"  ⚠ archive {sid}: {e}")
            continue
        for m in arc.get("milestones") or []:
            if since and (m.get("date") or "") < since:
                continue
            rows.append({"tracker": sid, "date": m.get("date", ""), "en": (m.get("en") or "").strip()})
    return rows


JUDGE_SYSTEM = (
    "You audit the timeline of a tracked peace initiative. A milestone must be a TURNING "
    "POINT for that initiative: something that changed the course of the process and still "
    "matters months later - an agreement signed or collapsed, a new party or forum joining, "
    "a phase change, a recognition, a sanctions or prisoner deal, a formally adopted plan, "
    "a process killed or revived.\n"
    "A DAY REPORT is what any news day produces: a strike, casualties, an arrest, a seizure, "
    "a statement, a condemnation, a meeting that ended without a decision, a report about "
    "what someone said. Even if it is important, it is not a turning point for the initiative.\n"
    "VAGUE means the sentence cannot be placed without more context.\n"
    'Output ONLY JSON: {"verdicts":[{"i":<int>,"verdict":"turning_point|day_report|vague"}]}')


def judge(mod, rows, cats):
    verdicts = {}
    for start in range(0, len(rows), 12):
        batch = rows[start:start + 12]
        lines = []
        for n, r in enumerate(batch, 1):
            desc = cats.get(r["tracker"], {}).get("description", "")
            lines.append(f"[{n}] initiative: {r['tracker']} — {desc[:180]}\n     milestone ({r['date']}): {r['en'][:220]}")
        out = mod._llm_chat(
            [{"role": "system", "content": JUDGE_SYSTEM},
             {"role": "user", "content": "\n".join(lines) + "\n\nJudge every numbered milestone."}],
            max_tokens=1200, temperature=0.0, timeout=180)
        if not out:
            print("  ⚠ judge call failed")
            continue
        try:
            data = json.loads(out) if isinstance(out, str) else out
            for v in data.get("verdicts", []):
                idx = int(v.get("i", 0)) - 1
                if 0 <= idx < len(batch):
                    verdicts[batch[idx]["en"]] = v.get("verdict", "vague")
        except Exception as e:
            print(f"  ⚠ judge output unparsed: {e}")
    return verdicts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture")
    ap.add_argument("--site-url", help="which site to judge; defaults to site.json's base_url")
    ap.add_argument("--save")
    ap.add_argument("--since", help="only judge milestones dated on/after YYYY-MM-DD")
    ap.add_argument("--only-new", metavar="BEFORE.json",
                    help="judge only milestones that are not in this earlier snapshot "
                         "(a milestone's date is the date of the event, not the date it was "
                         "proposed, so a snapshot diff is how new proposals are isolated)")
    args = ap.parse_args()

    rows = json.load(io.open(args.fixture, encoding="utf-8")) if args.fixture else collect(args.since)
    if args.since and args.fixture:
        rows = [r for r in rows if (r.get("date") or "") >= args.since]
    if args.only_new:
        old = {(r.get("tracker"), (r.get("en") or "").strip().lower())
               for r in json.load(io.open(args.only_new, encoding="utf-8"))}
        rows = [r for r in rows if (r["tracker"], (r.get("en") or "").strip().lower()) not in old]
    if not rows:
        print("no milestones")
        return 1
    if args.save:
        json.dump(rows, io.open(args.save, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(f"saved {len(rows)} milestones -> {args.save}")

    mod = load_pipeline()
    sys.path.insert(0, HERE)
    import ptconfig
    ptconfig.point_at_config(mod, quiet=True)
    SITE = (args.site_url or mod.load_site().get("base_url") or "").rstrip("/")
    if not SITE:
        raise SystemExit("no base_url: set it in site.json or pass --site-url")
    if not args.fixture:
        cat_map, _all_ids, _core, _kws = mod.load_categories()
        TRACKERS = list(cat_map)
    cat_map, _ids, _core, _kw = mod.load_categories()
    cats = {c["id"]: c for c in cat_map.values()} if isinstance(cat_map, dict) else {}
    if not cats:
        cats = {c.get("id"): c for c in (cat_map if hasattr(cat_map, "values") else [])}

    verdicts = judge(mod, rows, cats)
    counts = Counter(verdicts.get(r["en"], "unjudged") for r in rows)
    n = len(rows)
    judged = n - counts.get("unjudged", 0)
    print(f"\nmilestones judged: {n} ({judged} by the model)")
    for k in ("turning_point", "day_report", "vague", "unjudged"):
        if counts.get(k):
            print(f"  {k:12} {counts[k]:3}  ({100 * counts[k] / n:.0f}%)")
    print("\nexamples:")
    for want in ("turning_point", "day_report"):
        got = [r for r in rows if verdicts.get(r["en"]) == want][:3]
        for r in got:
            print(f"  [{want:12}] {r['tracker'][:22]:22} {r['date']} {r['en'][:78]}")
    tp = counts.get("turning_point", 0)
    print(f"\nSHARE OF TIMELINE SLOTS THAT ARE TURNING POINTS: {tp}/{n} = {100 * tp / n:.0f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
