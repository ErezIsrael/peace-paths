// Serves the pipeline's run report (KV key: health.json) so the page can tell a
// quiet world from a dead pipeline. The payload itself only says when it was made;
// health.json says whether the job that makes it is still succeeding, and for how
// long the site should wait before saying so out loud.
//
// Written last by upload_to_cloudflare(), after data.json landed — so a stale
// health.json means the publish before it was the last one that worked.
const JSON_HEADERS = {
  "Content-Type": "application/json; charset=utf-8",
  "Cache-Control": "public, max-age=0, s-maxage=120, stale-while-revalidate=600",
  "CF-CDN-Cache-Control": "public, max-age=120, stale-while-revalidate=600",
  "Vary": "Accept-Encoding",
};

export async function onRequest(context) {
  // Same binding tolerance as /data.json (`peace_data` here, `site_data` in the engine template):
  // a missing binding is reported as "no health report published", not as an exception.
  const kv = context.env.peace_data || context.env.site_data || context.env.DATA;
  const health = kv ? await kv.get("health.json", { cacheTtl: 60 }) : null;
  if (!health) {
    // 404 rather than a synthetic "healthy" answer: the frontend treats a missing
    // report as "no evidence", not as good news.
    return new Response(JSON.stringify({ error: "no health report published" }), {
      status: 404,
      headers: { ...JSON_HEADERS, "Cache-Control": "public, max-age=0, s-maxage=30" },
    });
  }
  return new Response(health, { headers: JSON_HEADERS });
}
