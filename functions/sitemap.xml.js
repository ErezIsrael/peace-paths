// /sitemap.xml — built from what is actually published, not from a file that can go stale.
//
// The site has one screen plus one page per tracker (functions/s/[id].js), in three
// languages. A hand-written sitemap would drift the first time a category is added or
// retired, and a retired tracker is worse than a missing one: it is a 404 with a search
// snippet attached to it. So this reads the same KV key the page reads.
// The domain and the language list are the deployment's answer, and this reads them out of the
// published payload (`meta`, which the pipeline writes from site.json). The parsing is repeated
// from functions/s/[id].js rather than imported: Pages Functions resolve shared modules at build
// time, and a sitemap that fails to build is worse than ten duplicated lines. tools/
// test-functions.mjs asserts both functions agree on the same payload, so they cannot drift apart
// quietly.
const NO_META = { languages: ["en"], defaultLanguage: "en" };

function siteFrom(payload, requestUrl) {
  const meta = (payload && typeof payload.meta === "object" && payload.meta) || {};
  const langs = (Array.isArray(meta.languages) ? meta.languages : [])
    .filter((l) => typeof l === "string" && l).map((l) => l.toLowerCase());
  const base = typeof meta.baseUrl === "string" ? meta.baseUrl.replace(/\/+$/, "") : "";
  const declared = String(meta.defaultLanguage || "").toLowerCase();
  const list = langs.length ? langs : NO_META.languages.slice();
  return {
    langs: list,
    defaultLanguage: list.includes(declared) ? declared : list[0],
    baseUrl: /^https?:\/\//.test(base) ? base : new URL(requestUrl).origin,
  };
}

const XML_HEADERS = {
  "Content-Type": "application/xml; charset=utf-8",
  "Cache-Control": "public, max-age=0, s-maxage=3600, stale-while-revalidate=86400",
  "CF-CDN-Cache-Control": "public, max-age=3600, stale-while-revalidate=86400",
  "X-Content-Type-Options": "nosniff",
};

function esc(v) {
  return String(v == null ? "" : v)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&apos;");
}

function isoDate(value) {
  const d = new Date(value);
  return isNaN(d) ? "" : d.toISOString().slice(0, 10);
}

function urlBlock(base, path, lang, lastmod, alternates) {
  // The site's default language is served at the bare path; every other language is asked for by
  // parameter. `alternates` arrives with the default first, so <loc> and its own alternate agree.
  const alts = alternates.map((l) =>
    `    <xhtml:link rel="alternate" hreflang="${l}" href="${base}${path}` +
    `${l === alternates[0] ? "" : `?lang=${l}`}"/>`).join("\n");
  return `  <url>
    <loc>${base}${path}${lang === alternates[0] ? "" : `?lang=${lang}`}</loc>
${lastmod ? `    <lastmod>${lastmod}</lastmod>\n` : ""}${alts ? `${alts}\n` : ""}  </url>`;
}

// The language the site serves at the bare path is its own default; the others are asked for by
// parameter. `siteFrom` puts the default first so the ordering below needs no second lookup.
export async function onRequest(context) {
  const kv = context.env.peace_data || context.env.site_data || context.env.DATA || null;
  if (!kv) {
    return new Response('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></urlset>\n',
      { status: 503, headers: { ...XML_HEADERS, "Cache-Control": "no-store" } });
  }
  const raw = await kv.get("data.json", { cacheTtl: 60 });
  if (!raw || raw.indexOf('"solutions"') === -1) {
    // Empty on purpose rather than a plausible-looking sitemap of pages that 404.
    return new Response('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">\n</urlset>\n',
      { status: 503, headers: { ...XML_HEADERS, "Cache-Control": "no-store" } });
  }

  let data;
  try { data = JSON.parse(raw); } catch (e) {
    return new Response('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></urlset>\n',
      { status: 503, headers: { ...XML_HEADERS, "Cache-Control": "no-store" } });
  }

  const site = siteFrom(data, context.request.url);
  const lastmod = isoDate(data.lastUpdated || data.generatedAt);
  const ordered = [site.defaultLanguage].concat(site.langs.filter((l) => l !== site.defaultLanguage));
  const urls = [urlBlock(site.baseUrl, "/", site.defaultLanguage, lastmod, ordered)];
  for (const sol of data.solutions || []) {
    if (!sol || !sol.id) continue;
    const path = `/s/${sol.id}`;
    for (const lang of ordered) urls.push(urlBlock(site.baseUrl, path, lang, lastmod, ordered));
  }

  return new Response(
    `<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">
${urls.join("\n")}
</urlset>
`, { headers: XML_HEADERS });
}
