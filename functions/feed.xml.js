// /feed.xml — an RSS 2.0 feed of the site's recent developments, built from what is actually
// published (the same KV key /data.json and the per-tracker page read), not from a file that can
// go stale. A news tracker without a subscription shape is an oddity; this is that shape.
//
// One route serves both: the bare /feed.xml is the site-wide recent feed, and
// /feed.xml?tracker=<id> is one tracker's. The id is validated with the same rule the /s/<id>
// page uses (^[a-z0-9][a-z0-9-]{0,79}$), so an unknown or malformed id is a 404 rather than an
// empty feed that looks like a tracker with nothing in it.
//
// The data-signal headers, the last-good fallback and the cache posture are repeated from
// functions/data.json.js; the XML escaping and the site reading from functions/sitemap.xml.js —
// Pages Functions resolve shared modules at build time, and a feed that fails to build is worse
// than a few duplicated lines. tools/test-functions.mjs asserts the routes agree on one payload.
const ID_RE = /^[a-z0-9][a-z0-9-]{0,79}$/;
const NO_META = { languages: ["en"], defaultLanguage: "en" };
const MAX_ITEMS = 50;

// Cache posture matching /data.json (the feed changes as often as the payload does).
const FEED_HEADERS = {
  "Content-Type": "application/rss+xml; charset=utf-8",
  "Cache-Control": "public, max-age=0, s-maxage=120, stale-while-revalidate=600",
  "CF-CDN-Cache-Control": "public, max-age=120, stale-while-revalidate=600",
  "Vary": "Accept-Encoding",
  "X-Content-Type-Options": "nosniff",
};

// Repeated from functions/data.json.js. A payload with no legacyDataHeader key at all came from
// an engine that sent both names, so it keeps getting both.
const asksForLegacyName = (text) =>
  !text || !/"legacyDataHeader"\s*:/.test(text) || /"legacyDataHeader"\s*:\s*true/.test(text);
const DATA_SIGNAL = (source, legacy = true) => (legacy
  ? { "X-Papertrail-Data": source, "X-Peace-Paths-Data": source }
  : { "X-Papertrail-Data": source });

function unusable(value) {
  if (typeof value !== "string" || value.length < 100) return true;
  const trimmed = value.trim();
  if (!(trimmed.startsWith("{") && trimmed.endsWith("}"))) return true;
  if (value.includes('"solutions":[]')) return true;
  try {
    const parsed = JSON.parse(value);
    return !parsed || !Array.isArray(parsed.solutions);
  } catch (e) {
    return true;
  }
}

function siteFrom(payload, requestUrl) {
  const meta = (payload && typeof payload.meta === "object" && payload.meta) || {};
  const langs = (Array.isArray(meta.languages) ? meta.languages : [])
    .filter((l) => typeof l === "string" && l).map((l) => l.toLowerCase());
  const base = typeof meta.baseUrl === "string" ? meta.baseUrl.replace(/\/+$/, "") : "";
  const declared = String(meta.defaultLanguage || "").toLowerCase();
  const list = langs.length ? langs : NO_META.languages.slice();
  return {
    meta,
    langs: list,
    defaultLanguage: list.includes(declared) ? declared : list[0],
    baseUrl: /^https?:\/\//.test(base) ? base : new URL(requestUrl).origin,
  };
}

// One reader-facing string out of a trilingual field, in the language the feed is written in,
// falling back to English and then to whatever the field does carry.
function pickLang(value, lang) {
  if (typeof value === "string") return value;
  if (!value || typeof value !== "object") return "";
  if (typeof value[lang] === "string" && value[lang].trim()) return value[lang];
  if (typeof value.en === "string" && value.en.trim()) return value.en;
  for (const k of Object.keys(value)) {
    if (typeof value[k] === "string" && value[k].trim()) return value[k];
  }
  return "";
}

function esc(v) {
  return String(v == null ? "" : v)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&apos;");
}

// RSS wants RFC 822; toUTCString already produces that shape ("Wed, 01 Jan 2020 00:00:00 GMT").
function rfc822(value) {
  if (!value) return "";
  const d = new Date(value);
  return isNaN(d) ? "" : d.toUTCString();
}

function emptyFeed() {
  return '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0" '
    + 'xmlns:atom="http://www.w3.org/2005/Atom">\n  <channel>\n  </channel>\n</rss>\n';
}

function feedResponse(xml, status, source, body) {
  const headers = { ...FEED_HEADERS, ...DATA_SIGNAL(source, asksForLegacyName(body)) };
  if (status === 503) headers["Cache-Control"] = "no-store";
  if (status === 404) headers["Cache-Control"] = "no-store";
  return new Response(xml, { status, headers });
}

function notFound() {
  return new Response("Not found", { status: 404, headers: { "Cache-Control": "no-store" } });
}

function rssItem(ev, site, base) {
  if (!ev || typeof ev !== "object") return "";
  const title = pickLang(ev.text, site.defaultLanguage);
  if (!title) return "";
  const solId = ev.solutionId || ev.solution || "";
  const link = solId ? `${base}/s/${encodeURIComponent(solId)}` : base;
  const when = rfc822(ev.date);
  const source = pickLang(ev.source, site.defaultLanguage) || "";
  const guid = `${solId || "site"}:${ev.date || ""}:${source}`;
  const descBits = [source ? `<b>${esc(source)}</b>` : "", esc(title)].filter(Boolean).join(" — ");
  return `    <item>
      <title>${esc(title)}</title>
      <link>${esc(link)}</link>
      <guid isPermaLink="false">${esc(guid)}</guid>
      ${when ? `<pubDate>${when}</pubDate>\n` : ""}      <description>${descBits}</description>
      ${solId ? `<category>${esc(solId)}</category>\n` : ""}    </item>`;
}

export async function onRequest(context) {
  const url = new URL(context.request.url);
  const tracker = (url.searchParams.get("tracker") || "").trim();
  if (tracker && !ID_RE.test(tracker)) return notFound();

  const kv = context.env.peace_data || context.env.site_data || context.env.DATA || null;
  if (!kv) return feedResponse(emptyFeed(), 503, "none", null);

  let body = await kv.get("data.json", { cacheTtl: 60 });
  let source = "kv";
  if (unusable(body)) {
    const snapshot = await kv.get("data.json.prev", { cacheTtl: 60 });
    if (unusable(snapshot)) return feedResponse(emptyFeed(), 503, "none", null);
    body = snapshot;
    source = "snapshot";
  }

  let data;
  try { data = JSON.parse(body); } catch (e) {
    return feedResponse(emptyFeed(), 503, "none", body);
  }

  const site = siteFrom(data, url);
  const siteName = pickLang(site.meta.name, site.defaultLanguage)
    || pickLang(site.meta.slug, site.defaultLanguage) || "Tracker";
  const description = pickLang(site.meta.description, site.defaultLanguage)
    || pickLang(site.meta.tagline, site.defaultLanguage) || "";

  let events;
  let channelTitle = siteName;
  let selfLink = `${site.baseUrl}/feed.xml`;
  if (tracker) {
    const sol = (data.solutions || []).find((s) => s && s.id === tracker);
    if (!sol) return notFound();
    events = sol.events || [];
    const solName = pickLang(sol.name, site.defaultLanguage);
    if (solName) channelTitle = `${siteName} — ${solName}`;
    selfLink = `${site.baseUrl}/feed.xml?tracker=${encodeURIComponent(tracker)}`;
  } else {
    events = data.recentEvents || [];
  }

  const items = events.slice(0, MAX_ITEMS).map((ev) => rssItem(ev, site, site.baseUrl)).filter(Boolean);
  const lastBuild = rfc822(data.lastUpdated || data.generatedAt);
  const xml = `<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>${esc(channelTitle)}</title>
    <description>${esc(description)}</description>
    <link>${esc(site.baseUrl)}</link>
    <atom:link href="${esc(selfLink)}" rel="self" type="application/rss+xml"/>
    <language>${esc(site.defaultLanguage)}</language>
    ${lastBuild ? `<lastBuildDate>${lastBuild}</lastBuildDate>\n` : ""}${items.join("\n")}
  </channel>
</rss>
`;
  return feedResponse(xml, 200, source, body);
}