#!/usr/bin/env python3
"""A/B the translation ask before it changes, and keep the change honest.

    python tools/ab-translate.py [--lines 25] [--chunk 5] [--payload app/data.json]
                                 [--variants A,A2,B,C] [--out FILE]

Translation rules decide what the reader's Hebrew and Arabic look like, so a reassembly of them is
not a refactor until it is measured. The harness sends the *same* English lines through several
assemblies of the ask:

  A-production  the control: exactly what this engine sends with this site's config, obtained by
                calling the engine's own `_translation_prompt`, so the harness cannot drift from
                the shipped code
  A2-production  the control again. `temperature=0`, so this should match A; when it does not, the
                difference is the router's own non-determinism and sets the floor under every other
                difference in the table
  B-built-in    the ask with the engine's subject-neutral fallback rules instead of the site's —
                what a clone that never wrote `translation.rules` would get
  C-bans-in-terms  the fallback rules, with the site's banned-calque list and institutional names
                appended to its term lists: the same specificity, placed somewhere else

Metrics per line: parse, script-clean acceptance, banned-calque occurrences (the watchlist is read
out of the rules the site actually sends, so it empties when the site stops naming bans), and
glossary compliance. The glossary count is a **floor, not a census**: an article-suffixed form
(הפסקת האש) does not substring-match the glossary form (הפסקת אש), so a term can be counted as
missed when it was used with a prefix. That is why the outputs are written out — a translation can
pass every counter and still read badly, and reading them is part of the measurement.
"""
import argparse
import collections
import importlib.util
import io
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ENGINE = os.path.join(ROOT, "ai-analyze-prod.py")
HE = ("\u0590", "\u05ff")
AR = ("\u0600", "\u06ff")

# Lines written to tempt the loanword calques a site usually has to forbid. They are ordinary news
# sentences, not this site's subject matter, so they stay useful for any deployment.
TEMPTING = [
    "The minister said the rhetoric around the sanctions only deepens the polarization inside the "
    "coalition government.",
    "Diplomats warned that the architecture of the agreement depends on a monitoring mission that "
    "has not been funded.",
    "The opposition accused the government of a lockout of smaller parties in the committee "
    "negotiations.",
    "A senior official described the friction between the two delegations as the main obstacle to a "
    "phased withdrawal.",
    "Analysts say the stabilization force's mandate will decide whether the ceasefire holds through "
    "the winter.",
]


def load_engine():
    spec = importlib.util.spec_from_file_location("pipeline", ENGINE)
    P = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(P)
    P.PROMPTS = P.load_prompts()      # PROMPTS is loaded lazily; translation config lives there
    return P


def load_payload(src):
    """The corpus comes from a published payload or a local copy of one. A pinned file makes a later
    A/B comparable line for line, so `--payload app/data.json` is the reproducible option."""
    if src and not src.startswith("http"):
        return json.load(io.open(src, encoding="utf-8"))
    import urllib.request
    req = urllib.request.Request(src, headers={"User-Agent": "papertrail-ab-translate/1.0"})
    try:
        return json.load(urllib.request.urlopen(req, timeout=30))
    except Exception as e:
        local = os.path.join(ROOT, "app", "data.json")
        if os.path.exists(local):
            print(f"  payload fetch failed ({e}); using the local copy {local}")
            return json.load(io.open(local, encoding="utf-8"))
        raise


# ── the ask, taken from the code rather than copied ─────────────────────────

def production_shape(P):
    """(system, rules, user template) exactly as the engine assembles them today.

    The placeholders survive because the values handed in are themselves placeholders, so the result
    can be filled per chunk later.
    """
    user = P._translation_prompt("{input_json}", "{he_glossary}", "{ar_glossary}")
    return P._translation_system(), P._translation_rules(), user


def builtin_shape(P):
    """The same assembly with the site's rules and system message removed, then restored."""
    saved = P.PROMPTS.get("translation")
    stripped = dict(saved or {})
    stripped["rules"] = None
    stripped["system"] = None
    P.PROMPTS["translation"] = stripped
    out = production_shape(P)
    P.PROMPTS["translation"] = saved
    return out


def watchlist(rules_block):
    """The banned calques named in the rules being sent, as (word, regex) pairs."""
    he = re.search(r"in Hebrew \(use common words instead\): ([^.]+)\.", rules_block)
    ar = re.search(r"Banned in Arabic: ([^.]+)\.", rules_block)
    out = []
    if he:
        # the list names the preferred form in parentheses ("sanction (use sanctions)"); the
        # preferred form is not a violation
        for w in re.findall(r"[\u0590-\u05ff]+", he.group(1).split("(")[0]):
            out.append((w, re.compile(w)))
    if ar:
        for w in re.findall(r"[\u0600-\u06ff]+", ar.group(1).split("(")[0]):
            out.append((w, re.compile(w)))
    return out


def glossary_pairs(prompts):
    """`Annexation -> סיפוח (NOT אנקסיה)` lines from the site's own term lists."""
    pairs = []
    for lang in ("he_glossary", "ar_glossary"):
        for line in ((prompts.get("translation") or {}).get(lang, "") or "").split("\n"):
            m = re.match(r"\s*(.+?)\s*(?:->|\u2192)\s*([^()]+?)(?:\s*\((?:NOT|not)\s*[^)]+\))?\s*$", line)
            if m:
                src, want = m.group(1).strip(), m.group(2).strip()
                if src and want and not src.endswith(":"):
                    pairs.append((lang[:2], src, want))
    return pairs


# ── measurement ────────────────────────────────────────────────────────────

def script_ok(text, lo, hi, other_lo, other_hi):
    if not text or not any(lo <= c <= hi for c in text):
        return False
    for c in text:
        o = ord(c)
        if o in range(0x4E00, 0x9FFF) or o in range(0x0400, 0x4FF):
            return False
        if (lo == HE[0] and AR[0] <= c <= AR[1]) or (lo == AR[0] and HE[0] <= c <= HE[1]):
            return False
    return True


def fill(tpl, glossaries, chunk):
    return (tpl.replace("{input_json}", json.dumps(chunk, ensure_ascii=False))
               .replace("{he_glossary}", glossaries[0]).replace("{ar_glossary}", glossaries[1]))


def run_variant(P, name, system, tpl, chunks, glossaries):
    recs = []
    for chunk in chunks:
        result = P._llm_chat([{"role": "system", "content": system},
                              {"role": "user", "content": fill(tpl, glossaries, chunk)}],
                             max_tokens=3000, timeout=120)
        he_lines, ar_lines = [""] * len(chunk), [""] * len(chunk)
        parse = "none"
        if isinstance(result, dict):
            parse = "obj"
            if isinstance(result.get("he"), list):
                parse, he_lines = "he", [str(t) for t in result["he"][:len(chunk)]]
            if isinstance(result.get("ar"), list):
                parse = "both" if parse == "he" else "ar"
                ar_lines = [str(t) for t in result["ar"][:len(chunk)]]
        for i, orig in enumerate(chunk):
            he, ar = he_lines[i].strip(), ar_lines[i].strip()
            recs.append({"variant": name, "en": orig, "he": he, "ar": ar, "parse": parse,
                         "he_ok": script_ok(he, *HE, *AR), "ar_ok": script_ok(ar, *AR, *HE)})
    return recs


def count_bans(rec, bans):
    n = 0
    for word, rx in bans:
        field = rec["he"] if re.match(r"[\u0590-\u05ff]", word) else rec["ar"]
        n += len(rx.findall(field))
    return n


def glossary_score(rec, pairs):
    hit = need = 0
    for lang, src, want in pairs:
        if src.lower() in rec["en"].lower():
            need += 1
            if want in (rec["he"] if lang == "he" else rec["ar"]):
                hit += 1
    return hit, need


def build_corpus(payload, pairs, want_lines):
    """A composed corpus, not a taken one: some lines must trigger the site's fixed terms, or
    glossary compliance measures 0/0, and some must tempt the banned calques, or the ban question is
    never asked."""
    sources = list(payload.get("recentEvents", []))
    for sol in payload.get("solutions", []):
        sources.extend(sol.get("events", []))
    real = []
    for ev in sources:
        t = (ev.get("text") or {}).get("en") or ""
        if 40 < len(t) < 300:
            real.append(t)
    triggers = {src for _lang, src, _want in pairs}
    with_terms = [t for t in real if any(s.lower() in t.lower() for s in triggers)]
    plain = [t for t in real if t not in set(with_terms)]

    corpus, seen = [], set()

    def take(items, want):
        got = 0
        for t in items:
            if t in seen or got >= want:
                continue
            seen.add(t)
            corpus.append(t)
            got += 1

    n_tempt = min(len(TEMPTING), max(1, want_lines // 5 + 1))
    n_terms = max(1, (want_lines - n_tempt) * 2 // 5)
    take(TEMPTING, n_tempt)
    take(with_terms, n_terms)
    take(plain, want_lines - len(corpus))
    tempt_set = set(TEMPTING)
    hit_terms = sum(1 for t in corpus if t not in tempt_set
                    and any(s.lower() in t.lower() for s in triggers))
    print(f"corpus: {len(corpus)} lines — {n_tempt} built to tempt the banned calques, "
          f"{hit_terms} carrying a term the site's glossary fixes, "
          f"{len(corpus) - n_tempt - hit_terms} ordinary reporting")
    return corpus


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lines", type=int, default=25)
    ap.add_argument("--chunk", type=int, default=5)
    ap.add_argument("--payload", default=None,
                    help="a published payload; defaults to site.json's base_url + /data.json")
    ap.add_argument("--out", default=os.path.join(os.environ.get("TEMP", "/tmp"), "ab-translate.json"))
    ap.add_argument("--variants", default="A,A2,B,C",
                    help="A=production ask, A2=production again (noise floor), B=engine's built-in "
                         "rules, C=built-in rules with the site's bans in its term lists. Each costs "
                         "minutes of inference, so they can be run one at a time — the tool merges "
                         "whatever is already in --out")
    args = ap.parse_args()

    P = load_engine()
    system_prod, rules_prod, user_prod = production_shape(P)
    system_builtin, rules_builtin, user_builtin = builtin_shape(P)
    bans = watchlist(rules_prod)
    pairs = glossary_pairs(P.PROMPTS)
    tr = (P.PROMPTS.get("translation") or {})
    glossaries = (tr.get("he_glossary", ""), tr.get("ar_glossary", ""))
    print(f"the ask this site sends: {len(user_prod)} chars, rules from "
          f"{'prompts.json' if tr.get('rules') else 'the engine fallback'}, "
          f"{len(bans)} banned calques, {len(pairs)} term pairs")
    print(f"the ask without site rules: {len(user_builtin)} chars, "
          f"{len(watchlist(rules_builtin))} banned calques")
    if not bans:
        print("  ⚠ no banned-calque list in the ask being measured — the ban question cannot be "
              "asked; B and C will look identical on that metric")
    if not glossaries[0] and not glossaries[1]:
        print("  ⚠ this site supplies no term lists, so the glossary metric measures nothing")

    payload_url = args.payload or ((P.load_site().get("base_url") or "").rstrip("/") + "/data.json")
    if not payload_url.startswith("http"):
        raise SystemExit("no payload to sample: pass --payload or give site.json a base_url")
    corpus = build_corpus(load_payload(payload_url), pairs, args.lines)
    chunks = [corpus[i:i + args.chunk] for i in range(0, len(corpus), args.chunk)]

    # the ban list and the institutional names, moved into the site's own term lists
    he_bans = [w for w, _ in bans if re.match(r"[\u0590-\u05ff]", w)]
    ar_bans = [w for w, _ in bans if re.match(r"[\u0600-\u06ff]", w)]
    inst = re.search(r"e\.g\. [A-Z]+ ->[^\n]*", rules_prod)
    inst_note = ("\nInstitutional names: " + inst.group(0) + ".") if inst else ""
    glos_with_bans = (glossaries[0] + "\nNever write these calques: " + ", ".join(he_bans) + "." + inst_note,
                      glossaries[1] + "\nNever write these calques: " + ", ".join(ar_bans) + "." + inst_note)

    variants = [
        ("A-production", system_prod, user_prod, glossaries),
        ("A2-production", system_prod, user_prod, glossaries),
        ("B-built-in", system_builtin, user_builtin, glossaries),
        ("C-bans-in-terms", system_builtin, user_builtin, glos_with_bans),
    ]
    wanted = {"A": "A-production", "A2": "A2-production", "B": "B-built-in",
              "C": "C-bans-in-terms"}
    run_names = [wanted[w.strip().upper()] for w in args.variants.split(",") if w.strip() in wanted]
    unknown = [w for w in args.variants.split(",") if w.strip() and w.strip().upper() not in wanted]
    if unknown:
        print(f"  ⚠ unknown variants ignored: {unknown}")
    variants = [v for v in variants if v[0] in run_names]

    all_recs = []
    if os.path.exists(args.out):
        try:
            prev = json.load(io.open(args.out, encoding="utf-8"))
            kept = prev.get("records", []) if isinstance(prev, dict) else prev
            all_recs = [r for r in kept if r.get("variant") not in run_names]
            if all_recs:
                print("merging " + str(len(all_recs)) + " earlier records: "
                      + ", ".join(sorted({r["variant"] for r in all_recs})))
        except Exception as e:
            print(f"  ⚠ could not merge with {args.out}: {e}")

    # Guard, because this harness once quietly measured the same prompt twice: two variants that
    # send an identical ask prove nothing, and the sameness is invisible in the counters.
    filled = [(name, fill(tpl, gl, [corpus[0]])) for name, _sys, tpl, gl in variants]
    for i in range(1, len(filled)):
        if filled[i][1] == filled[0][1]:
            print(f"  ⚠ {filled[i][0]} sends the identical ask to {filled[0][0]} — the comparison "
                  "between them measures nothing")
    terms_probe = (glossaries[0] or glossaries[1])[:24]
    print("asks: " + ", ".join(f"{n}={len(f)}chars"
                               + ("+terms" if terms_probe and terms_probe in f else "")
                               for n, f in filled))

    for name, system, tpl, gl in variants:
        recs = []
        for chunk in chunks:
            t0 = time.time()
            part = run_variant(P, name, system, tpl, [chunk], gl)
            recs.extend(part)
            print(f"    {name:16s} chunk of {len(chunk)}: {time.time() - t0:5.1f}s  "
                  f"parsed {sum(1 for r in part if r['parse'] == 'both')}/{len(chunk)}")
        all_recs.extend(recs)
        hit = sum(glossary_score(r, pairs)[0] for r in recs)
        need = sum(glossary_score(r, pairs)[1] for r in recs)
        print(f"  {name:16s} {len(recs)} lines  "
              f"he {sum(r['he_ok'] for r in recs)}/{len(recs)}  "
              f"ar {sum(r['ar_ok'] for r in recs)}/{len(recs)}  "
              f"banned {sum(count_bans(r, bans) for r in recs)}  glossary {hit}/{need}")
        io.open(args.out, "w", encoding="utf-8").write(json.dumps(
            {"corpus": corpus, "banned": [w for w, _ in bans], "term_pairs": pairs,
             "asks": {n: f for n, f in filled}, "records": all_recs}, ensure_ascii=False, indent=1))

    print("\n=== summary ===")
    by = collections.defaultdict(list)
    for r in all_recs:
        by[r["variant"]].append(r)
    print(f"{'variant':18s} {'he_ok':>7s} {'ar_ok':>7s} {'bans':>5s} {'terms':>8s} {'bad':>5s}")
    per_word = collections.defaultdict(collections.Counter)
    for name, rs in by.items():
        hit = sum(glossary_score(r, pairs)[0] for r in rs)
        need = sum(glossary_score(r, pairs)[1] for r in rs)
        print(f"{name:18s} {sum(r['he_ok'] for r in rs):7d} {sum(r['ar_ok'] for r in rs):7d} "
              f"{sum(count_bans(r, bans) for r in rs):5d} {hit:3d}/{need:<4d} "
              f"{sum(1 for r in rs if not r['he_ok'] or not r['ar_ok']):5d}")
        for r in rs:
            for word, rx in bans:
                field = r["he"] if re.match(r"[\u0590-\u05ff]", word) else r["ar"]
                if rx.search(field):
                    per_word[name][word] += 1
    print("which calques came back:")
    for name in by:
        print(f"  {name:16s} " + (", ".join(f"{w} x{c}" for w, c in per_word[name].most_common())
                                  or "none"))
    print("\nthe term score under-counts: a form written with a definite article (הפסקת האש) does "
          "not match the glossary form (הפסקת אש). Read the outputs.")
    print(f"full outputs: {args.out}")


if __name__ == "__main__":
    main()
