#!/usr/bin/env node
/* Pages Function tests — run with:  node tools/test-functions.mjs
 *
 * There is no CI here, so the checks that matter are runnable by anyone in one
 * command. These drive the real function code in functions/ against a stubbed KV
 * namespace: no network, and nothing in production is touched.
 *
 * The functions are ESM, and the repo is not a module package, so each file is
 * copied to a temp dir with an .mjs extension and imported from there.
 */
import { mkdtempSync, copyFileSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const tmp = mkdtempSync(join(tmpdir(), "pp-functions-"));

async function load(src, name) {
  const dest = join(tmp, `${name}.mjs`);
  copyFileSync(join(ROOT, src), dest);
  return (await import(pathToFileURL(dest).href)).onRequest;
}

const dataJson = await load("functions/data.json.js", "f_datajson");
const health = await load("functions/health.json.js", "f_health");
const events = await load("functions/events/[id].json.js", "f_events");
const solutionPage = await load("functions/s/[id].js", "f_solution");
const sitemap = await load("functions/sitemap.xml.js", "f_sitemap");
const feed = await load("functions/feed.xml.js", "f_feed");

const kv = (store, binding = "peace_data") => ({ env: { [binding]: { get: async (k) => store[k] ?? null } } });

// Dense payloads: padding *outside* the JSON would make "truncation" fake (the object
// would still parse and simply be followed by spaces) — the first version of this test
// did exactly that and proved nothing.
function body(n, filler = 6000, legacyDataHeader = null) {
  const each = n ? Math.floor(filler / n) : 0;
  const meta = legacyDataHeader === null ? {} : { legacyDataHeader };
  return JSON.stringify({
    lastUpdated: "2026-11-29T10:00:00+00:00",
    ...(Object.keys(meta).length ? { meta } : {}),
    solutions: Array.from({ length: n }, (_, i) => ({ id: `s${i}`, events: [], blob: "x".repeat(each) })),
  });
}
const emptySolutions = JSON.stringify({
  lastUpdated: "2026-11-29T10:00:00+00:00", solutions: [], blob: "y".repeat(2000),
});

const cases = [
  ["healthy payload",       { "data.json": body(7), "data.json.prev": body(6) },                     200, "kv",       null],
  ["primary truncated",     { "data.json": body(7).slice(0, 5000), "data.json.prev": body(6) },       200, "snapshot", "110"],
  ["primary missing",       { "data.json.prev": body(6) },                                            200, "snapshot", "110"],
  ["primary not JSON",      { "data.json": "x".repeat(2000), "data.json.prev": body(6) },             200, "snapshot", "110"],
  ["primary no solutions",  { "data.json": emptySolutions, "data.json.prev": body(6) },               200, "snapshot", "110"],
  ["primary too short",     { "data.json": "{}", "data.json.prev": body(6) },                         200, "snapshot", "110"],
  ["nothing in KV",         {},                                                                        503, "none",     null],
  ["both broken",           { "data.json": emptySolutions, "data.json.prev": "garbage".repeat(400) }, 503, "none",     null],
  // Documented limitation, asserted so it stays honest: corruption that leaves a valid
  // head AND a valid tail passes the cheap shape checks and is served as-is. Catching it
  // means parsing ~120 KB per request; the pipeline writes the payload in a single put,
  // so the realistic failure is truncation, which the case above covers.
  ["corrupt middle (pass-through)",
                            { "data.json": body(7).slice(0, 3000) + "@@@" + body(7).slice(3003),
                              "data.json.prev": body(6) },                                            200, "kv",       null],
];

let fails = 0;
const check = (name, ok, detail) => {
  if (!ok) fails++;
  console.log(`  [${ok ? "OK  " : "FAIL"}] ${name.padEnd(28)} ${detail}`);
};

for (const [name, store, wantStatus, wantSource, wantWarning] of cases) {
  const res = await dataJson(kv(store));
  const src = res.headers.get("X-Papertrail-Data");
  const srcOld = res.headers.get("X-Peace-Paths-Data");
  const warn = res.headers.get("Warning");
  // These payloads carry no `meta.legacyDataHeader`, because they stand for a publish made by an engine
  // that had no such switch. Those keep being answered under both names: Functions deploy ahead of the
  // next pipeline publish, and a payload that never chose must not lose the header an old frontend reads.
  // Where both names are present they must agree — a pair that drifts is worse than either alone.
  const both = srcOld !== null;
  const ok = res.status === wantStatus && src === wantSource && (!both || srcOld === wantSource) &&
             (wantWarning ? (warn || "").startsWith(wantWarning) : warn === null);
  check(name, ok, `status=${res.status} source=${src} legacy=${both ? srcOld : "off"} ` +
                  `warning=${warn ? "yes" : "no"} cache=${res.headers.get("Cache-Control")}`);
}

// The switch itself: the payload decides which names one answer is published under.
{
  const off = await dataJson(kv({ "data.json": body(7, 6000, false) }));
  check("payload says legacy_data_header false",
        off.status === 200 && off.headers.get("X-Papertrail-Data") === "kv"
        && off.headers.get("X-Peace-Paths-Data") === null,
        `new=${off.headers.get("X-Papertrail-Data")} old=${off.headers.get("X-Peace-Paths-Data")}`);

  const on = await dataJson(kv({ "data.json": body(7, 6000, true) }));
  check("payload says legacy_data_header true",
        on.status === 200 && on.headers.get("X-Papertrail-Data") === "kv"
        && on.headers.get("X-Peace-Paths-Data") === "kv",
        `new=${on.headers.get("X-Papertrail-Data")} old=${on.headers.get("X-Peace-Paths-Data")}`);

  // The choice travels with whatever is actually served, not with whatever is in the primary key.
  const rescued = await dataJson(kv({
    "data.json": body(7, 6000, true).slice(0, 5000), "data.json.prev": body(6, 6000, false),
  }));
  check("a snapshot answer carries the snapshot's own choice",
        rescued.status === 200 && rescued.headers.get("X-Papertrail-Data") === "snapshot"
        && rescued.headers.get("X-Peace-Paths-Data") === null,
        `new=${rescued.headers.get("X-Papertrail-Data")} old=${rescued.headers.get("X-Peace-Paths-Data")} ` +
        `warning=${rescued.headers.get("Warning") ? "yes" : "no"}`);

  // And with no payload there is no choice to read: a failure is answered under both names, so a monitor
  // watching the old one sees the outage instead of a differently-shaped deployment.
  const dead = await dataJson(kv({}));
  check("nothing published at all answers under both names",
        dead.status === 503 && dead.headers.get("X-Papertrail-Data") === "none"
        && dead.headers.get("X-Peace-Paths-Data") === "none",
        `status=${dead.status}`);

  // The frontend reads the declared name and falls back to the old one, so the two sides of the rename
  // never have to move in the same second.
  const appSrc = readFileSync(join(ROOT, "app/app.js"), "utf8");
  const readsBoth = /headers\.get\(['"]X-Papertrail-Data['"]\)\s*\|\|\s*\w+\.headers\.get\(['"]X-Peace-Paths-Data['"]\)/.test(appSrc);
  check("the frontend prefers the declared name and keeps the old name as a fallback",
        readsBoth && (appSrc.match(/servedFromHeader\(/g) || []).length >= 3,
        readsBoth ? "one helper reads both names, declared first, and both fetch sites call it"
                  : "the frontend still reads one name only");
}

// health.json: a missing report is a 404, never a synthetic "all is well" — the
// frontend treats "no evidence" as unknown, not as good news.
{
  const missing = await health(kv({}));
  const present = await health(kv({ "health.json": JSON.stringify({ generatedAt: "x", staleAfterHours: 26 }) }));
  check("health.json endpoint", missing.status === 404 && present.status === 200 &&
        (present.headers.get("Content-Type") || "").includes("application/json"),
        `missing=${missing.status} present=${present.status}`);
}

// events/<id>.json: id validation must not regress — an unchecked id turns the route
// into a KV key prober.
{
  const traversal = await events({ params: { id: "../data" }, ...kv({}) });
  const wildcard = await events({ params: { id: "*" }, ...kv({}) });
  const valid = await events({ params: { id: "iran-us-peace-process" },
                               ...kv({ "events/iran-us-peace-process.json": '{"events":[]}' }) });
  check("events id guard", traversal.status === 400 && wildcard.status === 400 && valid.status === 200,
        `traversal=${traversal.status} wildcard=${wildcard.status} valid=${valid.status}`);
}

// ── /s/<id>: one tracker's history as a page ─────────────────────────────
// The route is new, so everything a reader or a crawler depends on is asserted here:
// status codes, the head tags a link preview reads, the CSP a Function response does not
// inherit from _headers, escaping, language variants, and the wording source.
{
  const translations = JSON.parse(readFileSync(join(ROOT, "app", "translations.json"), "utf8"));
  const notFoundHtml = "<!doctype html><html lang=\"he\"><head><title>404</title>" +
    "<meta name=\"robots\" content=\"noindex\"></head><body>404</body></html>";
  const pageCtx = (id, query, store, origin = "https://trail.example") => ({
    params: { id },
    request: new Request(`${origin}/s/${id}${query || ""}`),
    env: {
      peace_data: { get: async (k) => store[k] ?? null },
      ASSETS: {
        fetch: async (req) => {
          const path = new URL(req.url).pathname;
          if (path === "/404.html") return new Response(notFoundHtml, { status: 200 });
          if (path === "/translations.json") return new Response(JSON.stringify(translations), { status: 200 });
          return new Response("nope", { status: 404 });
        },
      },
    },
  });

  // The identity block the pipeline writes into every payload from site.json. Every expectation
  // below reads its brand and address out of this object, so a renderer that went back to a
  // hard-coded string cannot pass by agreeing with the string it happened to be written with.
  const META = {
    slug: "peace",
    name: { en: "Peace Paths", he: "\u05e0\u05ea\u05d9\u05d1\u05d9 \u05d4\u05e9\u05dc\u05d5\u05dd",
            ar: "\u0645\u0633\u0627\u0631\u0627\u062a \u0627\u0644\u0633\u0644\u0627\u0645" },
    tagline: { en: "Where the peace efforts are headed",
               he: "\u05dc\u05d0\u05df \u05de\u05db\u05d5\u05d5\u05e0\u05d5\u05ea \u05de\u05d0\u05de\u05e6\u05d9 \u05d4\u05e9\u05dc\u05d5\u05dd" },
    baseUrl: "https://trail.example",
    languages: ["he", "en", "ar"],
    defaultLanguage: "he",
  };
  const sol = {
    id: "geneva-initiative",
    name: { en: "Two-State Solution", he: "פתרון שתי מדינות", ar: "حل الدولتين" },
    icon: "🕊", direction: "advancing", phases: ["Emerged", "Revival"], phaseIndex: 1,
    initiativeCount: 2, contextCount: 1, eventCount: 3,
    sourceMix: { publishers: 4, reported: 3, attested: 1, topShare: 0.33, top: [{ name: "Haaretz", n: 1 }], leans: [{ lean: "neutral", n: 2 }] },
    narrative: { weeklyHighlight: { en: "A recognition wave stalled", he: "גל ההכרות נעצר", ar: "موجة الاعتراف تعثرت" } },
    events: [{ text: { en: "Summit communiqué published" }, date: "2026-11-25T09:00:00+00:00",
               source: "Reuters", link: "https://example.test/a", tier: "initiative",
               signal_level: "major", type: "reporting", attestations: [{ source: "AP" }] }],
  };
  const payload = JSON.stringify({
    meta: META,
    lastUpdated: "2026-11-30T05:00:00+00:00",
    solutions: [sol, { id: "abraham-accords", name: { en: "Abraham Accords" }, events: [] }],
  });
  const archive = JSON.stringify({
    solutionId: "geneva-initiative", total: 3,
    events: [
      { text: { en: "Summit communiqué published", he: "פורסם מסמך הפסגה", ar: "نشر بيان القمة" },
        date: "2026-11-25T09:00:00+00:00", source: "Reuters", link: "https://example.test/a",
        tier: "initiative", signal_level: "major", type: "reporting", attestations: [{ source: "AP" }] },
      { text: { en: "<script>alert(1)</script> dangerous title", he: "<script>alert(1)</script> כותרת" },
        date: "2026-11-24T09:00:00+00:00", source: "Blog", tier: "context", signal_level: "minor", type: "opinion" },
    ],
    milestones: [{ date: "2026-11-25", en: "Four states recognised the PLO in one week", he: "ארבע מדינות הכירו באש" },
                 { date: "2026-11-19", en: "A turning point recorded only in English" },
                 { date: "2026-11-25", en: "A second turning point on the same day" }],
    weeklyHistory: [{ week: "2026-11-23", en: "Recognition wave stalled", he: "גל ההכרות נעצר" }],
  });
  const store = { "data.json": payload, "events/geneva-initiative.json": archive };

  const good = await solutionPage(pageCtx("geneva-initiative", "", store));
  const html = await good.text();
  check("/s/<id> renders", good.status === 200 &&
        (good.headers.get("Content-Type") || "").startsWith("text/html") &&
        html.includes('<html lang="he" dir="rtl">') &&
        html.includes(`<title>${sol.name.he} — ${META.name.he}</title>`) &&
        html.includes(`<a href="/">🕊 ${META.name.he}</a>`),
        `status=${good.status} title=${/\<title>([^<]*)/.exec(html)?.[1]?.slice(0, 40)}`);
  check("/s/<id> head tags", html.includes('property="og:title"') && html.includes('name="twitter:card"') &&
        html.includes('rel="canonical" href="https://trail.example/s/geneva-initiative"') &&
        html.includes('hreflang="ar"') && html.includes('hreflang="x-default"') &&
        html.includes('"@type":"BreadcrumbList"') && html.includes('"@type":"ItemList"'),
        `og/twitter/canonical/hreflang/json-ld all present`);
  check("/s/<id> CSP set (functions do not inherit _headers)",
        (good.headers.get("Content-Security-Policy") || "").includes("default-src 'self'"),
        good.headers.get("Content-Security-Policy")?.slice(0, 40) || "MISSING");
  // The structured data promises anchors; the document has to contain them, or a search
  // result that deep-links a turning point lands at the top of an unrelated page.
  const fragments = [...html.matchAll(/"url":"https:\/\/trail\.example\/s\/[^"\\]+#([^"\\]+)/g)].map((m) => m[1]);
  const ids = [...html.matchAll(/ id="([^"]+)"/g)].map((m) => m[1]);
  check("/s/<id> JSON-LD anchors exist in the document",
        fragments.length > 0 && fragments.every((f) => ids.includes(f)),
        `${fragments.length} promised anchors, present: ${fragments.filter((f) => ids.includes(f)).length}`);
  check("/s/<id> element ids are unique even when two turning points share a date",
        ids.length === new Set(ids).size, `${ids.length} ids, ${new Set(ids).size} distinct`);
  check("/s/<id> structured data uses absolute urls",
        html.includes('"item":"https://trail.example/s/geneva-initiative"') &&
        html.includes('"url":"https://trail.example/s/geneva-initiative#'),
        "schema.org item/url must not be root-relative");
  // The page renders in one language, with a fall-back to English for text the pipeline
  // never managed to translate — both are asserted, because a reader on a Hebrew page
  // should still see every turning point, just in the language that exists.
  check("/s/<id> shows the archive, not just the inline two",
        html.includes("ארבע מדינות הכירו באש") && html.includes("גל ההכרות נעצר") &&
        html.includes("פורסם מסמך הפסגה") && html.includes("A turning point recorded only in English"),
        `hebrew milestone + weekly review + events, untranslated milestone falls back to en`);
  check("/s/<id> levels and tiers are labelled", html.includes("lc-sig-major") && html.includes("lc-tier-chip"),
        `major chip + context chip`);
  check("/s/<id> escapes untrusted text",
        !html.includes("<script>alert(1)") && html.includes("&lt;script&gt;alert(1)&lt;/script&gt;"),
        "a headline containing a script tag cannot execute");

  // W5 filter: ?tier= narrows the rows; the count the heading states stays the tracker's total
  // (peace-paths rule: a filter that hides rows never hides the count); a stray value is the
  // unfiltered view, not an error. The archive fixture has one initiative and one context row.
  const countRows = (h) => (h.match(/class="lc-event-item"/g) || []).length;
  const headingCount = (h) => {
    const m = /lc-page-heading[^>]*>[\s\S]*?<bdi>\((\d+)\)<\/bdi>/.exec(h);
    return m ? Number(m[1]) : -1;
  };
  // Render in English so the row texts are the predictable English ones. The archive's Hebrew
  // page would show the translated titles, and the assertion would then be testing translation
  // rather than filtering. ?lang=en&tier=... is exactly what the filter links produce.
  const renderTier = async (tier) => {
    const q = tier ? `?lang=en&tier=${tier}` : "?lang=en";
    return (await solutionPage(pageCtx("geneva-initiative", q, store))).text();
  };
  const noTierHtml = await renderTier("");
  const ctxHtml = await renderTier("context");
  const initHtml = await renderTier("initiative");
  const strayRes = await solutionPage(pageCtx("geneva-initiative", "?lang=en&tier=bogus", store));
  const strayHtml = await strayRes.text();
  check("W5 filter: ?tier= shows only that tier's rows, and hides the other tier's entirely",
        countRows(noTierHtml) === 2 && countRows(ctxHtml) === 1 && countRows(initHtml) === 1 &&
        ctxHtml.includes("dangerous title") && !ctxHtml.includes("Summit communiqué") &&
        initHtml.includes("Summit communiqué") && !initHtml.includes("dangerous title"),
        `no-tier=${countRows(noTierHtml)} context=${countRows(ctxHtml)} initiative=${countRows(initHtml)}`);
  check("W5 filter: the count the heading states is the tracker's total, never the filtered count",
        headingCount(noTierHtml) === 2 && headingCount(ctxHtml) === 2 && headingCount(initHtml) === 2,
        `headings state ${headingCount(noTierHtml)}/${headingCount(ctxHtml)}/${headingCount(initHtml)}`);
  check("W5 filter: a stray ?tier= is the unfiltered view, not an error",
        strayRes.status === 200 && countRows(strayHtml) === 2,
        `status=${strayRes.status} rows=${countRows(strayHtml)}`);

  // A week can be all context and one day can be nearly the whole archive. Both facts are the
  // pipeline's to state, and the page states them: an empty initiative count becomes a sentence
  // rather than "0 of 9", and a crowded day gets a header instead of nine dates in a row.
  const crowdEvents = Array.from({ length: 9 }, (_, i) => ({
    text: { en: `Settlers attack in village ${i + 1}`, he: `התקפת מתנחלים ביישוב ${i + 1}` },
    date: `2026-12-01T${String(6 + i).padStart(2, "0")}:00:00+00:00`,
    source: `Paper ${i + 1}`, link: `https://example.test/c${i}`, tier: "context",
    signal_level: "notable", type: "reporting",
  }));
  const crowdSol = {
    id: "west-bank-annexation", name: { en: "Annexation", he: "סיפוח" }, icon: "🏗",
    initiativeCount: 0, contextCount: 9, eventCount: 9, events: crowdEvents.slice(0, 2),
  };
  const crowdPayload = JSON.stringify({ meta: META, lastUpdated: "2026-12-01T18:00:00+00:00",
                                        solutions: [crowdSol] });
  const crowdArchive = JSON.stringify({ solutionId: "west-bank-annexation", total: 9,
                                        events: crowdEvents, milestones: [], weeklyHistory: [] });
  const crowdStore = { "data.json": crowdPayload,
                       "events/west-bank-annexation.json": crowdArchive };
  const crowd = await solutionPage(pageCtx("west-bank-annexation", "", crowdStore));
  const crowdHtml = await crowd.text();
  check("/s/<id> says out loud when the week held no step in the initiative",
        crowd.status === 200 && crowdHtml.includes("lc-archive-nosteps") &&
        crowdHtml.includes("אף אחד מן הדיווחים כאן אינו צעד ביוזמה עצמה") &&
        !crowdHtml.includes("התפתעויות הנוגעות ליוזמה עצמה מסומנות"),
        "the \"0 initiative · 9 context\" line is replaced by one sentence");
  check("/s/<id> marks a day that carries most of the archive",
        crowdHtml.includes("lc-archive-day") && /<bdi>9<\/bdi>/.test(crowdHtml),
        "one header counting nine reports on one date");

  // The report list is the pipeline's window, the milestones are deeper, and the weekly review is
  // deeper still. "(3 developments)" alone reads as the subject's whole life, so the heading on the
  // report list says how far it reaches.
  check("/s/<id> states how far the report list reaches",
        html.includes("lc-archive-span") && html.includes("הדיווחים כאן מכסים את") &&
        html.includes("24 בנובמבר 2026") && html.includes("25 בנובמבר 2026"),
        "the heading carries the span of the two dates in the archive");
  const oneDay = /lc-archive-span/.test(crowdHtml);
  check("and does not claim a span when every report is one day",
        !oneDay, "nine reports on one date → no span line");

  const ar = await solutionPage(pageCtx("geneva-initiative", "?lang=ar", store));
  const arHtml = await ar.text();
  check("/s/<id>?lang=ar", ar.status === 200 && arHtml.includes('<html lang="ar" dir="rtl">') &&
        arHtml.includes("الخط الزمني") && arHtml.includes("حل الدولتين"),
        `arabic page: ${/\<title>([^<]*)/.exec(arHtml)?.[1]?.slice(0, 30)}`);
  const en = await solutionPage(pageCtx("geneva-initiative", "?lang=en", store));
  check("/s/<id>?lang=en is ltr", (await en.text()).includes('<html lang="en" dir="ltr">'), "dir=ltr");
  const bogus = await solutionPage(pageCtx("geneva-initiative", "?lang=de", store));
  check("unknown lang falls back to the site default", (await bogus.text()).includes('<html lang="he"'), "he");

  {
    // M0 0-5. A facet is a slice of the subject with no stages: the page must not be handed a rung
    // to display, and a development that another facet also reads is named once, with a link, rather
    // than appearing as if it happened twice.
    const facet = {
      id: "rules-policy",
      name: { en: "Rules & policy", he: "מדיניות ורגולציה", ar: "السياسات والتنظيم" },
      icon: "🧩", direction: "stable", frame: "facet", phases: [], phaseIndex: null,
      initiativeCount: 1, contextCount: 0, eventCount: 1,
      sharedWith: [{ id: "geneva-initiative", count: 2 }, { id: "ghost", count: 1 }],
      events: [{ text: { en: "Parliament passed a trade law", he: "הפרלמנט העביר חוק סחר",
                         ar: "البرلمان أقر قانون تجارة" },
                 date: "2026-11-26T09:00:00+00:00", source: "Reuters", tier: "initiative",
                 signal_level: "notable", type: "reporting",
                 also_in: ["geneva-initiative", "ghost"] }],
    };
    const withFacet = JSON.stringify({ ...JSON.parse(payload), solutions: [sol, facet] });
    const fstore = { ...store, "data.json": withFacet };
    const fRes = await solutionPage(pageCtx("rules-policy", "", fstore));
    const fHtml = await fRes.text();
    check("a facet page renders", fRes.status === 200 && fHtml.includes("מדיניות ורגולציה"),
          `status=${fRes.status}`);
    check("a facet is given no stage to display", !fHtml.includes('<span class="lc-layer-title">'),
          "no rung label in the header");
    check("the staged tracker is still shown its stage", html.includes('<span class="lc-layer-title">'),
          "the staged fixture keeps its rung");
    check("a development read through another facet is named in the reader's language",
          fHtml.includes('class="lc-also"') && fHtml.includes("פתרון שתי מדינות"),
          "the chip names the other tracker");
    check("the shared-with list heads a link to the other tracker and counts the rows",
          fHtml.includes("התפתעויות משותפות עם") && fHtml.includes('href="/s/geneva-initiative"')
          && /פתרון שתי מדינות<\/a> <bdi>2<\/bdi>/.test(fHtml),
          "heading + link + count");
    const chips = (fHtml.match(/class="lc-also"/g) || []).length;
    check("an also_in id with no tracker behind it renders nothing",
          chips === 1 && !fHtml.includes("ghost"), `${chips} chip(s) for two ids, one of them unknown`);
    const arFacet = await solutionPage(pageCtx("rules-policy", "?lang=ar", fstore));
    const arFacetHtml = await arFacet.text();
    check("the facet page in Arabic names the other tracker in Arabic too",
          arFacetHtml.includes("حل الدولتين") && arFacetHtml.includes("تطورات مشتركة مع"),
          "shared naming follows the page's language");
  }

  const unknown = await solutionPage(pageCtx("not-a-tracker", "", store));
  const unknownBody = await unknown.text();
  check("/s/<unknown id> is a real 404", unknown.status === 404 && unknownBody.includes("noindex"),
        `status=${unknown.status} body=site 404 page`);
  const traversal = await solutionPage(pageCtx("../data", "", store));
  check("/s/<bad id> never reaches KV", traversal.status === 404, `status=${traversal.status}`);
  const noData = await solutionPage(pageCtx("geneva-initiative", "", {}));
  check("/s/<id> with nothing published is 503", noData.status === 503 &&
        noData.headers.get("X-Papertrail-Data") === "none" &&
        noData.headers.get("X-Peace-Paths-Data") === "none", `status=${noData.status}`);
  const noArchive = await solutionPage(pageCtx("abraham-accords", "", store));
  check("/s/<id> survives a missing archive", noArchive.status === 200 &&
        (await noArchive.text()).includes("Abraham Accords"), "renders from inline events");


  // ── the identity, address and language set come from the payload, not from the renderer ──
  {
    // A site answers on more than one address. Every absolute URL in the document must be the one
    // the payload declares: a renderer that copies the request host publishes a canonical URL that
    // tells crawlers to index a domain the site may not own.
    const store2 = { ...store, "data.json": JSON.stringify({ ...JSON.parse(payload),
      meta: { ...META, baseUrl: "https://mirror.example" } }) };
    const res = await solutionPage(pageCtx("geneva-initiative", "", store2));
    const html = await res.text();
    const staleHost = /https:\/\/trail\.example/.test(html);
    check("a payload naming another address wins over the request host",
          res.status === 200 && !staleHost &&
          html.includes('<link rel="canonical" href="https://mirror.example/s/geneva-initiative">') &&
          html.includes('href="https://mirror.example/s/geneva-initiative?lang=en"') &&
          html.includes('"url":"https://mirror.example/s/geneva-initiative#'),
          `the fixture host leaked into a page that declares another address: ${staleHost}`);
  }

  {
    // A site publishing two languages must not advertise a third: hreflang to a language the
    // payload cannot serve sends a reader to a page that quietly changes language.
    const two = JSON.stringify({ ...JSON.parse(payload),
      meta: { ...META, languages: ["he", "en"], defaultLanguage: "he" } });
    const store3 = { "data.json": two };
    const page = await solutionPage(pageCtx("geneva-initiative", "", store3));
    const html = await page.text();
    check("hreflang and the switcher list only the languages meta declares",
          html.includes('hreflang="en"') && !html.includes('hreflang="ar"') &&
          !html.includes('href="?lang=ar"'),
          `hreflang: ${(html.match(/hreflang="([a-z]{2})"/g) || []).join(" ")}`);
    const asked = await solutionPage(pageCtx("geneva-initiative", "?lang=ar", store3));
    const askedHtml = await asked.text();
    check("?lang= a site does not publish is answered in the site's own default",
          askedHtml.includes(`<html lang="${META.defaultLanguage}"`),
          `lang=${(askedHtml.match(/<html lang="([a-z]{2})"/) || [])[1]}`);
    check("the tagline a reader sees under the logo is meta's, in the page's language",
          html.includes(`>${META.tagline.he}:`),
          (html.match(/class="tagline">([^<]*)</) || [])[1]);
  }

  {
    // No meta at all: a payload written before identity existed. The page still renders, in one
    // language it can be sure of, pointing at the address it was actually served from.
    // No meta at all: a payload written before identity existed. The page still renders, in one
    // language it can be sure of, pointing at the address it was actually served from, and it calls
    // itself by the word the site's own UI strings use for its title.
    const store4 = { ...store, "data.json": JSON.stringify({ lastUpdated: "2026-11-30T05:00:00+00:00",
                                                             solutions: [sol] }) };
    const res = await solutionPage(pageCtx("geneva-initiative", "", store4));
    const html = await res.text();
    check("a payload with no meta renders, in English, at its own address",
          res.status === 200 && html.includes('<html lang="en"') &&
          html.includes('<link rel="canonical" href="https://trail.example/s/geneva-initiative">') &&
          !html.includes('hreflang="he"') && !html.includes('hreflang="ar"') &&
          html.includes('hreflang="en"'),
          `status=${res.status} lang=${(html.match(/<html lang="([a-z]{2})"/) || [])[1]}`);
    check("with no meta the page calls itself by the site's own UI word, not by an invented one",
          html.includes(`<title>${sol.name.en} \u2014 ${translations["en"].siteTitle}</title>`),
          (html.match(/<title>([^<]*)<\/title>/) || [])[1]);
  }

  {
    // A deployment whose KV binding is named differently (the engine template calls it site_data)
    // must either work or say what is missing.
    const renamed = await solutionPage({
      params: { id: "geneva-initiative" },
      request: new Request("https://trail.example/s/geneva-initiative"),
      env: { site_data: { get: async (k) => (k === "data.json" ? payload : null) },
             ASSETS: pageCtx("geneva-initiative").env.ASSETS },
    });
    const unbound = await solutionPage({
      params: { id: "geneva-initiative" },
      request: new Request("https://trail.example/s/geneva-initiative"),
      env: { ASSETS: pageCtx("geneva-initiative").env.ASSETS },
    });
    check("the KV binding name belongs to the deployment, not to the Function",
          renamed.status === 200 && unbound.status === 503,
          `site_data=${renamed.status} no-binding=${unbound.status}`);
  }
  // ── /sitemap.xml ────────────────────────────────────────────────────────
  const smCtx = (store, url = "https://trail.example/sitemap.xml") => ({
    request: new Request(url),
    env: { peace_data: { get: async (k) => store[k] ?? null } },
  });
  const sm = await sitemap(smCtx(store));
  const xml = await sm.text();
  const urls = (xml.match(/<loc>/g) || []).length;
  check("sitemap lists every published page, once per language the site publishes",
        sm.status === 200 && urls === 1 + 2 * META.languages.length,
        `${urls} urls (home + 2 solutions x ${META.languages.length} languages)`);
  check("sitemap urls sit on the address meta declares, and only the default language is bare",
        (xml.match(/<loc>https:\/\/trail\.example/g) || []).length === urls &&
        xml.includes("<loc>https://trail.example/</loc>") &&
        xml.includes(`<loc>${META.baseUrl}/s/geneva-initiative?lang=en</loc>`) &&
        !xml.includes(`?lang=${META.defaultLanguage}<`),
        `${urls} locs, default=${META.defaultLanguage}`);
  {
    // The page and the sitemap parse meta separately. Two functions that disagree tell a crawler to
    // index a URL that does not answer, so the agreement is asserted rather than assumed.
    const mirrored = JSON.stringify({ ...JSON.parse(payload), solutions: [{ id: "s1" }],
      meta: { ...META, baseUrl: "https://mirror.example" } });
    const pageRes = await solutionPage(pageCtx("s1", "", { ...store, "data.json": mirrored },
      "https://mirror.example"));
    const canonical = (((await pageRes.text()).match(/<link rel="canonical" href="([^"]+)"/)) || [])[1] || "";
    const xmlRes = await sitemap(smCtx({ "data.json": mirrored }, "https://mirror.example/sitemap.xml"));
    const mirrorXml = await xmlRes.text();
    check("the page and the sitemap agree on where the site lives",
          canonical.startsWith("https://mirror.example/s/s1") &&
          mirrorXml.includes("<loc>https://mirror.example/</loc>") &&
          !mirrorXml.includes("trail.example"),
          `canonical=${canonical}`);
  }
  {
    // No meta: the sitemap uses the address it was served from and lists only the one language it
    // can be sure of, instead of publishing a domain nobody owns in three languages it may not have.
    const naked = JSON.stringify({ lastUpdated: "2026-11-30T05:00:00+00:00", solutions: [{ id: "s1" }] });
    const res = await sitemap(smCtx({ "data.json": naked }, "https://whatever.example/sitemap.xml"));
    const text = await res.text();
    check("a payload with no meta still yields a truthful sitemap",
          res.status === 200 && (text.match(/<loc>/g) || []).length === 1 + 1 &&
          text.includes("<loc>https://whatever.example/</loc>") &&
          !text.includes("trail.example"),
          `urls=${(text.match(/<loc>/g) || []).length}`);
  }
  check("sitemap carries alternates and lastmod",
        xml.includes('hreflang="x-default"') === false && xml.includes("hreflang=\"ar\"") &&
        xml.includes("<lastmod>2026-11-30</lastmod>"), "xhtml alternates + lastmod");
  const smEmpty = await sitemap(smCtx({}));
  check("sitemap refuses to invent pages", smEmpty.status === 503 && (await smEmpty.text()).indexOf("<loc>") === -1,
        `status=${smEmpty.status}`);

  // ── wording contract: translations.json is the source of truth ──────────
  // The page's words live in two places: the FALLBACK table inside the Function, and
  // app/translations.json. The comment at the top of functions/s/[id].js promises that this test keeps
  // them together, but the list used to be typed out by hand below — add a word to the Function, leave
  // it out of translations.json, and nothing failed. That is what a check that no longer checks looks
  // like, so the list is now read out of the Function's own source.
  const typedPageKeys = ["siteTitle", "signalRubric", "advancing", "stable", "stalling", "reversing",
                         "historyPageTitle"];   // words loadStrings supplies from translations.json
  const fnSrc = readFileSync(join(ROOT, "functions", "s", "[id].js"), "utf8");
  const fbLiteral = /const FALLBACK = (\{[\s\S]*?\n\});/.exec(fnSrc);
  const pageFallback = fbLiteral ? eval(`(${fbLiteral[1]})`) : null;
  const fallbackKeys = pageFallback
    ? [...new Set(Object.values(pageFallback).flatMap((row) => Object.keys(row)))] : [];
  check("the page's own string table is read from the Function, not retyped here",
        !!pageFallback && fallbackKeys.length >= 12,
        pageFallback ? `${fallbackKeys.length} keys read from FALLBACK` : "could not read FALLBACK");
  const pageKeys = [...new Set([...typedPageKeys, ...fallbackKeys])];
  const keySetsEqual = new Set(["en", "he", "ar"].map((l) => Object.keys(translations[l]).join(","))).size === 1;
  const missing = ["en", "he", "ar"].flatMap((l) => pageKeys.filter((k) => !(k in translations[l])).map((k) => `${l}.${k}`));
  check("translations: all three languages carry the same keys", keySetsEqual && missing.length === 0,
        missing.length ? `missing ${missing.slice(0, 4).join(" ")}` : `${Object.keys(translations.en).length} keys x 3`);
  // Every word the frontend asks for has to exist in every language it can switch to. The three
  // welcomeText variants used to be picked by direction and filled with counts the browser had
  // counted itself; when the measured sentence moved to the payload, a key renamed in app.js and
  // left in translations.json (or the reverse) would have shown up as a raw key name on the page.
  const appJs = readFileSync(join(ROOT, "app", "app.js"), "utf8");
  const usedKeys = new Set();
  for (const m of appJs.matchAll(/\bt\(\s*['"]([A-Za-z0-9_]+)['"]/g)) usedKeys.add(m[1]);
  const untranslated = [...usedKeys].flatMap((k) =>
    Object.keys(translations).filter((l) => !(k in translations[l])).map((l) => `${l}.${k}`));
  check("translations: every word app.js asks for exists in every language",
        untranslated.length === 0,
        untranslated.length ? `missing ${untranslated.slice(0, 5).join(" ")}`
                            : `${usedKeys.size} keys used, ${Object.keys(translations.en).length} shipped x ${Object.keys(translations).length}`);

  check("translations: the page's signalLevels exist in every language",
        ["en", "he", "ar"].every((l) => translations[l].signalLevels &&
          ["major", "notable", "minor"].every((k) => typeof translations[l].signalLevels[k] === "string")),
        "major/notable/minor labels present");
}

// ── /feed.xml: the subscription shape, site-wide and per tracker ─────────
// A news tracker without a subscription shape is an oddity. The feed is built from the
// published payload, so it is asserted against one: the items and their order, the channel
// identity, the per-tracker filter, the id guard (malformed and unknown alike), the 503 when
// nothing is published, and the last-good rescue under the data-signal header.
{
  const feedCtx = (store, url = "https://trail.example/feed.xml") => ({
    request: new Request(url),
    env: { peace_data: { get: async (k) => store[k] ?? null } },
  });
  const feedData = JSON.stringify({
    lastUpdated: "2026-11-30T05:00:00+00:00",
    meta: {
      slug: "peace", name: { en: "Peace Paths" },
      tagline: { en: "Where the peace efforts are headed" },
      baseUrl: "https://trail.example", languages: ["en", "he"], defaultLanguage: "en",
    },
    recentEvents: [
      { solutionId: "geneva-initiative", text: { en: "Ceasefire talks resume in Geneva" },
        date: "2026-11-30T04:00:00+00:00", source: "Reuters", tier: "initiative" },
      { solutionId: "iran-us", text: { en: "Oil revenues shift as sanctions ease" },
        date: "2026-11-29T04:00:00+00:00", source: "BBC", tier: "context" },
    ],
    solutions: [
      { id: "geneva-initiative", name: { en: "Geneva Initiative" },
        events: [{ solutionId: "geneva-initiative", text: { en: "Ceasefire talks resume in Geneva" },
                   date: "2026-11-30T04:00:00+00:00", source: "Reuters", tier: "initiative" }] },
      { id: "iran-us", name: { en: "Iran" }, events: [] },
    ],
  });
  const feedStore = { "data.json": feedData };

  const siteWide = await feed(feedCtx(feedStore));
  const siteXml = await siteWide.text();
  const items = (siteXml.match(/<item>/g) || []).length;
  check("the site-wide feed lists the recent developments, newest first",
        siteWide.status === 200 && items === 2 &&
        siteXml.indexOf("Ceasefire talks resume") < siteXml.indexOf("Oil revenues shift") &&
        (siteWide.headers.get("Content-Type") || "").includes("application/rss+xml") &&
        siteWide.headers.get("X-Papertrail-Data") === "kv",
        `status=${siteWide.status} items=${items}`);
  check("the feed channel carries the site's own name, address, language and self link",
        siteXml.includes("<title>Peace Paths</title>") &&
        siteXml.includes("<link>https://trail.example</link>") &&
        siteXml.includes("<language>en</language>") &&
        siteXml.includes('rel="self" type="application/rss+xml"'),
        "channel identity");

  const perTracker = await feed(feedCtx(feedStore,
      "https://trail.example/feed.xml?tracker=geneva-initiative"));
  const ptXml = await perTracker.text();
  check("a per-tracker feed carries only that tracker's developments, named in the title",
        perTracker.status === 200 && (ptXml.match(/<item>/g) || []).length === 1 &&
        ptXml.includes("Ceasefire talks resume") && !ptXml.includes("Oil revenues shift") &&
        ptXml.includes("Geneva Initiative"),
        `status=${perTracker.status} items=${(ptXml.match(/<item>/g) || []).length}`);

  const badId = await feed(feedCtx(feedStore, "https://trail.example/feed.xml?tracker=../data"));
  const unknown = await feed(feedCtx(feedStore, "https://trail.example/feed.xml?tracker=no-such-tracker"));
  check("a malformed or unknown tracker id is a 404, not an empty feed that looks empty",
        badId.status === 404 && unknown.status === 404,
        `malformed=${badId.status} unknown=${unknown.status}`);

  const noData = await feed(feedCtx({}));
  check("the feed refuses to invent a feed when nothing is published",
        noData.status === 503 && (await noData.text()).indexOf("<item>") === -1,
        `status=${noData.status}`);

  const rescued = await feed(feedCtx({ "data.json": feedData.slice(0, 50), "data.json.prev": feedData }));
  check("the feed serves the last good publish and says so under the data-signal header",
        rescued.status === 200 && rescued.headers.get("X-Papertrail-Data") === "snapshot",
        `status=${rescued.status} source=${rescued.headers.get("X-Papertrail-Data")}`);
}

console.log(fails ? `\n${fails} FAILURE(S)` : "\nall function tests passed");
process.exit(fails ? 1 : 0);
