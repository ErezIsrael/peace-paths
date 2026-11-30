// /sitemap.xml — built from what is actually published, not from a file that can go stale.
//
// The site has one screen plus one page per tracker (functions/s/[id].js), in three
// languages. A hand-written sitemap would drift the first time a category is added or
// retired, and a retired tracker is worse than a missing one: it is a 404 with a search
// snippet attached to it. So this reads the same KV key the page reads.
const SITE = "https://peace-paths.pages.dev";
const LANGS = ["he", "en", "ar"];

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

function urlBlock(path, lang, lastmod, alternates) {
  const alts = alternates.map((l) =>
    `    <xhtml:link rel="alternate" hreflang="${l}" href="${SITE}${path}${l === "he" ? "" : `?lang=${l}`}"/>`).join("\n");
  return `  <url>
    <loc>${SITE}${path}${lang === "he" ? "" : `?lang=${lang}`}</loc>
${lastmod ? `    <lastmod>${lastmod}</lastmod>\n` : ""}${alts ? `${alts}\n` : ""}  </url>`;
}

export async function onRequest(context) {
  const raw = await context.env.peace_data.get("data.json", { cacheTtl: 60 });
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

  const lastmod = isoDate(data.lastUpdated || data.generatedAt);
  const urls = [urlBlock("/", "he", lastmod, LANGS)];
  for (const sol of data.solutions || []) {
    if (!sol || !sol.id) continue;
    const path = `/s/${sol.id}`;
    for (const lang of LANGS) urls.push(urlBlock(path, lang, lastmod, LANGS));
  }

  return new Response(
    `<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">
${urls.join("\n")}
</urlset>
`, { headers: XML_HEADERS });
}
