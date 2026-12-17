#!/usr/bin/env python3
"""W7: the LLM-confirmed paraphrase fold behaves the way its safety depends on.

`llm_paraphrase_fold` deletes rows, so it ships off and wakes up only after a measurement. These
are the properties that make "off" mean off and "on" mean conservative:

  * off by default — the pass returns the events untouched and asks the model nothing;
  * candidate groups are built from rare-entity overlap inside the window — two rows sharing two
    proper nouns become one candidate, two rows sharing one do not, and a topic word every row
    carries never chains them (the live-archive measurement found those chains are different events);
  * a mixed reporting+opinion group is a reaction, not a retelling, and stays put (audit 33);
  * a group folds only on a clear "same", the oldest row survives and absorbs the rest, and a
    "different" leaves every row in place.

Offline: the model is stubbed, nothing is asked of an endpoint, no file is written.

Run: python tools/check-paraphrase-fold.py
"""
import importlib.util
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:                                       # noqa: BLE001
    pass

fails = []


def ok(name, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    if not cond:
        fails.append(name)


def load():
    spec = importlib.util.spec_from_file_location("pt_engine_w7", os.path.join(ROOT, "ai-analyze-prod.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["pt_engine_w7"] = mod
    spec.loader.exec_module(mod)
    sys.path.insert(0, HERE)
    import ptconfig
    ptconfig.point_at_config(mod, quiet=True)
    return mod


def ev(text, date, type_="reporting", tier="context", src="Outlet"):
    return {"text": {"en": text}, "date": date, "type": type_, "tier": tier, "source": src,
            "snippet": "", "link": "https://example.test/x", "signal_level": "minor",
            "attestations": [], "effective_signal": 5}


def main():
    P = load()

    print("off by default: the pass is a no-op and asks the model nothing")
    P.LLM_PARAPHRASE_FOLD = 0
    def boom(*a, **k):
        raise AssertionError("the model was asked while llm_paraphrase_fold is off")
    P._llm_chat = boom
    events = [ev("Vance holds Geneva talks", "2026-12-10T09:00:00+00:00"),
              ev("Vance meets in Geneva", "2026-12-11T09:00:00+00:00")]
    before = len(events)
    out, folded = P._llm_paraphrase_pass(list(events))
    ok("off: events returned untouched, nothing folded, no model call",
       len(out) == before and folded == 0, f"{before} in, {len(out)} out, {folded} folded")

    print("\ncandidate groups: rare-entity overlap inside the window")
    P.LLM_PARAPHRASE_FOLD = 0
    # A,B share two rare proper nouns (Vance, Geneva — each in only two of these four rows).
    # C,D share one rare noun (Senate) — below min_shared, so they are not a candidate.
    four = [ev("Vance holds Geneva talks", "2026-12-10T09:00:00+00:00"),
            ev("Vance meets in Geneva", "2026-12-11T09:00:00+00:00"),
            ev("Senate votes on budget", "2026-12-10T10:00:00+00:00"),
            ev("Senate passes bill", "2026-12-11T10:00:00+00:00")]
    groups = P._paraphrase_candidate_groups(four)
    ok("two rows sharing two rare entities inside the window are one candidate group",
       len(groups) == 1 and set(groups[0]) == {0, 1}, f"groups={groups}")
    # A topic word present in every row is common, not rare, so it chains nothing on its own.
    many = [ev(f"Israel report {i} mentions the region", "2026-12-10T09:00:00+00:00") for i in range(5)]
    ok("a topic word every row carries does not chain them into one group",
       P._paraphrase_candidate_groups(many) == [], f"groups={P._paraphrase_candidate_groups(many)}")
    # Same two rare entities but ten days apart: outside the window, not a candidate.
    far = [ev("Vance holds Geneva talks", "2026-12-10T09:00:00+00:00"),
           ev("Vance meets in Geneva", "2026-12-20T09:00:00+00:00"),
           ev("unrelated row", "2026-12-10T09:00:00+00:00"),
           ev("another row", "2026-12-11T09:00:00+00:00")]
    ok("the same entities outside the window are not one candidate group",
       P._paraphrase_candidate_groups(far) == [], f"groups={P._paraphrase_candidate_groups(far)}")

    print("\nthe fold: only on a clear yes, oldest survives, reactions stay put")
    P.LLM_PARAPHRASE_FOLD = 1
    # model says yes -> the group folds, oldest row (Dec 10) survives and absorbs the rest
    P._llm_chat = lambda msgs, **k: {"same": True}
    ab = [ev("Vance holds Geneva talks", "2026-12-10T09:00:00+00:00", src="Reuters"),
          ev("Vance meets in Geneva", "2026-12-11T09:00:00+00:00", src="AP")]
    out, folded = P._llm_paraphrase_pass(list(ab))
    ok("a confirmed group folds to one row, the oldest surviving and keeping the coverage",
       len(out) == 1 and folded == 1 and out[0]["date"] == "2026-12-10T09:00:00+00:00",
       f"{len(out)} row(s), folded={folded}")
    ok("the absorbed row's outlet is kept as an attestation, not lost",
       len(out[0].get("attestations", [])) >= 1, f"attestations={out[0].get('attestations')}")
    # model says no -> every row stays
    P._llm_chat = lambda msgs, **k: {"same": False}
    out, folded = P._llm_paraphrase_pass(list(ab))
    ok("a group the model calls different events is left entirely alone",
       len(out) == 2 and folded == 0, f"{len(out)} row(s), folded={folded}")
    # a mixed reporting+opinion group is a reaction and stays put even if the model would say yes
    P._llm_chat = lambda msgs, **k: {"same": True}
    mixed = [ev("Vance holds Geneva talks", "2026-12-10T09:00:00+00:00"),
             ev("Vance meets in Geneva", "2026-12-11T09:00:00+00:00", type_="opinion")]
    out, folded = P._llm_paraphrase_pass(list(mixed))
    ok("a mixed reporting+opinion group is a reaction and stays put even on a yes",
       len(out) == 2 and folded == 0, f"{len(out)} row(s), folded={folded}")

    print(("PASS: " if not fails else "FAIL: ") + f"{len(fails)} problem(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())