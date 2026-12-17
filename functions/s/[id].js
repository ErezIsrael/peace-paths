// /s/<solutionId> — one tracker's history as a page, not a panel.
//
// Why this is server-rendered: the archive (events/<id>.json, milestones, weeklyHistory)
// was only ever reachable by clicking inside a card, so a reader arriving from a search
// result or a shared link landed on the whole grid instead of the one thing they wanted,
// and a crawler saw a page whose title said nothing about the tracker. The data already
// exists in KV; this turns it into a document with a title, an OG preview and a
// crawler-visible timeline.
//
// Contract, in one place:
//   GET /s/<id>?lang=<a language this site publishes>
//        the languages and the default come from the payload's `meta` block, written by the
//        pipeline from site.json; an unknown ?lang= is not an error, it is the site's default
//   200  HTML for a solution that exists in the published data.json
//   404  the site's own 404 body, noindex, for an unknown id or a bad id
//   503  nothing published at all — same "X-Papertrail-Data: none" answer (under both
//        header names, as /data.json sends) as /data.json,
//        or a deployment whose KV binding is missing (named per site: peace_data, site_data)
// Headers: the same CSP the static pages get from _headers (a Function response does not
// inherit _headers), and a 5-minute CDN life because the pipeline republishes every ~2 h.
const ID_RE = /^[a-z0-9][a-z0-9-]{0,79}$/;

// Which languages this site publishes in, and what its readers call it, is the deployment's answer,
// and it is read out of the published payload (`meta`, which the pipeline writes from site.json).
// With no meta the page stays English and points at the address it was served from: a renderer that
// invents a domain publishes a canonical URL for a site that may not answer there.
const NO_META = { languages: ["en"], defaultLanguage: "en" };

// Direction is a property of the language, not of the site: whatever right-to-left language a site
// lists gets rtl. A language's switcher label is written the way its speakers write it, and a code
// that is not in the table is shown as itself rather than silently turned into English.
const RTL_LANGS = new Set(["ar", "dv", "fa", "he", "ku", "ps", "sd", "ug", "ur", "yi"]);
const LANGUAGE_NAMES = {
  ar: "\u0627\u0644\u0639\u0631\u0628\u064a\u0629",
  de: "Deutsch",
  en: "English",
  es: "Espa\u00f1ol",
  fr: "Fran\u00e7ais",
  he: "\u05e2\u05d1\u05e8\u05d9\u05ea",
  it: "Italiano",
  pl: "Polski",
  pt: "Portugu\u00eas",
  ru: "\u0420\u0443\u0441\u0441\u043a\u0438\u0439",
  tr: "T\u00fcrk\u00e7e",
  uk: "\u0423\u043a\u0440\u0430\u0457\u043d\u0441\u044c\u043a\u0430",
};

function siteFromPayload(data, requestUrl) {
  const meta = (data && typeof data.meta === "object" && data.meta) || {};
  const langs = (Array.isArray(meta.languages) ? meta.languages : [])
    .filter((l) => typeof l === "string" && l).map((l) => l.toLowerCase());
  const base = typeof meta.baseUrl === "string" ? meta.baseUrl.replace(/\/+$/, "") : "";
  const name = typeof meta.name === "string" ? { en: meta.name } : (meta.name || {});
  const tagline = typeof meta.tagline === "string" ? { en: meta.tagline } : (meta.tagline || {});
  const declared = String(meta.defaultLanguage || "").toLowerCase();
  const list = langs.length ? langs : NO_META.languages.slice();
  return {
    langs: list,
    defaultLanguage: list.includes(declared) ? declared : list[0],
    baseUrl: /^https?:\/\//.test(base) ? base : new URL(requestUrl).origin,
    name,
    tagline,
    slug: typeof meta.slug === "string" ? meta.slug : "",
  };
}

function kvBinding(env) {
  // The KV binding is named per deployment (`peace_data` here, `site_data` in the engine template).
  // A Function should not fail because a site called its namespace something else.
  return env.peace_data || env.site_data || env.DATA || null;
}

function brandOf(site, lang, t) {
  // The name from the payload, then the UI word a site already ships for its own title, then
  // nothing: a title tag with a dangling separator is worse than a page that does not name itself.
  return pickName(site.name, lang) || pickName(t && t.siteTitle, lang) || "";
}

const HTML_HEADERS = {
  "Content-Type": "text/html; charset=utf-8",
  "Cache-Control": "public, max-age=0, s-maxage=300, stale-while-revalidate=900",
  "CF-CDN-Cache-Control": "public, max-age=300, stale-while-revalidate=900",
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Referrer-Policy": "strict-origin-when-cross-origin",
  "Content-Security-Policy":
    "default-src 'self'; font-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data:;",
};

// If the static translations.json cannot be read, the page still renders. Kept small on
// purpose: the strings a card uses live in app/translations.json, and tools/test-functions.mjs
// asserts that every key named below is present in that file, so the two cannot drift apart.
const FALLBACK = {
  he: {
    timelineHeading: "ציר זמן",
    weeklyReview: "סיכום שבועי",
    initiativeWord: "ביוזמה",
    contextWord: "בהקשר",
    archiveNoSteps: "אף אחד מן הדיווחים כאן אינו צעד ביוזמה עצמה — אלה האירועים שסביבה.",
    archiveDayReports: "דיווחים באותו יום",
    archiveSpan: "הדיווחים כאן מכסים את {range}",
    archiveShowing: "מוצגים {shown} הדיווחים האחרונים מתוך {total}",
    contextBadge: "הקשר",
    sourceMixPublishers: "מערכות דיווח",
    sourceMixAttested: "אושר בידי מערכה נוספת",
    reporting: "דיווח", analysis: "ניתוח", opinion: "דעה",
    signalLevels: { major: "מכריע", notable: "משמעותי", minor: "שולי" },
    pageOf: "ציר הזמן של",
    allDevelopments: "כל ההתפתעויות",
    filterAll: "הכל", filterInitiative: "יוזמה", filterContext: "הקשר",
    backToGrid: "חזרה למסכ הראשי",
    updatedOn: "עודכן",
    archiveNote: "התפתעויות הנוגעות ליוזמה עצמה מסומנות; יתר הדיווחים הם ההקשר שסביבה.",
    alsoInHeading: "התפתעויות משותפות עם",
    alsoInTip: "ההתפתחות שייכת לנושא הזה ונקראת גם דרך נושא אחר — היא אינה נספרת פעמיים",
  },
  en: {
    timelineHeading: "Timeline",
    weeklyReview: "Weekly review",
    initiativeWord: "of the initiative",
    contextWord: "context",
    archiveNoSteps: "None of these reports is a step in the initiative itself — they are the events around it.",
    archiveDayReports: "reports that day",
    archiveSpan: "These reports cover {range}",
    archiveShowing: "showing the newest {shown} of {total}",
    contextBadge: "context",
    sourceMixPublishers: "reporting outlets",
    sourceMixAttested: "confirmed by another outlet",
    reporting: "reporting", analysis: "analysis", opinion: "opinion",
    signalLevels: { major: "major", notable: "notable", minor: "minor" },
    pageOf: "Timeline of",
    allDevelopments: "All developments",
    filterAll: "All", filterInitiative: "Initiative", filterContext: "Context",
    backToGrid: "Back to the main screen",
    updatedOn: "updated",
    archiveNote: "Developments about the initiative itself are marked; the rest is the context around it.",
    alsoInHeading: "Developments shared with",
    alsoInTip: "The development belongs to this tracker and is read through another as well — it is never counted twice",
  },
  ar: {
    timelineHeading: "الخط الزمني",
    weeklyReview: "مراجعة أسبوعية",
    initiativeWord: "من المبادرة",
    contextWord: "سياق",
    archiveNoSteps: "لا شيء من التقارير هنا خطوة في المبادرة ذاتها — إنها الأحداث المحيطة بها.",
    archiveDayReports: "تقارير في ذلك اليوم",
    archiveSpan: "هذه التقارير تغطي الفترة {range}",
    archiveShowing: "يُعرض {shown} من أحدث التقارير من أصل {total}",
    contextBadge: "سياق",
    sourceMixPublishers: "وسائل نقل",
    sourceMixAttested: "أكّدتها وسيلة أخرى",
    reporting: "خبر", analysis: "تحليل", opinion: "رأي",
    signalLevels: { major: "حاسم", notable: "مهم", minor: "هامشي" },
    pageOf: "الخط الزمني لـ",
    allDevelopments: "كل التطورات",
    filterAll: "الكل", filterInitiative: "المبادرة", filterContext: "السياق",
    backToGrid: "العودة إلى الشاشة الرئيسية",
    updatedOn: "حُدّث",
    archiveNote: "التطورات المتعلقة بالمبادرة نفسها معلّمة؛ وسائر التقارير هي السياق الذي يدور حولها.",
    alsoInHeading: "تطورات مشتركة مع",
    alsoInTip: "التطوّر يخصّ هذا المتتبِّع ويُقرأ عبر متتبِّع آخر أيضاً — ولا يُحسب مرّتين",
  },

};

function esc(v) {
  return String(v == null ? "" : v)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function pickText(value, lang) {
  if (value == null) return "";
  if (typeof value === "string") return value;
  return value[lang] || value.en || value.he || "";
}

function pickName(value, lang) {
  // Solution names are {en, he, ar}; fall back in the site's own order.
  if (typeof value === "string") return value;
  if (!value) return "";
  return value[lang] || value.en || value.he || value.ar || "";
}

async function loadStrings(request, env, langs) {
  // One source of truth for UI words: the same translations.json the frontend reads.
  // The fallback exists so a KV/static hiccup never produces an untranslated page.
  try {
    const url = new URL("/translations.json", request.url);
    const res = await env.ASSETS.fetch(new Request(url, { method: "GET" }));
    if (res.ok) {
      const all = await res.json();
      const merged = {};
      for (const lang of langs) {
        merged[lang] = { ...FALLBACK[lang], ...(all[lang] || {}) };
      }
      return merged;
    }
  } catch (e) { /* fall through to the built-in table */ }
  return FALLBACK;
}

function milestoneId(m, i, used) {
  // The JSON-LD ItemList points at these anchors, so a search result that lands on a
  // turning point actually scrolls to it. One helper for both, or they drift and the
  // markup promises an anchor the document does not have. Dates repeat - two turning
  // points can land on the same day - so a repeated date gets a suffix rather than a
  // duplicate id, which would be invalid HTML and would send every link to the first one.
  const d = String((m && m.date) || "").replace(/[^0-9-]/g, "");
  let id = `m-${d || String(i)}`;
  let n = 1;
  while (used && used.has(id)) id = `m-${d || String(i)}-${++n}`;
  if (used) used.add(id);
  return id;
}

function fmtDate(value, lang) {
  const d = new Date(value);
  if (isNaN(d)) return value || "";
  const locale = lang === "he" ? "he-IL" : lang === "ar" ? "ar" : "en-GB";
  try {
    return new Intl.DateTimeFormat(locale, { day: "numeric", month: "long", year: "numeric" }).format(d);
  } catch (e) {
    return d.toISOString().slice(0, 10);
  }
}

function notFound(context, lang) {
  // Same document the static 404 serves, so an unknown tracker link looks like the rest
  // of the site and never renders an empty page.
  return context.env.ASSETS.fetch(new Request(new URL("/404.html", context.request.url), { method: "GET" }))
    .then((res) => res.ok
      ? new Response(res.body, { status: 404, headers: { ...HTML_HEADERS } })
      : new Response("<!doctype html><title>404</title><p>404</p>", { status: 404, headers: HTML_HEADERS }))
    .catch(() => new Response("<!doctype html><title>404</title><p>404</p>", { status: 404, headers: HTML_HEADERS }));
}

function solutionPage(sol, archive, strings, lang, canonical, updated, site, nameById, tier) {
  const t = strings[lang] || strings[site.defaultLanguage] || {};
  const dir = RTL_LANGS.has(lang) ? "rtl" : "ltr";
  const brand = brandOf(site, lang, t);
  // A page title reads "Geneva Initiative — whatever the site calls itself". With no brand in the
  // payload the dash is not left hanging at the end of a title tag.
  const brandSuffix = brand ? ` — ${brand}` : "";
  const name = pickName(sol.name, lang);
  const phases = Array.isArray(sol.phases) ? sol.phases : [];
  const phase = phases[sol.phaseIndex] || "";
  const events = (archive && archive.events) || sol.events || [];
  // W5 filter: ?tier= narrows the rows shown, but the count the heading states stays the
  // tracker's total — a filter that hides rows must never hide the count (peace-paths rule).
  // The day headers and the span are computed on the visible set, so filtering never orphans
  // a day header above rows that are all hidden.
  const visibleEvents = tier
    ? events.filter((ev) => (ev.tier === "context" ? "context" : "initiative") === tier)
    : events;
  const milestones = (archive && archive.milestones) || [];
  const weeks = (archive && archive.weeklyHistory) || [];
  const initiativeCount = Number.isFinite(sol.initiativeCount)
    ? sol.initiativeCount : events.filter((e) => e.tier === "initiative").length;
  const contextCount = Number.isFinite(sol.contextCount)
    ? sol.contextCount : events.length - initiativeCount;
  const mix = sol.sourceMix || null;
  // A development may be read through a second facet without being counted in it, so the page says
  // where else it can be read rather than pretending it happened twice. Names come from the payload
  // in the reader's own language; an id with no tracker behind it renders as nothing.
  const names = nameById || {};
  const shared = (sol.sharedWith || []).filter((x) => x && x.id && x.id !== sol.id && names[x.id]);
  const alsoIn = shared.length
    ? `<h2 class="lc-page-heading">${esc(t.alsoInHeading)}</h2>
       <ul class="lc-also-list">${shared.map((x) => `<li class="lc-also-item">`
         + `<a href="/s/${esc(x.id)}">${esc(names[x.id])}</a> <bdi>${Number(x.count) || 0}</bdi></li>`
       ).join("")}</ul>`
    : "";
  const levels = t.signalLevels || {};
  const icon = sol.icon || "🛤";

  const desc = pickText((sol.narrative || {}).weeklyHighlight, lang)
    || pickText((sol.narrative || {}).longTerm, lang)
    || pickText(sol.summary, lang)
    || `${t.pageOf} ${name}${brandSuffix}`;

  const msIds = (() => { const used = new Set(); return milestones.map((m, i) => milestoneId(m, i, used)); })();

  const timeline = milestones.length
    ? `<h2 class="lc-page-heading">${esc(t.timelineHeading)}</h2>
       <ol class="lc-timeline">${milestones.map((m, i) => `
         <li class="lc-tl-item lc-tl-milestone" id="${esc(msIds[i])}">
           <span class="lc-tl-date">${esc(fmtDate(m.date, lang))}</span>
           <p class="lc-tl-text">${esc(pickText(m, lang))}</p>
         </li>`).join("")}
       </ol>`
    : "";

  const weekly = weeks.length
    ? `<h2 class="lc-page-heading">${esc(t.weeklyReview)}</h2>
       <ol class="lc-timeline">${weeks.map((w) => `
         <li class="lc-tl-item lc-tl-week">
           <span class="lc-tl-date">${esc(w.week || fmtDate(w.date, lang))}</span>
           <p class="lc-tl-text">${esc(pickText(w, lang))}</p>
         </li>`).join("")}
       </ol>`
    : "";

  // One day can be nearly the whole archive (the annexation tracker published 76 of its 86 rows
  // on 2026-12-01), and a list of rows with a date on each one does not show that. A header marks a
  // day only when it is actually crowded, so a quiet archive is not interrupted.
  const dayCount = {};
  visibleEvents.forEach((ev) => {
    const k = String(ev.date || "").slice(0, 10);
    if (k) dayCount[k] = (dayCount[k] || 0) + 1;
  });
  const DAY_SPLIT = 8;
  const seenDay = {};
  // The three layers of this page are different depths. The report list is the pipeline's window,
  // so its heading says what it reaches instead of letting "(87)" read as a whole history.
  const spanDays = [...new Set(visibleEvents.map((ev) => String(ev.date || "").slice(0, 10))
    .filter(Boolean))].sort();
  const span = spanDays.length >= 2
    ? `<span class="lc-archive-span"> ${esc((t.archiveSpan || "{range}")
        .replace("{range}", `${fmtDate(spanDays[0], lang)} – ${fmtDate(spanDays[spanDays.length - 1], lang)}`))}</span>`
    : "";

  // The published file may hold fewer rows than the tracker has (ARCHIVE_PUBLISH_ROWS). Say so
  // rather than letting a capped list read as the whole subject.
  // `archive` is null when the KV file is missing and the rows came off the payload instead.
  const published = (archive && archive.total) || 0;
  const shownNote = published > events.length
    ? ` <span class="lc-archive-span">${esc((t.archiveShowing || "").replace("{shown}", String(events.length))
        .replace("{total}", String(published)))}</span>`
    : "";

  // W5 filter controls. Links, not buttons-with-JS: the page's CSP is script-src 'self', and a
  // filter that is a plain query parameter works without JS, is shareable by URL, and cannot
  // drift from the server's rendering. The heading above still states the tracker's total.
  const filterBar = `<nav class="lc-filter" aria-label="${esc(t.filterAll)}">
    ${[["", t.filterAll], ["initiative", t.filterInitiative], ["context", t.filterContext]].map(([val, label]) => {
      const q = new URLSearchParams();
      q.set("lang", lang);
      if (val) q.set("tier", val);
      return `<a class="lc-filter-btn${(tier || "") === val ? " active" : ""}" href="?${q.toString()}">${esc(label)}</a>`;
    }).join("\n      ")}
    ${tier ? `<span class="lc-filter-count"><bdi>${visibleEvents.length}</bdi> / <bdi>${events.length}</bdi></span>` : ""}
  </nav>`;

  const rows = visibleEvents.map((ev) => {
    const dayKey = String(ev.date || "").slice(0, 10);
    const crowding = (dayCount[dayKey] || 0) >= DAY_SPLIT && dayKey && !seenDay[dayKey]
      ? `<li class="lc-archive-day">${esc(fmtDate(dayKey, lang))} <bdi>${dayCount[dayKey]}</bdi> ` +
        `${esc(t.archiveDayReports)}</li>`
      : "";
    if (dayKey) seenDay[dayKey] = true;
    const lvl = ["major", "notable", "minor"].includes(ev.signal_level) ? ev.signal_level : null;
    const att = (ev.attestations || []).length;
    const title = pickText(ev.text || ev.title, lang);
    if (!title) return "";
    const link = ev.link
      ? `<a href="${esc(ev.link)}" target="_blank" rel="noopener nofollow" class="lc-event-title">${esc(title)}</a>`
      : `<span class="lc-event-title">${esc(title)}</span>`;
    return crowding + `<li class="lc-event-item">
      <span class="lc-event-date">${esc(fmtDate(ev.date, lang))}</span>
      <span class="type-badge type-${esc(ev.type || "reporting")}">${esc(t[ev.type] || ev.type || "")}</span>
      ${lvl ? `<span class="lc-signal lc-sig-${lvl}">${esc(levels[lvl] || lvl)}</span>` : ""}
      ${ev.tier === "context" ? `<span class="lc-tier-chip">${esc(t.contextBadge)}</span>` : ""}
      ${link}
      ${att ? `<span class="lc-attestations" title="${esc(t.sourceMixAttested)}">+${att}</span>` : ""}
      ${(ev.also_in || []).filter((cid) => cid !== sol.id && names[cid])
        .map((cid) => `<span class="lc-also" title="${esc(t.alsoInTip)}">⧉ ${esc(names[cid])}</span>`).join("")}
      <span class="lc-source">${esc(ev.source || "")}</span>
    </li>`;
  }).filter(Boolean).join("\n");

  const evidence = mix ? `<p class="lc-evidence">
      <span class="lc-ev"><bdi>${mix.publishers}</bdi> ${esc(t.sourceMixPublishers)}</span>
      <span class="lc-ev-sep" aria-hidden="true">·</span>
      <span class="lc-ev"><bdi>${mix.attested}</bdi> ${esc(t.sourceMixAttested)}</span>
      ${(mix.leans || []).map((l) => `<span class="lc-lean">${esc(l.lean)} <bdi>${l.n}</bdi></span>`).join("")}
    </p>` : "";

  // One ItemList of the turning points, one BreadcrumbList. Crawler-visible, in the page's
  // own language, and the ids are the same ones the payload uses.
  const jsonLd = {
    "@context": "https://schema.org",
    "@type": "BreadcrumbList",
    itemListElement: [
      { "@type": "ListItem", position: 1, name: brand || "Home", item: `${site.baseUrl}/` },
      { "@type": "ListItem", position: 2, name, item: `${site.baseUrl}${canonical}` },
    ],
  };
  const items = milestones.slice(0, 10).map((m, i) => ({
    "@type": "ListItem", position: i + 1, name: pickText(m, lang),
    url: `${site.baseUrl}${canonical}#${msIds[i]}`,
  }));
  const itemList = items.length ? {
    "@context": "https://schema.org", "@type": "ItemList", name: `${t.timelineHeading}: ${name}`,
    numberOfItems: items.length, itemListElement: items,
  } : null;

  // One alternate per language this site actually publishes. An entry for a language the payload
  // does not carry would send a crawler to a page it cannot read.
  const alternates = site.langs.map((l) =>
    `<link rel="alternate" hreflang="${l}" href="${site.baseUrl}${canonical}` +
    `${l === site.defaultLanguage ? "" : `?lang=${l}`}">`).join("\n    ");

  return `<!DOCTYPE html>
<html lang="${lang}" dir="${dir}">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>${esc(name)}${esc(brandSuffix)}</title>
    <meta name="description" content="${esc(desc).slice(0, 300)}">
    <meta name="robots" content="index, follow">
    <link rel="canonical" href="${site.baseUrl}${canonical}">
    ${alternates}
    <link rel="alternate" hreflang="x-default" href="${site.baseUrl}${canonical}">
    <link rel="icon" type="image/svg+xml" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><text y='.9em' font-size='90'>🛤</text></svg>">
    <meta property="og:type" content="article">
    <meta property="og:site_name" content="${esc(brand)}">
    <meta property="og:title" content="${esc(name)}${esc(brandSuffix)}">
    <meta property="og:description" content="${esc(desc).slice(0, 200)}">
    <meta property="og:url" content="${site.baseUrl}${canonical}">
    <meta property="og:image" content="${site.baseUrl}/og.png">
    <meta property="og:locale" content="${lang === "he" ? "he_IL" : lang === "ar" ? "ar_AR" : "en_US"}">
    <meta name="twitter:card" content="summary_large_image">
    <meta name="twitter:title" content="${esc(name)}${esc(brandSuffix)}">
    <meta name="twitter:description" content="${esc(desc).slice(0, 200)}">
    <meta name="twitter:image" content="${site.baseUrl}/og.png">
    <script type="application/ld+json">${JSON.stringify(jsonLd)}</script>
    ${itemList ? `<script type="application/ld+json">${JSON.stringify(itemList)}</script>` : ""}
    <link rel="stylesheet" href="/styles.css">
    <style>
      .lc-filter { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin: 10px 0 14px; }
      .lc-filter-btn { padding: 4px 12px; border: 1px solid rgba(128,128,128,.45); border-radius: 14px;
        text-decoration: none; color: inherit; font-size: .85em; white-space: nowrap; }
      .lc-filter-btn.active { background: #2e7d5b; border-color: #2e7d5b; color: #fff; }
      .lc-filter-count { font-size: .8em; opacity: .75; }
    </style>
</head>
<body>
    <div class="app" role="main" aria-label="${esc(brand || name)}">
        <header class="header">
            <div>
                <h1 class="logo"><a href="/">🕊 ${esc(brand)}</a></h1>
                <div class="tagline">${esc(pickText(site.tagline, lang) || t.pageOf)}${esc(name ? `: ${name}` : "")}</div>
            </div>
            <div class="header-right">
                <span class="last-updated">${esc(t.updatedOn)}: ${esc(fmtDate(updated, lang))}</span>
            </div>
        </header>

        <nav class="lang-switcher" aria-label="Language">
            ${site.langs.map((l) => `<a class="lang-btn${l === lang ? " active" : ""}" hreflang="${l}" href="?lang=${l}">${esc(LANGUAGE_NAMES[l] || l)}</a>`).join("\n            ")}
        </nav>

        <article class="layered-card ${esc(sol.direction || "stable")}">
            <div class="lc-wrapper">
                <div class="lc-header">
                    <span class="lc-icon">${esc(icon)}</span>
                    <h2 class="lc-name">${esc(name)}</h2>
                    ${sol.direction ? `<span class="lc-direction ${esc(sol.direction)}">${esc(t[sol.direction] || sol.direction)}</span>` : ""}
                    ${phase ? `<span class="lc-layer-title">${esc(phase)}</span>` : ""}
                </div>
                ${evidence}
                ${t.signalRubric ? `<p class="lc-level-legend">${esc(t.signalRubric)}</p>` : ""}
                ${initiativeCount === 0 && contextCount > 0
                  ? `<p class="lc-archive-note lc-archive-nosteps">${esc(t.archiveNoSteps)}</p>`
                  : `<p class="lc-archive-note">${esc(initiativeCount)} ${esc(t.initiativeWord)} · ${esc(contextCount)} ${esc(t.contextWord)} — ${esc(t.archiveNote)}</p>`}
                ${timeline}
                ${weekly}
                ${alsoIn}
                <h2 class="lc-page-heading">${esc(t.allDevelopments)} <bdi>(${events.length})</bdi>${span}${shownNote}</h2>
                ${filterBar}
                <ol class="lc-timeline lc-history-list">
${rows}
                </ol>
            </div>
        </article>

        <footer class="footer">
            <a href="/" class="footer-link">← ${esc(t.backToGrid)}</a>
            <span class="footer-link">${esc(brand)}</span>
        </footer>
    </div>
</body>
</html>`;
}

export async function onRequest(context) {
  const id = context.params.id || "";
  const kv = kvBinding(context.env);
  if (!kv) {
    // A missing binding is a broken deployment, not an empty site: name the thing that is missing
    // instead of answering 503 with no trace of the cause.
    return new Response("<!doctype html><title>503</title><p>KV binding missing (expected site_data)</p>",
      { status: 503, headers: { ...HTML_HEADERS, "Cache-Control": "no-store" } });
  }
  if (!ID_RE.test(id)) return notFound(context, NO_META.defaultLanguage);

  const raw = await kv.get("data.json", { cacheTtl: 60 });
  if (!raw || raw.charCodeAt(0) !== 123 || raw.indexOf('"solutions"') === -1) {
    return new Response("<!doctype html><title>503</title><p>no data published yet</p>", {
      status: 503,
      headers: { ...HTML_HEADERS, "Cache-Control": "no-store",
        // Both names, because there is no payload here to read the site's choice from — the same rule
        // functions/data.json.js applies to its 503. A page that cannot be rendered should fail under every
        // name a reader may be watching.
        "X-Papertrail-Data": "none", "X-Peace-Paths-Data": "none" },
    });
  }

  let data;
  try { data = JSON.parse(raw); } catch (e) { return notFound(context, NO_META.defaultLanguage); }

  // The payload has to be read before the language is settled: only it says which languages this
  // site publishes, and a ?lang= the site does not speak is not a page worth serving.
  const site = siteFromPayload(data, context.request.url);
  const query = new URL(context.request.url).searchParams;
  const langParam = (query.get("lang") || "").toLowerCase();
  const lang = site.langs.includes(langParam) ? langParam : site.defaultLanguage;
  // W5 filter: ?tier=initiative|context narrows the rows; anything else (including a stray
  // value) is the unfiltered view, never an error.
  const tierParam = (query.get("tier") || "").toLowerCase();
  const tier = tierParam === "initiative" || tierParam === "context" ? tierParam : "";

  const sol = (data.solutions || []).find((s) => s.id === id);
  if (!sol) return notFound(context, lang);

  let archive = null;
  const arcRaw = await kv.get(`events/${id}.json`, { cacheTtl: 60 });
  if (arcRaw) {
    try { archive = JSON.parse(arcRaw); } catch (e) { archive = null; }
  }

  const strings = await loadStrings(context.request, context.env, site.langs);
  const canonical = `/s/${id}`;
  // The other trackers, named in the language this page is being served in.
  const nameById = {};
  (data.solutions || []).forEach((x) => { if (x && x.id) nameById[x.id] = pickText(x.name, lang) || ""; });
  const html = solutionPage(sol, archive, strings, lang, canonical,
    data.lastUpdated || data.generatedAt, site, nameById, tier);
  return new Response(html, { headers: HTML_HEADERS });
}
