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
//   GET /s/<id>?lang=he|en|ar   (default he, the site's default)
//   200  HTML for a solution that exists in the published data.json
//   404  the site's own 404 body, noindex, for an unknown id or a bad id
//   503  nothing published at all — same "X-Peace-Paths-Data: none" answer as /data.json
// Headers: the same CSP the static pages get from _headers (a Function response does not
// inherit _headers), and a 5-minute CDN life because the pipeline republishes every ~2 h.
const ID_RE = /^[a-z0-9][a-z0-9-]{0,79}$/;
const LANGS = ["he", "en", "ar"];
const RTL = new Set(["he", "ar"]);
const SITE = "https://peace-paths.pages.dev";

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
    siteTitle: "Peace Paths — נתיבי השלום",
    timelineHeading: "ציר זמן",
    weeklyReview: "סיכום שבועי",
    allDevelopments: "כל ההתפתחויות",
    initiativeWord: "ביוזמה",
    contextWord: "בהקשר",
    contextBadge: "הקשר",
    sourceMixPublishers: "מערכות דיווח",
    sourceMixAttested: "אושר בידי מערכה נוספת",
    reporting: "דיווח", analysis: "ניתוח", opinion: "דעה",
    signalLevels: { major: "מכריע", notable: "משמעותי", minor: "שולי" },
    backToGrid: "חזרו למסך הראשי",
    updatedOn: "עודכן",
    pageOf: "ציר הזמן של",
    pageOf: "ציר הזמן של",
    allDevelopments: "כל ההתפתעויות",
    backToGrid: "חזרה למסכ הראשי",
    updatedOn: "עודכן",
    archiveNote: "התפתעויות הנוגעות ליוזמה עצמה מסומנות; יתר הדיווחים הם ההקשר שסביבה.",
  },
  en: {
    siteTitle: "Peace Paths — tracking Middle East peace initiatives",
    timelineHeading: "Timeline",
    weeklyReview: "Weekly review",
    allDevelopments: "All developments",
    initiativeWord: "of the initiative",
    contextWord: "context",
    contextBadge: "context",
    sourceMixPublishers: "reporting outlets",
    sourceMixAttested: "confirmed by another outlet",
    reporting: "reporting", analysis: "analysis", opinion: "opinion",
    signalLevels: { major: "major", notable: "notable", minor: "minor" },
    backToGrid: "Back to the main screen",
    updatedOn: "updated",
    pageOf: "Timeline of",
    pageOf: "Timeline of",
    allDevelopments: "All developments",
    backToGrid: "Back to the main screen",
    updatedOn: "updated",
    archiveNote: "Developments about the initiative itself are marked; the rest is the context around it.",
  },
  ar: {
    siteTitle: "Peace Paths — متابعة مبادرات السلام في الشرق الأوسط",
    timelineHeading: "الخط الزمني",
    weeklyReview: "مراجعة أسبوعية",
    allDevelopments: "كل التطورات",
    initiativeWord: "من المبادرة",
    contextWord: "سياق",
    contextBadge: "سياق",
    sourceMixPublishers: "وسائل نقل",
    sourceMixAttested: "أكّدتها وسيلة أخرى",
    reporting: "خبر", analysis: "تحليل", opinion: "رأي",
    signalLevels: { major: "حاسم", notable: "مهم", minor: "هامشي" },
    backToGrid: "العودة إلى الشاشة الرئيسية",
    updatedOn: "آخر تحديث",
    pageOf: "الخط الزمني لـ",
    pageOf: "الخط الزمني لـ",
    allDevelopments: "كل التطورات",
    backToGrid: "العودة إلى الشاشة الرئيسية",
    updatedOn: "حُدّث",
    archiveNote: "التطورات المتعلقة بالمبادرة نفسها معلّمة؛ وسائر التقارير هي السياق الذي يدور حولها.",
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

async function loadStrings(request, env) {
  // One source of truth for UI words: the same translations.json the frontend reads.
  // The fallback exists so a KV/static hiccup never produces an untranslated page.
  try {
    const url = new URL("/translations.json", request.url);
    const res = await env.ASSETS.fetch(new Request(url, { method: "GET" }));
    if (res.ok) {
      const all = await res.json();
      const merged = {};
      for (const lang of LANGS) {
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

function solutionPage(sol, archive, strings, lang, canonical, updated) {
  const t = strings[lang];
  const dir = RTL.has(lang) ? "rtl" : "ltr";
  const name = pickName(sol.name, lang);
  const phases = Array.isArray(sol.phases) ? sol.phases : [];
  const phase = phases[sol.phaseIndex] || "";
  const events = (archive && archive.events) || sol.events || [];
  const milestones = (archive && archive.milestones) || [];
  const weeks = (archive && archive.weeklyHistory) || [];
  const initiativeCount = Number.isFinite(sol.initiativeCount)
    ? sol.initiativeCount : events.filter((e) => e.tier === "initiative").length;
  const contextCount = Number.isFinite(sol.contextCount)
    ? sol.contextCount : events.length - initiativeCount;
  const mix = sol.sourceMix || null;
  const levels = t.signalLevels || {};
  const icon = sol.icon || "🛤";

  const desc = pickText((sol.narrative || {}).weeklyHighlight, lang)
    || pickText((sol.narrative || {}).longTerm, lang)
    || pickText(sol.summary, lang)
    || `${t.pageOf} ${name} — Peace Paths`;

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

  const rows = events.map((ev) => {
    const lvl = ["major", "notable", "minor"].includes(ev.signal_level) ? ev.signal_level : null;
    const att = (ev.attestations || []).length;
    const title = pickText(ev.text || ev.title, lang);
    if (!title) return "";
    const link = ev.link
      ? `<a href="${esc(ev.link)}" target="_blank" rel="noopener nofollow" class="lc-event-title">${esc(title)}</a>`
      : `<span class="lc-event-title">${esc(title)}</span>`;
    return `<li class="lc-event-item">
      <span class="lc-event-date">${esc(fmtDate(ev.date, lang))}</span>
      <span class="type-badge type-${esc(ev.type || "reporting")}">${esc(t[ev.type] || ev.type || "")}</span>
      ${lvl ? `<span class="lc-signal lc-sig-${lvl}">${esc(levels[lvl] || lvl)}</span>` : ""}
      ${ev.tier === "context" ? `<span class="lc-tier-chip">${esc(t.contextBadge)}</span>` : ""}
      ${link}
      ${att ? `<span class="lc-attestations" title="${esc(t.sourceMixAttested)}">+${att}</span>` : ""}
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
      { "@type": "ListItem", position: 1, name: "Peace Paths", item: `${SITE}/` },
      { "@type": "ListItem", position: 2, name, item: `${SITE}${canonical}` },
    ],
  };
  const items = milestones.slice(0, 10).map((m, i) => ({
    "@type": "ListItem", position: i + 1, name: pickText(m, lang),
    url: `${SITE}${canonical}#${msIds[i]}`,
  }));
  const itemList = items.length ? {
    "@context": "https://schema.org", "@type": "ItemList", name: `${t.timelineHeading}: ${name}`,
    numberOfItems: items.length, itemListElement: items,
  } : null;

  const alternates = LANGS.map((l) =>
    `<link rel="alternate" hreflang="${l}" href="${SITE}${canonical}${l === "he" ? "" : `?lang=${l}`}">`).join("\n    ");

  return `<!DOCTYPE html>
<html lang="${lang}" dir="${dir}">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>${esc(name)} — Peace Paths</title>
    <meta name="description" content="${esc(desc).slice(0, 300)}">
    <meta name="robots" content="index, follow">
    <link rel="canonical" href="${SITE}${canonical}">
    ${alternates}
    <link rel="alternate" hreflang="x-default" href="${SITE}${canonical}">
    <link rel="icon" type="image/svg+xml" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><text y='.9em' font-size='90'>🛤</text></svg>">
    <meta property="og:type" content="article">
    <meta property="og:site_name" content="Peace Paths">
    <meta property="og:title" content="${esc(name)} — Peace Paths">
    <meta property="og:description" content="${esc(desc).slice(0, 200)}">
    <meta property="og:url" content="${SITE}${canonical}">
    <meta property="og:image" content="${SITE}/og.png">
    <meta property="og:locale" content="${lang === "he" ? "he_IL" : lang === "ar" ? "ar_AR" : "en_US"}">
    <meta name="twitter:card" content="summary_large_image">
    <meta name="twitter:title" content="${esc(name)} — Peace Paths">
    <meta name="twitter:description" content="${esc(desc).slice(0, 200)}">
    <meta name="twitter:image" content="${SITE}/og.png">
    <script type="application/ld+json">${JSON.stringify(jsonLd)}</script>
    ${itemList ? `<script type="application/ld+json">${JSON.stringify(itemList)}</script>` : ""}
    <link rel="stylesheet" href="/styles.css">
</head>
<body>
    <div class="app" role="main" aria-label="Peace Paths">
        <header class="header">
            <div>
                <h1 class="logo"><a href="/">🕊 Peace Paths</a></h1>
                <div class="tagline">${esc(t.pageOf)}: ${esc(name)}</div>
            </div>
            <div class="header-right">
                <span class="last-updated">${esc(t.updatedOn)}: ${esc(fmtDate(updated, lang))}</span>
            </div>
        </header>

        <nav class="lang-switcher" aria-label="Language">
            ${LANGS.map((l) => `<a class="lang-btn${l === lang ? " active" : ""}" hreflang="${l}" href="?lang=${l}">${l === "he" ? "עברית" : l === "ar" ? "العربية" : "English"}</a>`).join("\n            ")}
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
                <p class="lc-archive-note">${esc(initiativeCount)} ${esc(t.initiativeWord)} · ${esc(contextCount)} ${esc(t.contextWord)} — ${esc(t.archiveNote)}</p>
                ${timeline}
                ${weekly}
                <h2 class="lc-page-heading">${esc(t.allDevelopments)} <bdi>(${events.length})</bdi></h2>
                <ol class="lc-timeline lc-history-list">
${rows}
                </ol>
            </div>
        </article>

        <footer class="footer">
            <a href="/" class="footer-link">← ${esc(t.backToGrid)}</a>
            <span class="footer-link">Peace Paths</span>
        </footer>
    </div>
</body>
</html>`;
}

export async function onRequest(context) {
  const id = context.params.id || "";
  if (!ID_RE.test(id)) return notFound(context, "he");

  const langParam = new URL(context.request.url).searchParams.get("lang");
  const lang = LANGS.includes(langParam) ? langParam : "he";

  const raw = await context.env.peace_data.get("data.json", { cacheTtl: 60 });
  if (!raw || raw.charCodeAt(0) !== 123 || raw.indexOf('"solutions"') === -1) {
    return new Response("<!doctype html><title>503</title><p>no data published yet</p>", {
      status: 503,
      headers: { ...HTML_HEADERS, "Cache-Control": "no-store", "X-Peace-Paths-Data": "none" },
    });
  }

  let data;
  try { data = JSON.parse(raw); } catch (e) { return notFound(context, lang); }

  const sol = (data.solutions || []).find((s) => s.id === id);
  if (!sol) return notFound(context, lang);

  let archive = null;
  const arcRaw = await context.env.peace_data.get(`events/${id}.json`, { cacheTtl: 60 });
  if (arcRaw) {
    try { archive = JSON.parse(arcRaw); } catch (e) { archive = null; }
  }

  const strings = await loadStrings(context.request, context.env);
  const canonical = `/s/${id}`;
  const html = solutionPage(sol, archive, strings, lang, canonical, data.lastUpdated || data.generatedAt);
  return new Response(html, { headers: HTML_HEADERS });
}
