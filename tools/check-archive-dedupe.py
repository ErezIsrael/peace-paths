#!/usr/bin/env python3
"""Judge any change to archive resolution — run with:
    python tools/check-archive-dedupe.py                       # the committed fixture
    python tools/check-archive-dedupe.py --threshold 0.50      # what a looser rule would do
    python tools/check-archive-dedupe.py --data app/data.json  # a real memory file

Why this exists: `_dedupe_events` decides which published rows are the same development.
A false merge silently deletes an event, and the live archive showed the cost of getting it
wrong in both directions — four copies of one Gaza cabinet decision inflating a tracker's
"developments" count, and a pair of unrelated Kazakhstan stories that must stay separate.
The threshold is therefore a measured decision, not a constant to tune casually.

Exit code is non-zero when the known-good/known-bad pairs stop behaving.
"""
import argparse, json, importlib.util, io, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
spec = importlib.util.spec_from_file_location("pipeline", os.path.join(ROOT, "ai-analyze-prod.py"))
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ptconfig  # reads the deployment's config, or the shipped examples
ptconfig.point_at_config(P, quiet=False)

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_FIXTURE = os.path.join(ROOT, "tests", "fixtures", "archive-2026-11-30.json")

# Pairs that define the rule. Text is matched as a substring of the event headline.
MUST_FOLD = [
    ("Two Italians Killed in Iranian Drone Attack on Kuwait",
     "Two Italians killed in alleged Iranian drone attack on Kuwait"),
    ("Israel approves 'pilot' deployment of Gaza stabilisation force",
     "Israel authorises pilot deployment of Gaza stabilisation force"),
    ("Doctors Without Borders condemns Israeli strike that killed 2 Gaza staffers",
     "Israeli Strike Kills 2 Workers at Gaza Clinic"),
]
MUST_NOT_FOLD = [
    # an analysis question about the same force is not the deployment decision
    ("Israel says it will accept international force in Gaza",
     "Gaza peace plan: Can international forces disarm Hamas?"),
    # different phases of the same initiative
    ("Iran says it will return to ceasefire if US does",
     "Oil Prices Ease as Mediators Propose US-Iran Ceasefire"),
]


def find(evs, needle):
    hits = [e for e in evs if needle.lower() in (P._ev_plain_text(e) or "").lower()]
    return hits[0] if hits else None


# The same rule applies to the milestone timeline, and it has its own failure modes: a
# re-proposed turning point makes one event occupy two slots of a 15-item memory, while a
# false merge deletes a turning point permanently.
MEMORY_FOLD = [
    (("2026-11-29",
      "Israel's security cabinet approved a pilot deployment of the International "
      "Stabilization Force to Gaza, marking the first concrete step toward disarmament."),
     ("2026-11-30",
      "Israel approved the initial pilot deployment of the International Stabilization "
      "Force to disarm Hamas, marking a critical step in the 20-point plan.")),
    (("2026-11-19", "Israel bombed a Hezbollah underground missile site in the Bekaa Valley."),
     ("2026-11-19", "Israel struck a Hezbollah stronghold in the Bekaa Valley.")),
]
MEMORY_STAY = [
    (("2026-11-25", "Saudi Arabia and Syria signed a defense cooperation agreement."),
     ("2026-11-26", "The Turkish Parliament approved the joint defense pact with Saudi "
                    "Arabia and Pakistan.")),
    (("2026-11-20", "Israel and Kazakhstan signed a double taxation agreement."),
     ("2026-11-21", "Saudi Arabia and Syria signed a defense cooperation agreement.")),
    (("2026-11-20", "Israel and Kazakhstan signed a double taxation agreement."),
     ("2026-11-22", "Turkey and Qatar signed a mutual defense agreement.")),
    (("2026-11-15", "Iran fired drones at a US radar in Bahrain."),
     ("2026-11-18", "Iran fired missiles at targets in Kuwait and Bahrain.")),
]


def check_memory_pairs():
    """Fold the re-proposals, keep the separate agreements. Returns the failure count."""
    print("\nmilestone memory pairs")
    fails = 0
    for a, b in MEMORY_FOLD:
        out = P._dedupe_milestones([{"date": a[0], "en": a[1]}, {"date": b[0], "en": b[1]}])
        ok = len(out) == 1
        print(f"  [{'OK  ' if ok else 'FAIL'}] must fold into one turning point: {a[1][:42]} / {b[1][:42]}")
        fails += 0 if ok else 1
    for a, b in MEMORY_STAY:
        out = P._dedupe_milestones([{"date": a[0], "en": a[1]}, {"date": b[0], "en": b[1]}])
        ok = len(out) == 2
        print(f"  [{'OK  ' if ok else 'FAIL'}] must stay two turning points: {a[1][:42]} / {b[1][:42]}")
        fails += 0 if ok else 1
    return fails


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture", default=DEFAULT_FIXTURE)
    ap.add_argument("--data", help="instead of the fixture, check a real data.json")
    ap.add_argument("--threshold", type=float, default=P.ARCHIVE_SIM_THRESHOLD)
    ap.add_argument("--list", action="store_true", help="print every folded row")
    a = ap.parse_args()

    path = a.data or a.fixture
    data = json.load(io.open(path, encoding="utf-8"))
    solutions = data.get("solutions") or []
    print(f"{os.path.basename(path)} · threshold {a.threshold} · window "
          f"{P.ARCHIVE_DEDUP_WINDOW_HOURS // 24} days · max passes {P.ARCHIVE_DEDUP_MAX_PASSES}\n")

    tot_in = tot_out = folds = 0
    att_in = att_out = 0
    input_all = []
    survivors_all = []
    for sol in solutions:
        for e in sol.get("events") or []:
            P._fix_event_snippet(e)
            P._fix_event_publishers(e)
        evs = list(sol.get("events") or [])
        input_all.extend(evs)
        if len(evs) < 2:
            tot_in += len(evs); tot_out += len(evs); survivors_all.extend(evs)
            continue
        before = sum(1 for e in evs if e.get("attestations"))
        out, merged = P._dedupe_events(evs, threshold=a.threshold)
        after = sum(1 for e in out if e.get("attestations"))
        tot_in += len(evs); tot_out += len(out); folds += merged
        att_in += before; att_out += after
        survivors_all.extend(out)
        print(f"{sol.get('id')}: {len(evs)} -> {len(out)}  (folded {merged}, "
              f"attested rows {before} -> {after})")
        if a.list and merged:
            kept_ids = {id(e) for e in out}
            for e in evs:
                if id(e) not in kept_ids:
                    print(f"    folded   [{(e.get('date') or '')[:10]}] {P._ev_plain_text(e)[:78]}")
    print(f"\ntotal: {tot_in} rows -> {tot_out} events, {folds} folded; "
          f"attested rows {att_in} -> {att_out}")

    print("\nknown pairs")
    fails = 0
    for x, y in MUST_FOLD:
        in_x, in_y = find(input_all, x), find(input_all, y)
        if not in_x or not in_y:
            print(f"  SKIP (not in this input) {x[:44]!r} / {y[:44]!r}")
            continue
        out_x, out_y = find(survivors_all, x), find(survivors_all, y)
        # folded = exactly one of the two survived (the other was absorbed into it)
        ok = (out_x is None) != (out_y is None)
        print(f"  [{'OK  ' if ok else 'FAIL'}] must fold: {x[:44]} / {y[:44]}")
        fails += 0 if ok else 1
    for x, y in MUST_NOT_FOLD:
        ex, ey = find(survivors_all, x), find(survivors_all, y)
        if not ex or not ey:
            print(f"  SKIP (not in this input) {x[:44]!r} / {y[:44]!r}")
            continue
        ok = ex is not ey
        print(f"  [{'OK  ' if ok else 'FAIL'}] must stay separate: {x[:44]} / {y[:44]}")
        fails += 0 if ok else 1
    fails += check_memory_pairs()
    print(f"\n{'all checks passed' if not fails else str(fails) + ' CHECK(S) FAILED'}"
          f"  (rule: title tokens vs title+snippet tokens, whichever matches better)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
