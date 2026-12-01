"""Does a sharper definition of the two tiers change what the classifier answers?

Variant A is the site's current classifier ask, byte-identical. Variant B changes one thing: the
tier paragraph and the sentence that says an article about the same war is context. The definition
in A keys 'initiative' off the tracker ("about that initiative or process itself"), which inverts on
a tracker whose name is a conflict: there the fighting *is* the process, so the shooting reads as
initiative-tier and rows about the terms of the ceasefire read as context.

B keys it off what the article is an action of: a step by a party to the process, or a fact about
the process's terms. Everything else in the ask is untouched, so any change in the answers belongs
to those two sentences.

Anchors are rows taken from the running deployment's memory; the intended tier next to each is the
operator's editorial call, written down so the disagreement is visible rather than assumed.

The fixture must be built from the pipeline's own untrimmed `data.json`, not from the published
archive: `tests/fixtures/tier-corpus-<date>.json` carries `{title, snippet, source, tier, tracker}` rows.
Asking about a row with an empty snippet asks a different and harder question — measured on 23
anchors built from the published archive, which slims `snippet` out, four of them came back
`me_relevant: false` for no reason a reader would accept. Feed it real snippets.

The result, run three times on 2026-12-01 with 23 anchors: the control — the site's own words, byte
for byte, at temperature 0 — agreed with the intended tier on 13, 13 and 12 of 23. The sharper
definition agreed on 12 and then 11, moving 5 answers of which two were in the wanted direction, two
against it and one into a dropped key. **The site's wording was left alone.**

Two things that measurement teaches, both recorded here so nobody re-runs the same idea expecting a
clean answer:

- The control does not reproduce itself. Asking the same model the same question about the same
  article gives a different tier on a third of the borderline rows, because the batch it sits in
  changes. A tier label is one run's judgement, not a fact about the article — which is a reason the
  archive keeps the first verdict (it does, through the seen store) rather than re-asking.
- The disagreement that remains is not a wording problem. Six anchors read as `context` under both
  wordings and would need the classifier to care about facts the title and 300 characters do not
  carry. A tier paragraph edit that reads better is not automatically a better classifier.

  python tools/ab-tier.py [--variant-b] [--corpus PATH]
"""
import argparse, importlib.util, io, json, os, sys, time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)
spec = importlib.util.spec_from_file_location("pt", os.path.join(ROOT, "ai-analyze-prod.py"))
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ptconfig  # reads the deployment's config, or the shipped examples
ptconfig.point_at_config(P, quiet=False)
P.AI_MODEL = P._resolve_model()
P.PROMPTS = P.load_prompts()
cat_map, valid, core_ids, all_kws = P.load_categories()
profiles = P.load_source_profiles()

A_SYSTEM = P.PROMPTS["classifier"]["system"]

# Variant B rewrites exactly two sentences of the site's own ask. They are located by prefix rather
# than pasted in, so the harness cannot quietly run against a stale copy of the config.
TIER_PREFIX = "- tier:"
RULE7_PREFIX = "7. An article about the same war"
TIER_NEW = ("- tier: judge by **what the article is an action of**, not by whether the tracker's subject "
            "appears in it. 'initiative' = a step taken by a party to the tracked process, or a fact about "
            "the terms of that process: its lines on the ground, aid, prisoners, deployments, recognition, "
            "sanctions, documents, votes, stages of implementation. 'context' = the fighting, the politics "
            "and the argument around it: strikes, casualties, arrests, court cases, polls, elections whose "
            "own subject is a country's politics, opinion, analysis. A tracker named after a fighting is "
            "still a process with terms: the shooting is context, what the parties decide about it is "
            "initiative.")
RULE7_NEW = ("7. Reporting on the fighting around a tracked process is 'context' even when the tracker is "
             "named after that fighting; reporting on what the parties decide about that process's terms is "
             "'initiative'. Example: a UN rapporteur being detained at an airport is not the two-state "
             "initiative, even though she reports on the occupied territories.")


def variant_b(system):
    lines = system.split(chr(10))
    for prefix, new in ((TIER_PREFIX, TIER_NEW), (RULE7_PREFIX, RULE7_NEW)):
        hits = [i for i, l in enumerate(lines) if l.strip().startswith(prefix)]
        if len(hits) != 1:
            raise SystemExit(f"variant B expects exactly one line starting {prefix!r} in the site's "
                             f"classifier ask, found {len(hits)} — the experiment would not be "
                             f"single-variable")
        lines[hits[0]] = new
    return chr(10).join(lines)


# (title substring, intended tier, why the operator reads it that way)
ANCHORS = [
    # steps by a party to a tracked process, or facts about its terms -> initiative
    ("Qatar pushes to revive US-Iran talks", "initiative", "a mediator acting on the process"),
    ("Iran proposes reopening Strait of Hormuz", "initiative", "a party naming terms"),
    ("Haley Demands Trump End Iran Talks", "initiative", "a fight over the process itself"),
    ("Board of Peace briefs Trump, UN on Gaza ceasefire", "initiative", "the body implementing the plan meets"),
    ("Hamas urges real ceasefire in Gaza and repeats commitment to disarm", "initiative", "a party speaks to the terms"),
    ("Gulf states lay track around Hormuz", "initiative", "the tracked corridor itself moving"),
    ("call for Palestinian elections in early 2027", "initiative", "recognising states acting on the process"),
    ("From Corridor to Network", "initiative", "what happened to the tracked corridor"),
    ("Norway warns Gaza ceasefire remains", "initiative", "a backer of the process assessing it"),
    # the fighting, the courts, the polls, another country's politics -> context
    ("Houthi rebels kill 60 Yemeni soldiers", "context", "fighting, not terms"),
    ("reasonable grounds", "context", "an accountability finding, not a step"),
    ("Israel's top court demands answers from IDF", "context", "a court case about conduct"),
    ("Spain Lurches Right in Snap Elections", "context", "a country's own politics"),
    ("Poll shows GOP midterm voters", "context", "polling of opinions"),
    ("settlers set fire to churches", "context", "violence on the ground"),
    ("Italian court orders trial of six accused", "context", "a criminal case in a third country"),
    ("troops came under fire in Gaza", "context", "gunfire, even near a ceasefire line"),
    ("execute first Palestinian prisoner", "context", "punishment, not the process's terms"),
    # where the operator and the current ask disagree today
    ("creeping spectre of annexation", "initiative", "the annexation process addressed head on"),
    ("Yellow Line", "initiative", "a line on the ground implementing the plan"),
    ("stop blocking aid into Gaza", "initiative", "aid is one of the plan's terms"),
    ("Israel's Biggest Telco Works With Saudis", "initiative", "normalisation proceeding underneath the politics"),
    ("Strategic junction in Binyamin faces PA-funded takeover", "initiative", "sovereignty facts on the annexation tracker"),
    ("Sanctions sink London arm", "initiative", "sanctions biting is the pressure track of the Iran process"),
]


def corpus_rows(args):
    """Rows with real snippets. The published archive slims `snippet` out, so a saved corpus file is
    only usable if it was built before that; otherwise build it here from the pipeline's own
    untrimmed data.json."""
    if os.path.exists(args.corpus):
        rows = json.load(io.open(args.corpus, encoding="utf-8"))
        empty = sum(1 for r in rows if not (r.get("snippet") or "").strip())
        if empty == len(rows):
            raise SystemExit(f"{args.corpus}: every row has an empty snippet, so the classifier would "
                             "be answering from titles alone. Point --corpus at a file built from the "
                             "pipeline's untrimmed data.json, or delete it and let this tool build one.")
        return rows
    if not os.path.exists(args.data):
        raise SystemExit(f"no corpus at {args.corpus} and no {args.data} to build one from — run the "
                         "pipeline once, or pass --corpus")
    d = json.load(io.open(args.data, encoding="utf-8"))
    rows = []
    for sol in d.get("solutions") or []:
        for ev in sol.get("events") or []:
            rows.append({"tracker": sol["id"], "tier": ev.get("tier"),
                         "signal": ev.get("signal_level"),
                         "title": (ev.get("text") or {}).get(P.WORK_LANG) or "",
                         "snippet": (ev.get("snippet") or "")[:300], "source": ev.get("source")})
    print(f"  built {len(rows)} rows from {args.data} "
          f"({sum(1 for r in rows if r['snippet'])} carry a snippet)")
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--variant-b", action="store_true", help="run B as well")
    ap.add_argument("--corpus", default="tests/fixtures/tier-corpus-2026-12-01.json")
    ap.add_argument("--data", default="app/data.json",
                    help="untrimmed pipeline output to build the corpus from")
    args = ap.parse_args()

    corpus = corpus_rows(args)
    rows = []
    for sub, want, why in ANCHORS:
        hit = next((c for c in corpus if sub.lower() in (c["title"] or "").lower()), None)
        if not hit:
            print(f"  ! anchor not found in corpus: {sub}")
            continue
        rows.append({"title": hit["title"], "snippet": hit["snippet"], "source": hit["source"],
                     "link": "", "date": "", "feed": hit["tracker"], "want": want, "why": why,
                     "published": hit["tier"]})
    print(f"{len(rows)} anchors loaded from the live archive\n")

    def run(system, label):
        arts = [{"title": r["title"], "snippet": r["snippet"], "link": "", "date": "",
                 "source": r["source"] or "", "feed": r["feed"]} for r in rows]
        out = []
        for i in range(0, len(arts), 8):
            chunk = arts[i:i + 8]
            got = P._batch_classify(chunk, system, valid, profiles, batch_size=8)
            out.extend(got)
            time.sleep(0.5)
        for r, g in zip(rows, out):
            r[label] = g
        return out

    run(A_SYSTEM, "A")
    if args.variant_b:
        run(variant_b(A_SYSTEM), "B")

    header = f"{'anchor':58} {'want':10} {'published':9} {'A':9} "
    if args.variant_b:
        header += "B"
    print(header)
    print("-" * 110)
    fixed = broke = stable = 0
    for r in rows:
        a = (r["A"] or {}).get("tier") or "-"
        b = ((r["B"] or {}).get("tier") or "-") if args.variant_b else ""
        rel = (r["A"] or {}).get("me_relevant")
        note = " (A judged it out of scope)" if rel is False else ""
        print(f"{r['title'][:57]:58} {r['want']:10} {r['published']:9} {a:9} {b:9}{note}")
    print()

    def score(label):
        ok = wrong = dropped = 0
        for r in rows:
            got = (r.get(label) or {}).get("tier")
            rel = (r.get(label) or {}).get("me_relevant")
            if rel is False:
                dropped += 1
            if got == r["want"]:
                ok += 1
            else:
                wrong += 1
        return ok, wrong, dropped

    ok, wrong, dropped = score("A")
    print(f"variant A (the site's own words today): {ok} agree with the intended tier, {wrong} do not, "
          f"{dropped} judged the article out of scope")
    if args.variant_b:
        okB, wrongB, droppedB = score("B")
        print(f"variant B (what the article is an action of): {okB} agree, {wrongB} do not, "
              f"{droppedB} judged out of scope")
        moved = [(r["title"][:52], r["published"] or "-",
                  (r["A"] or {}).get("tier") or "out of scope",
                  (r["B"] or {}).get("tier") or (r["B"] and "no tier answered") or "out of scope")
                 for r in rows if (r["A"] or {}).get("tier") != (r["B"] or {}).get("tier")]
        print(f"\n{len(moved)} answer(s) changed by the two edited sentences:")
        for title, pub, a, b in moved:
            print(f"   {title:54} published {pub:9} A {a:13} B {b}")


if __name__ == "__main__":
    main()
