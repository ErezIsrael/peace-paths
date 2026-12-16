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


# The whole published memory of this deployment on 2026-12-02: 427 rows over 7 trackers, trimmed to
# the fields the resolution rule reads. Folding is a property of the whole archive, not of one
# tracker's bad day, so the measurement that sets the default has to run over all of it.
FULL_FIXTURE = os.path.join(ROOT, "tests", "fixtures", "archive-full-2026-12-02.json")

# The keyword list of the tracker the synthetic flood belongs to, used as the vocabulary that must
# not count as evidence in the lower folding tier.
EXAMPLE_TERMS = ["west", "bank", "settler", "settlers", "attack", "palestinian", "annexation",
                 "settlement"]

# One development, eleven publishers, one morning. Each headline is phrased differently, because
# that is what a news day looks like when it arrives through eleven feeds: the archive rule has to
# collapse this, and on 2026-12-01 it did not — one wave of settler arson attacks on West Bank
# churches and the reactions to it filled 42 of the 77 rows the annexation tracker published.
FLOOD_HEADLINES = [
    ("Israeli settlers set fire to two churches in the West Bank", "Example Times"),
    ("Israeli settlers set fire to two churches in the occupied West Bank", "Example Wire"),
    ("Settlers set fire to two churches in a West Bank village", "Example Broadcast"),
    ("Two churches set on fire in suspected settler attack in the West Bank", "Example Herald"),
    ("Israeli settlers torch two churches in the occupied West Bank", "Example Post"),
    ("Two churches torched in the West Bank in a suspected settler arson attack", "Example News"),
    ("Settlers torch two churches in the occupied West Bank, IDF says", "Example Daily"),
    ("Police say settlers set fire to two churches in a West Bank attack", "Example Report"),
    ("Two churches damaged in a settler arson attack in the West Bank", "Example Journal"),
    ("Settler attack: two churches set ablaze in a West Bank village", "Example Radio"),
    ("West Bank: settlers set fire to two churches overnight, police say", "Example Agency"),
]


def flood_rows():
    rows = []
    for i, (title, outlet) in enumerate(FLOOD_HEADLINES):
        rows.append({"date": f"2026-12-01T{6 + i:02d}:00:00Z", "text": {"en": title},
                     "snippet": "", "source": outlet,
                     "source_domain": outlet.lower().replace(" ", "") + ".example",
                     "tier": "context", "signal_level": "notable", "sentiment": "neutral",
                     "link": f"http://example.example/{i}", "feed": outlet})
    return rows


def check_flood():
    """The archive merge has to keep up with a news day, and say what each setting costs."""
    fails = 0

    def run(passes=None, floor=None, threshold=None, words=None):
        old = (P.ARCHIVE_DEDUP_MAX_PASSES, P.ARCHIVE_CHAIN_FLOOR, P.ARCHIVE_GATE_WORDS)
        try:
            if passes is not None:
                P.ARCHIVE_DEDUP_MAX_PASSES = passes
            if floor is not None:
                P.ARCHIVE_CHAIN_FLOOR = floor
            if words is not None:
                P.ARCHIVE_GATE_WORDS = words
            return P._dedupe_events(flood_rows(), threshold=threshold, kw_terms=EXAMPLE_TERMS)
        finally:
            P.ARCHIVE_DEDUP_MAX_PASSES, P.ARCHIVE_CHAIN_FLOOR, P.ARCHIVE_GATE_WORDS = old

    kept, merged = run()
    ok = merged >= 7
    print(f"  [{'OK  ' if ok else 'FAIL'}] eleven publishers of one development collapse to "
          f"{len(kept)} rows (folded {merged})")
    fails += 0 if ok else 1

    one_pass = run(passes=1)[0]
    ok = len(one_pass) > len(kept)
    print(f"  [{'OK  ' if ok else 'FAIL'}] one sweep leaves {len(one_pass)} rows where "
          f"{P.ARCHIVE_DEDUP_MAX_PASSES} leave {len(kept)} — the re-weighted sweep is doing work, "
          "not repeating it")
    fails += 0 if ok else 1

    strict = run(floor=1.0)[0]
    ok = len(strict) > len(kept)
    print(f"  [{'OK  ' if ok else 'FAIL'}] the chain guard changes the outcome "
          f"(floor 1.0 keeps {len(strict)} rows against {len(kept)})")
    fails += 0 if ok else 1

    attested = max(len(e.get("attestations") or []) for e in kept)
    ok = attested >= 3
    print(f"  [{'OK  ' if ok else 'FAIL'}] the surviving row carries {attested} attested publishers "
          "— folding does not throw the coverage away")
    fails += 0 if ok else 1
    return fails


def check_folding_tiers():
    """The lower folding tier, measured against a whole week of a real archive.

    Shipped off (ARCHIVE_GATE_WORDS = 0). This function exists so the decision stays checkable: a
    site that wants the trade turns the knob on and gets the rows below; a site that does not keeps
    the plain rule. What is asserted is the *measurement*, not a preference.
    """
    if not os.path.exists(FULL_FIXTURE):
        print("  SKIP  the full archive fixture is missing")
        return 0
    arch = json.load(io.open(FULL_FIXTURE, encoding="utf-8"))
    kw = categories_keywords()
    fails = 0
    # The tier is defined against each tracker's own vocabulary, which is local config. A checkout
    # with only the shipped example mocks has different trackers, so the measurement cannot be made
    # here — skipping says so instead of passing vacuously or failing a stranger's clone.
    if not os.path.exists(os.path.join(ROOT, "categories.json")):
        print("  SKIP  the folding tier is measured against this deployment's trackers and the words "
              "they track; this checkout has no categories.json, only the example mocks")
        return 0
    unknown = [sid for sid in arch if sid not in kw]
    if unknown:
        print(f"  SKIP  {len(unknown)} trackers in the archive fixture are absent from "
              f"categories.json ({', '.join(unknown[:3])}…) — nothing to measure their vocabulary against")
        return 0

    def sweep(words):
        old = P.ARCHIVE_GATE_WORDS
        P.ARCHIVE_GATE_WORDS = words
        rows = {}
        try:
            for sid, blob in arch.items():
                kept, merged = P._dedupe_events(json.loads(json.dumps(blob["events"])),
                                                kw_terms=kw.get(sid))
                rows[sid] = (len(blob["events"]), len(kept), merged)
        finally:
            P.ARCHIVE_GATE_WORDS = old
        return rows

    off = sweep(0)
    on = sweep(2)
    tot_off = sum(v[0] for v in off.values())
    kept_off = sum(v[1] for v in off.values())
    kept_on = sum(v[1] for v in on.values())
    print(f"  note  the archive as published: {tot_off} rows; the plain rule keeps {kept_off}")
    for sid in sorted(on, key=lambda k: -(off[k][0] - on[k][1])):
        a, b, _ = off[sid]
        c, _ = on[sid][0], on[sid][1]
        if a - on[sid][1]:
            print(f"        {sid:45} {a:>3} -> {on[sid][1]:>3} with the tier on")
    ok = kept_on < kept_off
    print(f"  [{'OK  ' if ok else 'FAIL'}] the tier folds what the plain rule does not "
          f"({kept_off} -> {kept_on} rows) — it is wired, and it is off by default "
          f"(ARCHIVE_GATE_WORDS = {P.ARCHIVE_GATE_WORDS})")
    fails += 0 if ok else 1

    ok = kept_off == tot_off
    print(f"  [{'OK  ' if ok else 'FAIL'}] the plain rule finds no repeat row in what is already "
          f"published ({tot_off} -> {kept_off}) — every row the tier folds is one it missed, not one "
          "it chose to keep")
    fails += 0 if ok else 1

    # The measured cost, named. These four pairs fold with the tier on and are not four phrasings
    # of one happening: three of them are a statement about an event folding into the event or into
    # another state's statement. Words cannot separate them because both rows say "churches" and
    # "attacks"; only knowing *who acted* would, and the archive stores a publisher, not a subject.
    annex = arch.get("israeli-annexation-of-the-west-bank", {}).get("events") or []
    named = [("Vatican condemns Israeli settler attacks on West Bank churches",
              "Switzerland condemns"),
             ("Israel condemns extremist settler attacks targeting churches in West Bank",
              "Israeli Extremists Attack 2 Palestinian Churches"),
             ("Israeli settlers attack Catholic churches, Orthodox monastery in West Bank",
              "Israeli settler attacks on West Bank churches spark outcry")]
    old = P.ARCHIVE_GATE_WORDS
    P.ARCHIVE_GATE_WORDS = 2
    src = json.loads(json.dumps(annex))
    kept = P._dedupe_events(src, kw_terms=kw.get("israeli-annexation-of-the-west-bank"))[0]
    P.ARCHIVE_GATE_WORDS = old
    still_rows = " || ".join((e.get("text") or {}).get("en", "") for e in kept).lower()

    def is_row(needle):
        return needle.lower() in still_rows

    merged = [(a, b) for a, b in named if not (is_row(a) and is_row(b))]
    for a, b in merged:
        print(f"        merged: «{a[:46]}» + «{b[:34]}»")

    # The guard is measured two rows at a time, because in a whole tracker a third row can swallow
    # one of a named pair and the pair test cannot see which went where. Two real fixture rows — an
    # attack and a condemnation of it — are run as a two-row archive three times, with the verdicts
    # the pipeline gives them, once with the guard on and once with it off. That isolates the rule:
    # same verdicts fold either way, and the pair the guard exists for is the only one that changes.
    def rows_of(needle):
        return next(e for e in annex if needle.lower() in ((e.get("text") or {}).get("en", "")).lower())

    ok = True
    try:
        pair = [("Vatican condemns Israeli settler attacks on West Bank churches",
                 "Israeli settlers attack Catholic churches, Orthodox monastery in West Bank")]
        a_txt, b_txt = pair[0]
        ra, rb = rows_of(a_txt), rows_of(b_txt)
        gate, words = P.ARCHIVE_GATE_SIM, P.ARCHIVE_GATE_WORDS
        P.ARCHIVE_GATE_SIM, P.ARCHIVE_GATE_WORDS = 0.40, 2
        cases = [("initiative", "initiative"), ("initiative", "context"), ("context", "context")]
        seen = {}
        for ta, tb in cases:
            for guard in (True, False):
                P.ARCHIVE_GATE_TIERS = guard
                n = len(P._dedupe_events([dict(ra, tier=ta), dict(rb, tier=tb)],
                                         kw_terms=kw.get("israeli-annexation-of-the-west-bank"))[0])
                seen[(ta, tb, guard)] = n
        P.ARCHIVE_GATE_SIM, P.ARCHIVE_GATE_WORDS = gate, words
        for ta, tb in cases:
            print(f"        {ta} + {tb}: {seen[(ta, tb, True)]} row with the guard, "
                  f"{seen[(ta, tb, False)]} without")
        ok = (seen[("initiative", "context", True)] == 2
              and seen[("initiative", "context", False)] == 1
              and seen[("initiative", "initiative", True)] == seen[("initiative", "initiative", False)] == 1
              and seen[("context", "context", True)] == 1)
        print(f"  [{'OK  ' if ok else 'FAIL'}] the lower tier refuses to fold a process step with its "
              "background, and only that: the cross-verdict pair stays two rows with the guard and "
              "becomes one without it, same-verdict pairs fold either way")
    except StopIteration:
        print("  [SKIP] the two fixture rows this guard needs are not in this fixture")
    fails += 0 if ok else 1
    print(f"  note  in the full tracker, {len(merged)} of the {len(named)} named pairs no longer both "
          "survive as rows once the tier is on. Which swallowed which is not something this test can "
          "say — a third row may absorb either half — so the claim about *what* merges is made two "
          "rows at a time, below. That is the trade the default refuses, and why the tier ships off.")
    ok = len(named) >= 3 and len(merged) >= 1
    print(f"  [{'OK  ' if ok else 'FAIL'}] the trade is pinned to named pairs in this fixture "
          f"({len(named)} pairs, {len(merged)} of them merge with the tier on)")
    fails += 0 if ok else 1
    return fails


def _pair_report(fails, name, cond, detail=""):
    print(f"  [{'OK  ' if cond else 'FAIL'}] {name}{' — ' + str(detail) if detail else ''}")
    return fails + (0 if cond else 1)


def check_daily_memory():
    """--daily must remember, not replace.

    Measured on the live deployment in the early hours of 2026-12-02: the daily published 151
    archive rows where the same site had carried 427 twelve hours earlier, because the 7-day fetch
    window was also the archive. One tracker's history went from eight days of dates to six, and
    `functions/s/<id>` — the page a crawler indexes by date — lost rows overnight. A fetch window is
    a fetch; the archive is the memory. `engine/docs/invariants.md`: `events[]` is the archive and
    the payload is a view of it.

    The clock here is the engine's clock, not a date written into the test. Pinning the fixture to
    2026-12-02 looked safe and was not: `_merge_daily_archive` compares row dates against
    `ARCHIVE_RETENTION_DAYS` measured from *now*, so a week later the fixture's "40 days ago" row was 47 days
    old and the check started failing on the calendar instead of on the behaviour. Age-dependent fixtures take
    their dates from the same clock the code reads; only fixtures that never ask "how old is this" may pin one.
    """
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    fails = 0

    def day(n, title, tier="context", snippet="", source="Example Wire"):
        return {"date": (now - timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "text": {"en": title}, "tier": tier, "source": source, "snippet": snippet,
                "source_domain": "example.test"}

    # Rows carry a snippet, because published rows do; the archive rule reads title and snippet
    # together and asking it about bare titles asks a harder question than production asks.
    ARSON = ("Settler attackers set fire to three churches in the West Bank overnight, "
             "breaking windows and burning pews")
    window_row = day(3, "Three churches set ablaze in the West Bank by settlers", snippet=ARSON)
    older = day(10, "Vatican condemns the attacks on the churches")
    much_older = day(40, "Settler violence in the West Bank rose through the autumn")
    ancient = day(80, "A ceasefire that held for a week")

    existing = {"solutions": [{"id": "annex", "events": [ancient, much_older, older, dict(window_row)],
                               "initiativeCount": 0, "contextCount": 4, "phases": [], "frame": "process"}]}
    # A daily re-fetches part of its own window: the same attack, another outlet's phrasing.
    refetch = day(3, "Settlers torch three West Bank churches overnight",
                  snippet="Settler attackers set fire to three churches in the West Bank, breaking "
                          "windows and burning pews, in the second such attack this month",
                  source="Other Wire")
    newest = day(1, "A church mural is restored in the same town", tier="initiative")
    data = {"solutions": [{"id": "annex", "events": [newest, refetch]}]}

    # Set knobs the way a site does — through the tuning block — not by poking the constant.
    # Poking it made this test's verdict depend on whether something else had already read
    # site.json in the same process: the engine applies tuning when identity is first loaded, and
    # that silently replaced the test's value. The order of checks is not a property of the engine.
    keep = P.ARCHIVE_RETENTION_DAYS
    P._apply_tuning({"tuning": {"archive_retention_days": 45}})
    try:
        out = P._merge_daily_archive(data, existing,
                                     kw_terms={"annex": ["church", "churches", "settler", "west", "bank"]})
        rows = out["solutions"][0]["events"]
        titles = [r["text"]["en"] for r in rows]
        fails = _pair_report(fails, "rows older than the fetch window survive the daily",
                             "Vatican condemns the attacks on the churches" in titles
                             and "Settler violence in the West Bank rose through the autumn" in titles,
                             f"{len(rows)} rows")
        arson = [t for t in titles if "church" in t.lower()
                 and ("ablaze" in t.lower() or "torch" in t.lower())]
        fails = _pair_report(fails, "the same development re-fetched days later, another outlet, "
                                    "is one row", len(arson) == 1, arson)
        fails = _pair_report(fails, "and the condemnation of that attack is not folded into it",
                             "Vatican condemns the attacks on the churches" in titles,
                             "a statement about an event keeps its own row at the shipped settings")
        fails = _pair_report(fails, "and the fold is reported rather than assumed",
                             P._ARCHIVE_MERGE.get("folded", 0) >= 1, P._ARCHIVE_MERGE)
        fails = _pair_report(fails, "older than ARCHIVE_RETENTION_DAYS is dropped, and the drop is counted",
                             "A ceasefire that held for a week" not in titles
                             and P._ARCHIVE_MERGE.get("expired") == 1, P._ARCHIVE_MERGE)
        fails = _pair_report(fails, "newest first",
                             [r["date"] for r in rows] == sorted([r["date"] for r in rows], reverse=True))
        sol = out["solutions"][0]
        fails = _pair_report(fails, "the published counts match the rows that survived",
                             sol["initiativeCount"] == 1 and sol["contextCount"] == len(rows) - 1,
                             f"initiative {sol['initiativeCount']}, context {sol['contextCount']}, "
                             f"rows {len(rows)}")

        # A horizon of 14 days from the pinned clock keeps the 10-day row and drops the 40-day one:
        # two rows the plain rule would happily keep, separated only by this knob. (The first attempt
        # here used 5 days, which is outside the knob's documented range of 7..365 — the engine
        # reported it and kept the default, which is the correct behaviour and the wrong test.)
        P._apply_tuning({"tuning": {"archive_retention_days": 14}})
        again = P._merge_daily_archive({"solutions": [{"id": "annex", "events": [newest]}]},
                                       {"solutions": [{"id": "annex", "events": [older, much_older]}]},
                                       kw_terms={"annex": ["church"]})
        left = [r["text"]["en"] for r in again["solutions"][0]["events"]]
        fails = _pair_report(fails, "archive_retention_days decides which rows outlive the run",
                             "Vatican condemns the attacks on the churches" in left
                             and "Settler violence in the West Bank rose through the autumn" not in left
                             and P._ARCHIVE_MERGE.get("expired") == 1,
                             f"horizon 14 days kept {left}, dropped {P._ARCHIVE_MERGE.get('expired')}")

        P._apply_tuning({"tuning": {"archive_retention_days": 300}})
        wide = P._merge_daily_archive({"solutions": [{"id": "annex", "events": [newest]}]},
                                      {"solutions": [{"id": "annex", "events": [older, much_older]}]},
                                      kw_terms={"annex": ["church"]})
        wide_left = len(wide["solutions"][0]["events"])
        fails = _pair_report(fails, "and the same two rows survive a longer horizon — the knob is the difference",
                             wide_left == 3 and P._ARCHIVE_MERGE.get("expired") == 0,
                             f"horizon 300 days keeps {wide_left} rows")
    finally:
        P._apply_tuning({"tuning": {"archive_retention_days": keep}})
    return fails


def check_publish_cap():
    """The published archive file carries a cap, and says it does."""
    fails = 0
    keep = P.ARCHIVE_PUBLISH_ROWS
    P._apply_tuning({"tuning": {"archive_publish_rows": 20}})   # the smallest legal cap
    try:
        from datetime import datetime, timedelta, timezone
        clock = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
        # One row per day, newest first, built by date arithmetic rather than a format trick — the
        # first attempt made dates that did not decrease, and the check caught the test, not the cap.
        evs = [{"date": (clock - timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "text": {"en": f"Development {n}"},
                "tier": "initiative", "source": "Example Wire"} for n in range(29, -1, -1)]
        data = {"solutions": [{"id": "cap", "name": "Cap", "events": list(evs), "phases": [],
                               "narrative": {}, "frame": "process", "direction": "stable",
                               "keyMetric": {}}]}
        _payload, archives = P._publish_view(data)
        arc = archives.get("cap") or {}
        shown = len(arc.get("events") or [])
        fails = _pair_report(fails, "the archive file holds the newest rows only", shown == 20,
                             f"{shown} of 30 published")
        fails = _pair_report(fails, "and carries the true total beside them, so the page can say so",
                             arc.get("total") == 30, f"total={arc.get('total')}")
        # The rows were handed over oldest-first on purpose: the caller's order is not a promise.
        fails = _pair_report(fails, "the newest rows are the ones kept even when the rows arrive oldest-first",
                             [e["date"] for e in (arc.get("events") or [])]
                             == sorted([e["date"] for e in (arc.get("events") or [])], reverse=True)
                             and arc["events"][0]["date"] == clock.strftime("%Y-%m-%dT%H:%M:%SZ")
                             and arc["events"][-1]["date"] == (clock - timedelta(days=19)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                             # 30 rows, cap 20: newest is the run day, oldest kept is 19 days back,
                             # and the 10 rows that fall off are the oldest ones.
                             f"oldest published row {arc['events'][-1]['date'] if arc.get('events') else '-'}")
        fails = _pair_report(fails, "the card still reports every development the tracker has",
                             (_payload.get("solutions") or [{}])[0].get("eventCount") == 30,
                             f"eventCount {(_payload.get('solutions') or [{}])[0].get('eventCount')}")
    finally:
        P._apply_tuning({"tuning": {"archive_publish_rows": keep}})
    return fails

def check_rule_pairs_only():
    """The corpus-free half: the merge semantics and the guard, exercised on invented rows."""
    fails = 0
    print("\nthe archive rule, without a corpus: merge semantics and the verdict guard")
    fails += check_daily_memory()
    fails += check_publish_cap()
    fails += check_flood()
    return fails

def categories_keywords():
    """Each tracker's own keyword list, from the config this checkout has (or the example mocks)."""
    try:
        _cat_map, _all_ids, _core, all_kws = P.load_categories()
        return all_kws or {}
    except SystemExit:
        return {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture", default=DEFAULT_FIXTURE)
    ap.add_argument("--data", help="instead of the fixture, check a real data.json")
    ap.add_argument("--threshold", type=float, default=P.ARCHIVE_SIM_THRESHOLD)
    ap.add_argument("--list", action="store_true", help="print every folded row")
    a = ap.parse_args()

    path = a.data or a.fixture
    if not os.path.exists(path):
        # A site's checkers measure a site. The fixture is that site's own published archive,
        # captured on a date, with the fold-pairs beside it — the engine ships no corpus, so in a
        # checkout without one this is a skip that names what to bring, never a crash and never a
        # pass. (A fixture named on the command line that does not exist stays an error: that is a
        # mistake, not an absence.)
        why = "the fixture named with --data/--fixture does not exist" if (a.data or a.fixture != DEFAULT_FIXTURE)               else "this checkout has no archive fixture (a site keeps its own: tests/fixtures/)"
        print(f"SKIP  no archive measured: {why}")
        print("      the rule pairs below are the engine's own logic and still run: "
              "run with --fixture <a published archive> to measure real rows")
        return check_rule_pairs_only()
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

    print("the flood case: one development, eleven publishers, one morning")
    fails += check_flood()
    print()
    print("the lower folding tier, measured over the whole published archive")
    fails += check_folding_tiers()

    print()
    print("the daily run's memory: a window is a fetch, not an archive")
    fails += check_daily_memory()
    print()
    print("the published archive file: a cap that announces itself")
    fails += check_publish_cap()
    print()
    print("the paraphrase bar (W2): clustering folds a retelling, refuses a different story")
    # Measured on the live archive 2026-12-17 (17913 within-tracker pairs): same-story
    # retellings score 0.47-0.64 on character n-gram Jaccard, different stories 0.10,
    # unrelated pairs p99=0.29. PARAPHRASE_SIM (0.45) sits in that gap. This pins the bar
    # and the helper the clustering pass uses; W2 leaves the archive path untouched, because
    # a paraphrase fold there would bypass the chain guard — a load-bearing false-merge stop.
    _retelling = P._char_ngram_jaccard(
        P._normalize_title("Vatican condemns Israeli settler attacks on West Bank churches"),
        P._normalize_title("Israeli settler attacks on West Bank churches spark outcry"))
    _different = P._char_ngram_jaccard(
        P._normalize_title("Israel and Kazakhstan signed a double taxation agreement"),
        P._normalize_title("Kazakhstan seeks higher oil output capacity ahead of 2027 OPEC+ quota"))
    _ok = _retelling >= P.PARAPHRASE_SIM > _different
    print(f"  [{'OK  ' if _ok else 'FAIL'}] a retelling scores {_retelling:.2f}, a different "
          f"story {_different:.2f}, against the bar {P.PARAPHRASE_SIM}")
    fails += 0 if _ok else 1
    print(f"\n{'all checks passed' if not fails else str(fails) + ' CHECK(S) FAILED'}"
          f"  (rule: title tokens vs title+snippet tokens, whichever matches better)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
