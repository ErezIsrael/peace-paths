#!/usr/bin/env python3
"""A/B the translation prompt before the rules move from the code into prompts.json.

    python tools/ab-translate.py [--lines 15] [--out FILE]

The pipeline's translation rules (the ones that forbid loanword calques and name institutional
translations) currently live inside `_batch_translate_dual`. Moving them to config is only safe if
the reader gets the same Hebrew and Arabic, and the interesting question is not "does the same text
produce the same output" (it mostly will) but **how much of the specificity is load-bearing**. So the
harness runs the same English lines through several prompt assemblies:

  A-inline   the control: the rules exactly as the engine writes them today
  A2-inline  the control again — the noise floor of a sampled model, so a difference in one pass
             between two assemblies is not mistaken for an effect
  B-assembled identical rules, assembled from a template with placeholders (the shape the code will
             use once the rules are config), so a pure mechanism change must measure as noise
  C-generic  generic journalist rules, no banned-calque list, no institutional examples, the site's
             glossaries still supplied
  D-generic  C, plus the banned list and the institutional example appended to the site's glossary
             text (i.e. everything site-specific stays in prompts.json, nothing new needed)

Metrics per line: parse, script-clean acceptance, banned-calque occurrences (the watchlist is
extracted from the engine source, so it shrinks when the rules move), and glossary compliance
(the term pairs the site already supplies). Outputs are written out for reading, because a
translation that passes every counter can still read badly.
"""
import argparse
import ast
import collections
import difflib
import importlib.util
import io
import json
import os
import re
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ENGINE = os.path.join(ROOT, "ai-analyze-prod.py")
DATA_URL = None  # resolved from the payload the site publishes; see --payload


def load_payload(src):
    """The corpus comes from a published payload or a local copy of one. A pinned file makes a
    later A/B comparable line for line, so `--payload app/data.json` is the reproducible option."""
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


def load_engine():
    spec = importlib.util.spec_from_file_location("pipeline", ENGINE)
    P = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(P)
    P.PROMPTS = P.load_prompts()   # PROMPTS is loaded lazily; the translation config lives there
    return P


# ---------------------------------------------------------------- the rule texts, from the code

def engine_inline_prompt_shape(code):
    """Return (system, user_template, rules_block) for the prompt the engine assembles today.

    Read from the AST rather than copied, so the harness cannot drift from the shipped code and so
    the banned-word watchlist disappears by itself when the rules move into config.
    """
    tree = ast.parse(code)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "_batch_translate_dual")
    joined = next(n for n in ast.walk(fn) if isinstance(n, ast.JoinedStr))
    parts = []
    for v in joined.values:
        if isinstance(v, ast.Constant):
            parts.append(v.value)
        elif isinstance(v, ast.FormattedValue):
            name = getattr(v.value, "id", None) or getattr(getattr(v.value, "attr", None), "id", None)
            parts.append({"input_json": "{input_json}",
                              "he_glossary": "{he_glossary}",
                              "ar_glossary": "{ar_glossary}"}.get(name, ""))
    user = "".join(parts)
    systems = [val.value for n in ast.walk(fn) if isinstance(n, ast.Dict)
               for k, val in zip(n.keys, n.values)
               if isinstance(k, ast.Constant) and k.value == "content"
               and isinstance(val, ast.Constant) and isinstance(val.value, str)]
    rules = re.search(r"\nRules:\n(.*?)(?:\n\{he_glossary\}|\Z)", user, re.S)
    return systems[0], user, (rules.group(1) if rules else "")


def watchlist(rules_block):
    """Banned calques named by the current rules, as regexes."""
    he = re.search(r"in Hebrew \(use common words instead\): ([^.]+)\.", rules_block)
    ar = re.search(r"Banned in Arabic: ([^.]+)\.", rules_block)
    out = []
    if he:
        for w in re.findall(r"[\u0590-\u05ff]+", he.group(1).split("(")[0]):
            # singular forms are prefixes of the plural the site prefers: סנקציה vs סנקציות
            out.append((w, re.compile(w + r"(?!ים)" if w.endswith("\u05d9\u05d4") else w)))
    if ar:
        for w in re.findall(r"[\u0600-\u06ff]+", ar.group(1).split("(")[0]):
            out.append((w, re.compile(w)))
    return out


def glossary_pairs(prompts):
    """`Annexation -> סיפוח (NOT אנקסיה)` lines from the site's own glossaries."""
    pairs = []
    for lang in ("he_glossary", "ar_glossary"):
        for line in (prompts.get("translation", {}).get(lang, "") or "").split("\n"):
            m = re.match(r"\s*(.+?)\s*(?:->|\u2192)\s*([^()]+?)(?:\s*\((?:NOT|not)\s*([^)]+)\))?\s*$", line)
            if m and "->" not in line[:2]:
                src, want = m.group(1).strip(), m.group(2).strip()
                if src and want and not src.endswith(":"):
                    pairs.append((lang[:2], src, want))
    return pairs


# ---------------------------------------------------------------- the variants

GENERIC_RULES = """Rules:
- Output ONLY the JSON object, nothing else
- Do not translate word for word. Rewrite each line the way a native journalist writing in the
  target language would write it: natural word order, common words, short active clauses.
  Restructure the sentence as needed; only the meaning must stay exact.
- Preserve the exact meaning - never guess, never add. If the English is awkward, make the
  translation clear, not awkward.
- Use each language's usual local forms for the names of people, places and organizations. Keep
  abbreviations that are used as-is in that language.
- Inside string values, NEVER use unescaped double quotes. Use the target language's own
  punctuation. Never mix an unrelated script into the text.
- Where the term list below applies, use it exactly."""

GENERIC_SYSTEM = ("You are a professional translator from English into other languages, working on "
                  "news copy about politics and diplomacy. Output ONLY JSON objects.")

SHAPE = 'Output ONLY a JSON object with exactly two keys, each a JSON array of translations in the ' \
        'SAME order as the input:\n{"he": ["...", "..."], "ar": ["...", "..."]}'


def assemble(rules_block, glossaries):
    """The template shape the code will use once the rules are config: the wrapper written by the
    engine, the rules supplied, the term lists supplied."""
    he_g, ar_g = glossaries
    return ("Translate each English news line to BOTH Hebrew and Arabic.\n\n"
            "Input (JSON array): {input_json}\n\n" + SHAPE + "\n\nRules:\n" + rules_block +
            "\n" + he_g + "\n" + ar_g)


def generic_template():
    return ("Translate each English news line to BOTH Hebrew and Arabic.\n\n"
            "Input (JSON array): {input_json}\n\n" + SHAPE + "\n\n" + GENERIC_RULES +
            "\n{he_glossary}\n{ar_glossary}")


def fill(tpl, glossaries, chunk):
    return (tpl.replace("{input_json}", json.dumps(chunk, ensure_ascii=False))
               .replace("{he_glossary}", glossaries[0]).replace("{ar_glossary}", glossaries[1]))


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


# ---------------------------------------------------------------- measurement

HE = ("\u0590", "\u05ff")
AR = ("\u0600", "\u06ff")


def script_ok(text, lo, hi, other_lo, other_hi):
    if not text or not any(lo <= c <= hi for c in text):
        return False
    for c in text:
        o = ord(c)
        if o in range(0x4E00, 0x9FFF) or o in range(0x0400, 0x04FF):
            return False
        if (lo == HE[0] and AR[0] <= c <= AR[1]) or (lo == AR[0] and HE[0] <= c <= HE[1]):
            return False
    return True


def run_variant(P, name, system, tpl, chunks, glossaries):
    """One assembly over some chunks; returns per-line records."""
    recs = []
    for chunk in chunks:
        user = fill(tpl, glossaries, chunk)
        result = P._llm_chat([{"role": "system", "content": system},
                              {"role": "user", "content": user}],
                             max_tokens=3000, timeout=120)
        he_lines = [""] * len(chunk)
        ar_lines = [""] * len(chunk)
        parse = "none"
        if isinstance(result, dict):
            parse = "obj"
            if isinstance(result.get("he"), list):
                parse = "he"
                he_lines = [str(t) for t in result["he"][:len(chunk)]]
            if isinstance(result.get("ar"), list):
                parse = "both" if parse == "he" else "ar"
                ar_lines = [str(t) for t in result["ar"][:len(chunk)]]
        for i, orig in enumerate(chunk):
            he, ar = he_lines[i].strip(), ar_lines[i].strip()
            recs.append({"variant": name, "en": orig, "he": he, "ar": ar,
                         "parse": parse,
                         "he_ok": script_ok(he, *HE, *AR),
                         "ar_ok": script_ok(ar, *AR, *HE)})
    return recs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lines", type=int, default=15)
    ap.add_argument("--chunk", type=int, default=5)
    ap.add_argument("--payload", default="https://peace-paths.pages.dev/data.json")
    ap.add_argument("--out", default=os.path.join(os.environ.get("TEMP", "/tmp"), "ab-translate.json"))
    ap.add_argument("--variants", default="A,A2,C,D",
                    help="which assemblies to run: A=control, A2=control again, B=assembled rules "
                         "(byte-identical to A by construction, checked without the model), "
                         "C=generic rules, D=generic rules with the site's bans in its term list. "
                         "Each costs several minutes of inference, so they can be run one at a time "
                         "and the tool merges results already in --out")
    args = ap.parse_args()

    P = load_engine()
    code = io.open(ENGINE, encoding="utf-8").read()
    system_inline, user_inline, rules_inline = engine_inline_prompt_shape(code)
    bans = watchlist(rules_inline)
    pairs = glossary_pairs(P.PROMPTS)
    glossaries = (P.PROMPTS.get("translation", {}).get("he_glossary", ""),
                  P.PROMPTS.get("translation", {}).get("ar_glossary", ""))
    print(f"control rules: {len(rules_inline)} chars, {len(bans)} banned calques, "
          f"{len(pairs)} glossary pairs")

    # corpus: lines the site really translates, plus lines built to tempt the banned calques
    payload = load_payload(args.payload)
    real = []
    sources = list(payload.get("recentEvents", []))
    for sol in payload.get("solutions", []):
        sources.extend(sol.get("events", []))
    for ev in sources:
        t = (ev.get("text") or {}).get("en") or ""
        if 40 < len(t) < 300:
            real.append(t)
    tempting = [
        "The minister said the rhetoric around the sanctions only deepens the polarization inside "
        "the coalition government.",
        "Diplomats warned that the architecture of the agreement depends on a monitoring mission "
        "that has not been funded.",
        "The opposition accused the government of a lockout of smaller parties in the committee "
        "negotiations.",
        "A senior official described the friction between the two delegations as the main obstacle "
        "to a phased withdrawal.",
        "Analysts say the stabilization force's mandate will decide whether the ceasefire holds "
        "through the winter.",
    ]
    # The corpus is composed, not just taken: it must contain lines that trigger the site's fixed
    # terms (otherwise glossary compliance measures 0/0), and lines that tempt the banned calques
    # (otherwise the ban question is not asked at all).
    corpus, seen = [], set()

    def take(items, want):
        got = 0
        for t in items:
            if t in seen or got >= want:
                continue
            seen.add(t)
            corpus.append(t)
            got += 1

    triggers = {src for _lang, src, _want in pairs}
    with_terms = [t for t in real if any(s.lower() in t.lower() for s in triggers)]
    plain = [t for t in real if t not in set(with_terms)]
    n_tempt = min(len(tempting), max(1, args.lines // 5 + 1))
    n_terms = max(1, (args.lines - n_tempt) * 2 // 5)
    take(tempting, n_tempt)
    take(with_terms, n_terms)
    take(plain, args.lines - len(corpus))
    tempt_set = set(tempting)
    hit_terms = sum(1 for t in corpus if t not in tempt_set
                    and any(s.lower() in t.lower() for s in triggers))
    print(f"corpus: {len(corpus)} lines — {n_tempt} built to tempt the banned calques, "
          f"{hit_terms} carrying a term the site's glossary fixes, "
          f"{len(corpus) - n_tempt - hit_terms} ordinary reporting")
    chunks = [corpus[i:i + args.chunk] for i in range(0, len(corpus), args.chunk)]

    # the note D appends to the site's own term lists — everything site-specific stays in config
    he_bans = [w for w, _ in bans if re.match(r"[\u0590-\u05ff]", w)]
    ar_bans = [w for w, _ in bans if re.match(r"[\u0600-\u06ff]", w)]
    inst = re.search(r"e\.g\. IAEA ->[^\n]*", user_inline)
    inst_note = ("\nInstitutional names: " + inst.group(0) + ".") if inst else ""
    glos_with_bans = (glossaries[0] + "\nNever write these calques: " + ", ".join(he_bans) + "." + inst_note,
                      glossaries[1] + "\nNever write these calques: " + ", ".join(ar_bans) + "." + inst_note)

    b_tpl = assemble(rules_inline, ("{he_glossary}", "{ar_glossary}"))
    if b_tpl != user_inline:
        print("  NOTE the rebuilt template is not byte-identical to the inline one "
              "(whitespace only, still measuring the same rules)")
    variants = [
        ("A-inline", system_inline, user_inline, glossaries),
        ("A2-inline", system_inline, user_inline, glossaries),
        ("B-assembled", system_inline, b_tpl, glossaries),
        ("C-generic", GENERIC_SYSTEM, generic_template(), glossaries),
        ("D-generic+bans", GENERIC_SYSTEM, generic_template(), glos_with_bans),
    ]
    wanted = {"A": "A-inline", "A2": "A2-inline", "B": "B-assembled",
              "C": "C-generic", "D": "D-generic+bans"}
    run_names = [wanted[w.strip().upper()] for w in args.variants.split(",") if w.strip() in wanted]
    variants = [v for v in variants if v[0] in run_names]

    all_recs = []
    if os.path.exists(args.out):
        try:
            prev = json.load(io.open(args.out, encoding="utf-8"))
            kept = prev.get("records", []) if isinstance(prev, dict) else prev
            all_recs = [r for r in kept if r.get("variant") not in run_names]
            if all_recs:
                print(f"merging {len(all_recs)} earlier records: "
                      + ", ".join(sorted({r["variant"] for r in all_recs})))
        except Exception as e:
            print(f"  ⚠ could not merge with {args.out}: {e}")

    # Guard, because this harness once quietly measured the same prompt twice: two variants that
    # send an identical prompt prove nothing, and the difference is invisible in the counters.
    filled_prompts = [(name, fill(tpl, gl, [corpus[0]])) for name, _sys, tpl, gl in variants]
    for i in range(1, len(filled_prompts)):
        if filled_prompts[i][1] == filled_prompts[0][1]:
            print(f"  ⚠ {filled_prompts[i][0]} sends the identical prompt to {filled_prompts[0][0]} "
                  "— the comparison between them measures nothing")
    term_here = glossaries[0][:24]
    print("prompts: " + ", ".join(
        f"{n}={len(f)}chars{'' if term_here not in f else '+terms'}"
        for n, f in filled_prompts))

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
            {"corpus": corpus, "banned": [w for w, _ in bans],
             "glossary_pairs": pairs, "records": all_recs}, ensure_ascii=False, indent=1))

    print("\n=== summary ===")
    by = collections.defaultdict(list)
    for r in all_recs:
        by[r["variant"]].append(r)
    print(f"{'variant':18s} {'he_ok':>7s} {'ar_ok':>7s} {'bans':>5s} {'glossary':>10s} {'bad':>5s}")
    per_word = collections.defaultdict(collections.Counter)
    for name, rs in by.items():
        hit = sum(glossary_score(r, pairs)[0] for r in rs)
        need = sum(glossary_score(r, pairs)[1] for r in rs)
        print(f"{name:18s} {sum(r['he_ok'] for r in rs):7d} {sum(r['ar_ok'] for r in rs):7d} "
              f"{sum(count_bans(r, bans) for r in rs):5d} {hit:5d}/{need:<4d} "
              f"{sum(1 for r in rs if not r['he_ok'] or not r['ar_ok']):5d}")
        for r in rs:
            for word, rx in bans:
                field = r["he"] if re.match(r"[\u0590-\u05ff]", word) else r["ar"]
                if rx.search(field):
                    per_word[name][word] += 1
    print("which calques came back:")
    for name in by:
        if per_word[name]:
            print(f"  {name:16s} " + ", ".join(f"{w} x{c}" for w, c in per_word[name].most_common()))
    print(f"\nfull outputs: {args.out}")


if __name__ == "__main__":
    main()
