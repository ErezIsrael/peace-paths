"""A3: does asking twice make the tier label trustworthy enough to publish a consequence on?

The tier (initiative / context) decides published things: whether a row counts as initiative
progress, whether it may carry a milestone, whether it feeds the momentum sentence. And the label
does not reproduce itself — audit 31 measured the site's own classifier ask, byte for byte, at
temperature 0, agreeing with the operator on 13, 13 and 12 of 23 anchors across three runs. The
same article changes tier between identical runs, because the batch it sits in changes.

So this asks the same question about the same row twice, and asks it two different ways:

  pass A    the site's own batch ask, in one batch order
  pass A2   the same ask, same words, batched in the opposite order
  confirm   the same definition, one row at a time, nothing else in the context

`consensus` then keeps a tier only where two asks agree, and falls back to `context` where they do
not — the conservative direction, because a context row that should have been an initiative row
costs a tracker one missed step, while an initiative row that should have been context invents a
step that never happened.

Scoring is against the operator's intended tier (the anchors in tools/ab-tier.py, which is where the
editorial calls live). The question is not "does the model agree with itself" — a model can agree
with itself wrongly — it is whether the disagreement is where the errors are.

  python tools/tier-reask.py [--rows N] [--corpus PATH]
"""
import argparse
import importlib.util
import io
import json
import os
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)

# The anchors and the corpus builder live in tools/ab-tier.py; reuse them rather than keeping a
# second copy of the operator's editorial calls, which is how a measurement starts disagreeing
# with itself.
spec = importlib.util.spec_from_file_location("abtier", os.path.join(ROOT, "tools", "ab-tier.py"))
AB = importlib.util.module_from_spec(spec)
spec.loader.exec_module(AB)
P = AB.P                       # engine module, already configured by ab-tier
valid = AB.valid
profiles = AB.profiles
A_SYSTEM = AB.A_SYSTEM


def tier_line_of(system):
    """The definition in force, quoted out of the site's own ask."""
    hits = [l for l in system.split("\n") if l.strip().startswith("- tier:")]
    if len(hits) != 1:
        raise SystemExit(f"expected exactly one '- tier:' line in the site's classifier ask, "
                         f"got {len(hits)} — the re-ask would not be asking the same question")
    return hits[0].lstrip("- ").strip()


CONFIRM = """You are checking one existing judgement, not making a new one.

The definition in force, unchanged:
{TIER}

The tracker it was filed under: {TRACKER}

The article:
Title: {TITLE}
Snippet: {SNIPPET}
Publisher: {SOURCE}

Apply that definition to this one article. Answer with exactly one word: initiative or context."""


def confirm_one(row, tier_line):
    msg = [{"role": "user", "content": CONFIRM.replace("{TIER}", tier_line)
            .replace("{TRACKER}", row["feed"]).replace("{TITLE}", row["title"])
            .replace("{SNIPPET}", (row["snippet"] or "")[:400]).replace("{SOURCE}", row["source"] or "")}]
    raw = P._llm_chat(msg, max_tokens=8, temperature=0.0, timeout=90, raw_text=True)
    txt = (raw or "").strip().lower()
    for word in ("initiative", "context"):
        if word in txt:
            return word
    return None


def ask_all(rows, system, label):
    arts = [{"title": r["title"], "snippet": r["snippet"], "link": "", "date": "",
             "source": r["source"] or "", "feed": r["feed"]} for r in rows]
    got = []
    for i in range(0, len(arts), 8):
        got.extend(P._batch_classify(arts[i:i + 8], system, valid, profiles, batch_size=8))
        time.sleep(0.4)
    for r, g in zip(rows, got):
        r[label] = g
    return got


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default=os.path.join(ROOT, "tests", "fixtures",
                                                     "tier-corpus-2026-12-01.json"))
    ap.add_argument("--data", default=os.path.join(ROOT, "app", "data.json"))
    ap.add_argument("--rows", type=int, default=0,
                    help="also spend this many published rows on the confirm ask, to price a run")
    args = ap.parse_args()

    class A:
        corpus, data = args.corpus, args.data
    corpus = AB.corpus_rows(A)

    rows = []
    for sub, want, why in AB.ANCHORS:
        hit = next((c for c in corpus if sub.lower() in (c["title"] or "").lower()), None)
        if not hit:
            print(f"  ! anchor not in corpus: {sub}")
            continue
        rows.append({"title": hit["title"], "snippet": hit["snippet"], "source": hit["source"],
                     "feed": hit["tracker"], "want": want, "published": hit["tier"]})
    print(f"{len(rows)} anchors · model {P.AI_MODEL or '(server default)'}\n")

    tier_line = tier_line_of(A_SYSTEM)
    ask_all(rows, A_SYSTEM, "A")
    ask_all(list(reversed(rows)), A_SYSTEM, "A2")     # same words, different batch neighbours
    for r in rows:
        r["C"] = {"tier": confirm_one(r, tier_line)} if (r["A"] or {}).get("tier") else None
        time.sleep(0.2)

    print(f"{'anchor':56} {'want':10} {'A':11} {'A2':11} {'confirm':11}")
    print("-" * 104)
    for r in rows:
        a = (r["A"] or {}).get("tier") or "-"
        a2 = (r["A2"] or {}).get("tier") or "-"
        c = (r["C"] or {}).get("tier") or "-"
        flag = "" if a == a2 == (c or a2) else "   ← disagreement"
        print(f"{r['title'][:55]:56} {r['want']:10} {a:11} {a2:11} {c:11}{flag}")

    def agree(x, y):
        return sum(1 for r in rows if (r[x] or {}).get("tier") == (r[y] or {}).get("tier"))

    n = len(rows)
    print(f"\nself-consistency: A vs A2 (same ask, different batch) agree on {agree('A','A2')}/{n}; "
          f"A vs confirm agree on {agree('A','C')}/{n}")

    def score(label_of):
        ok = wrong = 0
        for r in rows:
            if label_of(r) == r["want"]:
                ok += 1
            else:
                wrong += 1
        return ok, wrong

    def consensus(r):
        ta, tb = (r["A"] or {}).get("tier"), (r["A2"] or {}).get("tier")
        if ta and ta == tb:
            return ta
        return "context" if (ta or tb) else None

    for name, fn in (("first ask alone (what the site does today)", lambda r: (r["A"] or {}).get("tier")),
                     ("second ask instead", lambda r: (r["A2"] or {}).get("tier")),
                     ("confirm ask alone", lambda r: (r["C"] or {}).get("tier")),
                     ("consensus of two asks, context on disagreement", consensus)):
        ok, wrong = score(fn)
        print(f"  {name:52} {ok:2}/{n} agree with the intended tier, {wrong} do not")

    if args.rows:
        pool = [c for c in corpus if c.get("tier") == "initiative"
                and (c["title"], c["snippet"]) not in {(r["title"], r["snippet"]) for r in rows}]
        pool = pool[:args.rows]
        moved = 0
        for row in pool:
            row["feed"] = row["tracker"]
            v = confirm_one(row, tier_line)
            if v and v != "initiative":
                moved += 1
            time.sleep(0.2)
        print(f"\ncost, measured: {len(pool)} published rows already called initiative; the confirm ask "
              f"moved {moved} of them to context ({(moved / len(pool) * 100 if pool else 0):.0f}%). "
              f"That many extra single-row calls is what a run pays for this guard.")


if __name__ == "__main__":
    main()
