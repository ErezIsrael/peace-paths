#!/usr/bin/env python3
"""Measure the *content* quality of what the pipeline publishes.

    python tools/eval-content.py                                # live archives
    python tools/eval-content.py --fixture tests/fixtures/published-events-2026-11-28.json
    python tools/eval-content.py --scope strict                 # initiative-only reading

It answers the four questions that a single pipeline run cannot:

  scope       - is each event actually about the tracker it sits in?
  redundancy  - how many rows are repeat coverage of one development?
  hygiene     - rolled live blogs, outlet suffixes, link roundups, tickers
  resolution  - does the number on the card mean anything (sentiment/signal spread,
                attestation share)

The scope pass uses the LLM as annotator against the tracker's own `description`
from categories.json, so it is a measurement of the same text the classifier was
given. It is calibrated two ways on purpose: `moderate` (initiative + developments
that change its odds) and `strict` (initiative only). Both are reported because the
truth sits between them; what matters is that the same fixture moves the same way
before and after a prompt change. Temperature 0 still varies by ~2 points between
runs, so treat single-digit differences as noise.
"""
import argparse
import collections
import importlib.util
import io
import json
import os
import re
import statistics
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import ptconfig  # which config this checkout can read: local files, or the shipped examples
# Set at run time from site.json's base_url (or --site-url). A measuring tool that carries one
# deployment's address measures that deployment and reports yours, which is the kind of result
# nobody notices is wrong.
SOLUTIONS_URL = None
ARCHIVE_URL = None


def resolve_site(mod, cli_url=None):
    base = (cli_url or mod.load_site().get("base_url") or "").rstrip("/")
    if not base:
        raise SystemExit("no base_url: set it in site.json or pass --site-url — measuring a site "
                         "you did not name is worse than measuring nothing")
    return base

TRACKER_PREFIX = re.compile(r"^\s*[-\[({|]?\s*(live|live updates|live blog|watch|report|"
                            r"video|analysis|opinion|preview|breaking|developing)\s*[:|\-]", re.I)
OUTLET_SUFFIX = re.compile(r"\s[-–—|]\s?[A-Za-z0-9' .&,#-]{2,30}$")
ROUNDUP = re.compile(r"\b\d{1,2}/\d{1,2}\s+links\b|links pt\d|\broundup\b", re.I)
TICKER = re.compile(r"^[A-Z]{2,6}\.\s|#[A-Za-z]+News|\bPTV\b")


def load_pipeline():
    spec = importlib.util.spec_from_file_location("peace_paths_pipeline",
                                                  os.path.join(ROOT, "ai-analyze-prod.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    ptconfig.point_at_config(mod, quiet=True)
    return mod


def text_of(ev, lang="en"):
    t = ev.get("text")
    if isinstance(t, dict):
        return t.get(lang) or t.get("en") or ""
    return t or ""


def fetch_live():
    req = urllib.request.Request(SOLUTIONS_URL, headers={"User-Agent": "papertrail-eval"})
    data = json.loads(urllib.request.urlopen(req, timeout=30).read())
    out = {}
    for sol in data.get("solutions", []):
        sid = sol["id"]
        try:
            req = urllib.request.Request(ARCHIVE_URL.format(sid), headers={"User-Agent": "papertrail-eval"})
            out[sid] = json.loads(urllib.request.urlopen(req, timeout=30).read()).get("events", [])
        except Exception as exc:
            print(f"  ⚠ {sid}: no archive ({exc})")
            out[sid] = sol.get("events", [])
    return out


# ── redundancy: the pipeline's own similarity, applied across a whole archive ──
def redundancy(events, mod, threshold=0.40):
    docs = []
    for e in events:
        raw = text_of(e)
        docs.append((set(mod._event_tokens(raw)), mod._event_entities(raw)))
    df = collections.Counter()
    for toks, _ in docs:
        df.update(toks)
    n = max(len(docs), 1)

    def wt(t):
        return 1.0 / (1.0 + df[t] / n)

    def sim(i, j):
        ta, tb = docs[i][0], docs[j][0]
        if not ta or not tb:
            return 0.0
        small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
        if len(small) >= 4 and small <= big:
            return 1.0
        inter = ta & tb
        if not inter:
            return 0.0
        score = sum(wt(t) for t in inter) / sum(wt(t) for t in ta | tb)
        ea, eb = docs[i][1], docs[j][1]
        if ea and eb and not (ea & eb):
            score *= 0.5
        return score

    used, groups = set(), []
    for i in range(len(docs)):
        if i in used:
            continue
        g = [i]
        used.add(i)
        for j in range(i + 1, len(docs)):
            if j in used:
                continue
            if sim(i, j) >= threshold:
                g.append(j)
                used.add(j)
        if len(g) > 1:
            groups.append(g)
    return groups


# ── scope: LLM annotator, same two readings ──
SCOPE_RULES = {
    "moderate": ("IN SCOPE if the item either (a) is about this initiative or process itself - its "
                 "diplomacy, implementation, backers, opponents or obstacles - or (b) is a development "
                 "in the same conflict that materially changes the initiative's odds (violence that "
                 "undermines a ceasefire, sanctions, a leadership change, a court ruling). "
                 "OFF TOPIC: other countries and conflicts, pure human-interest stories, sports and "
                 "arts, culture-war commentary, link roundups, and items whose only connection to the "
                 "tracker is a shared keyword or a shared actor."),
    "strict": ("A news item is IN SCOPE only if it is about this specific initiative or process: its "
               "diplomacy, its implementation, its obstacles, or a development that changes its odds. "
               "Items that merely share the region, the actors, or a passing keyword are OFF TOPIC "
               "(general war reporting, human-interest stories, third-country politics, op-eds about "
               "unrelated conflicts)."),
}


def scope_judge(mod, name, description, events, reading):
    lines = "\n".join("{}. {}".format(i + 1, text_of(e)[:120]) for i, e in enumerate(events))
    shape = 'Respond with JSON: {"in_scope": [ids], "off_topic": [ids]} - every id exactly once.'
    user = ("TRACKER: " + name + "\nWHAT IT TRACKS: " + (description or "") + "\n\n"
            + SCOPE_RULES[reading] + "\n\n" + lines + "\n\n" + shape)
    body = {"model": mod.AI_MODEL,
            "messages": [{"role": "system", "content": "You judge whether news items fall inside a tracker's stated scope. JSON only."},
                         {"role": "user", "content": user}],
            "max_tokens": min(6000, max(800, 60 * len(events))), "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "chat_template_kwargs": {"enable_thinking": False}}
    resp = mod._post_llm(body, timeout=900)
    if resp is None:
        return None
    parsed = mod._safe_json(resp["choices"][0]["message"]["content"]) or {}
    ins = [i for i in parsed.get("in_scope", []) if isinstance(i, int)]
    off = [i for i in parsed.get("off_topic", []) if isinstance(i, int)]
    return ins, off


def _fold_score(score, tier=None):
    """A fixture written before the three levels existed: fold its 1-10 grade."""
    try:
        s = float(score)
    except (TypeError, ValueError):
        return "(unscored)"
    if s >= 8 and tier != "context":
        return "major"
    return "notable" if s >= 5 else "minor"


def scope_judge_chunked(mod, name, description, events, reading, chunk=25):
    """Judge in chunks of 25 and merge.

    A single 114-row list invites the degenerate answer — every id in whichever array the model writes
    first — and the first version of this tool read that as a clean verdict. Numbering restarts per
    chunk, so a short answer about 25 rows is a short answer, not a truncated one.
    """
    ins, off = set(), set()
    for start in range(0, len(events), chunk):
        part = events[start:start + chunk]
        got = scope_judge(mod, name, description, part, reading)
        if got is None:
            return None
        a, b = got
        for i in a:
            if 1 <= i <= len(part):
                ins.add(start + i)
        for i in b:
            if 1 <= i <= len(part):
                off.add(start + i)
    return sorted(ins), sorted(off)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture", help="JSON: {solutions: {id: [events]}} or {id: [events]}")
    ap.add_argument("--scope", choices=("moderate", "strict", "both"), default="moderate")
    ap.add_argument("--no-scope", action="store_true", help="skip the LLM scope pass")
    ap.add_argument("--dup-threshold", type=float, default=0.40)
    ap.add_argument("--site-url", help="which site to measure; defaults to site.json's base_url")
    args = ap.parse_args()

    mod = load_pipeline()
    base = resolve_site(mod, args.site_url)
    globals()["SOLUTIONS_URL"] = base + "/data.json"
    globals()["ARCHIVE_URL"] = base + "/events/{}.json"
    if args.fixture:
        raw = json.load(io.open(args.fixture, encoding="utf-8"))
        archives = raw.get("solutions", raw)
    else:
        archives = fetch_live()

    cats_path, cats_mock = ptconfig.resolve("categories.json")
    cats = json.load(io.open(cats_path, encoding="utf-8"))
    cat_by_id = {c["id"]: c for c in cats}
    print(f"tracker descriptions read from {os.path.basename(cats_path)}"
          + (" (this checkout has no local config)" if cats_mock else ""))

    all_events = [e for evs in archives.values() for e in evs]
    print(f"archives: {len(archives)} trackers, {len(all_events)} published events\n")

    sent = collections.Counter()
    sigs, hygiene = [], {"outlet": 0, "tracker": 0, "roundup": 0, "ticker": 0}
    tiers = collections.Counter()
    levels = collections.Counter()
    attest = 0
    for e in all_events:
        sent[e.get("sentiment")] += 1
        sigs.append(e.get("signal_score") or 0)
        levels[e.get("signal_level") or _fold_score(e.get("signal_score"), e.get("tier"))] += 1
        tiers[e.get("tier", "(untiered)")] += 1
        if e.get("attestations"):
            attest += 1
        t = text_of(e)
        if OUTLET_SUFFIX.search(t):
            hygiene["outlet"] += 1
        if TRACKER_PREFIX.search(t):
            hygiene["tracker"] += 1
        if ROUNDUP.search(t):
            hygiene["roundup"] += 1
        if TICKER.search(t):
            hygiene["ticker"] += 1
    n = max(len(all_events), 1)
    print("resolution of the numbers on the card")
    print(f"  sentiment : {dict(sent)}  → negative share {100*sent['negative']/n:.0f}%")
    print(f"  signal    : min {min(sigs)} median {statistics.median(sigs)} max {max(sigs)}; "
          f"exactly 5 (the default): {100*sigs.count(5)/n:.0f}%; ≥9: {100*sum(1 for s in sigs if s>=9)/n:.0f}%")
    # The three levels replaced that number. A scale where `major` is never used is the same
    # failure in a new costume, so it is printed next to the distribution, not below it.
    lv = [levels.get(k, 0) for k in ("major", "notable", "minor")]
    print(f"  levels    : major {lv[0]} ({100*lv[0]/n:.0f}%)  notable {lv[1]} ({100*lv[1]/n:.0f}%)  "
          f"minor {lv[2]} ({100*lv[2]/n:.0f}%)")
    if lv[0] == 0:
        print("              ⚠ 'major' is never used — the top of the scale is unreachable")
    if lv[2] == 0:
        print("              ⚠ 'minor' is never used — the scale is mush again")
    print(f"  tiers     : {dict(tiers)}")
    print(f"  attestations: {attest}/{n} events ({100*attest/n:.0f}%) carry a second source")
    print(f"  text hygiene: outlet-suffixed {hygiene['outlet']} ({100*hygiene['outlet']/n:.0f}%), "
          f"live/tracker prefix {hygiene['tracker']}, link roundups {hygiene['roundup']}, tickers {hygiene['ticker']}")

    print("\nredundancy (IDF-weighted title similarity, threshold %.2f)" % args.dup_threshold)
    tot_dup = 0
    for sid, evs in archives.items():
        if not evs:
            continue
        groups = redundancy(evs, mod, args.dup_threshold)
        dup = sum(len(g) - 1 for g in groups)
        tot_dup += dup
        if groups:
            print(f"  {sid[:36]:36s} {len(groups)} groups, {dup} repeat rows of {len(evs)} "
                  f"({100*dup/len(evs):.0f}%)")
            for g in sorted(groups, key=len, reverse=True)[:2]:
                print("      • " + " || ".join(text_of(evs[i])[:48] for i in g[:3]))
    print(f"  TOTAL repeat rows: {tot_dup}/{len(all_events)} ({100*tot_dup/n:.0f}%)")

    if args.no_scope:
        return 0
    readings = ("moderate", "strict") if args.scope == "both" else (args.scope,)
    for reading in readings:
        print(f"\nscope against each tracker's own description ({reading} reading)")
        tot_in = tot_n = tot_unanswered = 0
        for sid, evs in archives.items():
            if not evs:
                continue
            cat = cat_by_id.get(sid, {})
            if not cat:
                print(f"   ⚠ {sid[:36]:36s} no row in {os.path.basename(cats_path)} — the judge is "
                      "given the tracker id alone, which is not a description")
            name = cat.get("name")
            name = name.get("en") if isinstance(name, dict) else name
            desc = cat.get("description")
            desc = desc.get("en") if isinstance(desc, dict) else desc
            ids = set(range(1, len(evs) + 1))
            res = scope_judge_chunked(mod, name or sid, desc, evs, reading)
            if res is None:
                print(f"  {sid[:36]:36s} LLM unavailable")
                continue
            ins, off = res
            # The judge is asked for every id exactly once, and a long list is exactly where a model
            # drops off the end. Rows it never answered were being counted as off topic: a partial
            # answer then reads as a content verdict (23% in scope on a tracker the same judge later
            # placed 77/77 inside its scope). Ask once more, and if it is still incomplete, measure
            # only what it actually answered and say how many rows that is.
            unanswered = sorted(ids - (set(ins) | set(off)))
            contradictory = sorted(set(ins) & set(off))
            if unanswered or contradictory:
                print(f"   ↻ {sid[:36]:36s} answer covered {len(ids) - len(unanswered)}/{len(ids)} rows "
                      f"({len(unanswered)} unanswered, {len(contradictory)} in both lists) — asking again")
                res2 = scope_judge_chunked(mod, name or sid, desc, evs, reading)
                if res2 is not None:
                    ins, off = res2
                    unanswered = sorted(ids - (set(ins) | set(off)))
                    contradictory = sorted(set(ins) & set(off))
            covered = len(ids) - len(unanswered)
            # Same question, asked a second time. The scope judge is an LLM reading prose against a
            # paragraph of editorial description, and its first version was quoted as a precise
            # percentage after one pass. Repeatability is now printed next to the number, because a
            # spread of 20 points on the same archive is the finding, not a footnote to it.
            again = scope_judge_chunked(mod, name or sid, desc, evs, reading)
            agree = None
            if again is not None:
                a2 = set(ins) - set(off)
                b2 = set(again[0]) - set(again[1])
                union = a2 | b2
                agree = 100 * len(a2 & b2) / len(union) if union else 100.0
            tot_in += len(set(ins) - set(off))
            tot_n += covered
            tot_unanswered += len(unanswered)
            in_now = len(set(ins) - set(off))
            flag = "  ⚠" if covered and in_now / covered < 0.5 else "   "
            note = f"  ({len(unanswered)} rows unanswered, not counted)" if unanswered else ""
            rep = f"   repeat agreement {agree:3.0f}%" if agree is not None else ""
            if agree is not None and agree < 70:
                rep += "  ⚠ this tracker's scope number is noise, not measurement"
            print(f" {flag} {sid[:36]:36s} {in_now:3d}/{covered:3d} in scope"
                  f" ({100*in_now/max(covered, 1):3.0f}%){note}{rep}")
        print(f"  TOTAL: {tot_in}/{tot_n} = {100*tot_in/max(tot_n, 1):.0f}% of the rows the judge "
              f"answered are about their tracker ({tot_unanswered} rows went unanswered)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
