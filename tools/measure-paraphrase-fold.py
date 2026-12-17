#!/usr/bin/env python3
"""W7 wake-up gate: read what the LLM-confirmed paraphrase fold would do, before it is trusted.

`llm_paraphrase_fold` ships off (0). The fold deletes rows, so it wakes up only after this tool has
been run over a real set of archive events and a human has read every proposed fold and judged the
false-merge rate. The live-archive measurement (2026-12-17) is the benchmark: merging the G20 /
Bessent clusters — one development, many outlets, different wording — is right; merging a topic
group ("West Bank" split into west+bank chaining 15 unrelated rows) deletes real events.

It runs the engine's own `_paraphrase_candidate_groups` and `_llm_confirm_paraphrase`, so it measures
the code that would actually run, not a re-implementation. It asks the configured endpoint one
question per candidate group, so it needs the same .env a run uses. It changes nothing: no file is
written, no knob is set, no event is folded.

    python tools/measure-paraphrase-fold.py <events.json>

`events.json` is a list of event rows — the shape `events/<id>.json` holds (`text`, `date`, `source`,
`tier`, `type`, `snippet`). Print the archive you want to measure with `pt run --daily` against a
site, or pull `events/<id>.json` straight from KV.
"""
import importlib.util
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
except (AttributeError, ValueError):
    pass


def _load_engine():
    spec = importlib.util.spec_from_file_location("pt_engine_measure", os.path.join(ROOT, "ai-analyze-prod.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["pt_engine_measure"] = mod
    spec.loader.exec_module(mod)
    sys.path.insert(0, HERE)
    import ptconfig
    ptconfig.point_at_config(mod, quiet=True)
    return mod


def main(argv):
    if len(argv) < 2:
        print(__doc__.strip().splitlines()[0])
        print("\nusage: python tools/measure-paraphrase-fold.py <events.json>")
        return 2
    path = argv[1]
    try:
        events = json.load(io.open(path, encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"cannot read {path}: {e}")
        return 2
    if not isinstance(events, list):
        print("events.json must be a list of event rows")
        return 2

    P = _load_engine()
    groups = P._paraphrase_candidate_groups(events)
    print(f"{len(events)} event(s), {len(groups)} candidate group(s) the token rule left apart\n")

    proposed = 0
    rows_removed = 0
    reactions = 0
    for g in groups:
        gev = [events[i] for i in g]
        titles = [P._ev_plain_text(ev) for ev in gev]
        types = {ev.get("type") for ev in gev}
        if types & {"opinion", "analysis"}:
            reactions += 1
            print(f"  reaction group ({len(gev)} rows) — stays put, mixed reporting+opinion/analysis")
            continue
        same = P._llm_confirm_paraphrase(gev)
        if same:
            proposed += 1
            rows_removed += len(gev) - 1
            print(f"  FOLD  {len(gev)} rows -> 1:")
            for t in titles:
                print(f"          - {t}")
        else:
            print(f"  keep  {len(gev)} rows (model says not one event):")
            for t in titles:
                print(f"          - {t[:72]}")
        print()

    print(f"summary: {proposed} group(s) would fold, removing {rows_removed} row(s); "
          f"{reactions} reaction group(s) stay put; {len(groups) - proposed - reactions} "
          f"group(s) the model left alone")
    print("\nRead every FOLD above. Each must be one development told by several outlets. If any")
    print("merges different events, the false-merge rate is too high — leave llm_paraphrase_fold at")
    print("0. If every proposed fold is genuinely one development, set llm_paraphrase_fold: 1 in")
    print("site.json -> tuning to wake it up.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))