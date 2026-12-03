// Serves the site payload from KV.
//
// Two things live here beyond a KV read:
//
// 1. Cache posture. `cacheTtl` edge-caches the KV *value*, so a page view is not
//    necessarily an origin KV read. Measured with a probe (2026-11-27): this plan does
//    NOT serve a Pages Function response from the CDN — Cache-Control /
//    CF-CDN-Cache-Control are echoed but a function invocation still happens per
//    request. The headers are kept anyway; they become effective if the plan gains
//    Cache Rules. Do not add `no-store` here.
//
// 2. A fallback chain. The payload used to have exactly one source, so one bad publish
//    (truncated JSON, an emptied solution list, a run that died between the archive
//    writes and the data.json write) answered 503 and the page went blank. The
//    pipeline now copies the previous good payload to `data.json.prev` before
//    replacing it, so this function can answer with last-good data and say which
//    copy it served, via the `X-Papertrail-Data` header the frontend reads. The older
//    name this engine grew up with is sent beside it; see DATA_SIGNAL below.
const JSON_HEADERS = {
  "Content-Type": "application/json; charset=utf-8",
  "Cache-Control": "public, max-age=0, s-maxage=120, stale-while-revalidate=600",
  "CF-CDN-Cache-Control": "public, max-age=120, stale-while-revalidate=600",
  "Vary": "Accept-Encoding",
};

function unusable(value) {
  // Cheap shape checks first — parsing ~120 KB on every request would burn Worker CPU
  // for no reason. A value that fails the shape checks is parsed before we believe it.
  // (Corruption that leaves a valid head AND a valid tail is not detectable this way;
  // only a full parse would catch it, and the pipeline writes the payload in one put,
  // so partial writes show up as truncation, which this does catch.)
  if (typeof value !== "string" || value.length < 1000) return true;
  const trimmed = value.trim();
  const looksWhole = trimmed.startsWith("{") && trimmed.endsWith("}") && value.includes('"solutions"');
  if (!looksWhole) {
    try {
      const parsed = JSON.parse(value);
      return !parsed || !Array.isArray(parsed.solutions);
    } catch (e) {
      return true;
    }
  }
  // A run can also publish a well-formed payload with nothing in it (every feed down,
  // every article dropped). That renders a blank site, so it counts as unusable.
  if (value.includes('"solutions":[]')) return true;
  return false;
}

// One answer, two header names. `X-Papertrail-Data` is the name CONTRACT.md declares and the
// engine's own; `X-Peace-Paths-Data` is the name this engine grew up with, which the frontend of
// every site already reads and any external monitor may act on. Every answer sends both, so a
// site can move to the new name whenever it wants: a rename that changes one side at a time is a
// rename that breaks the page in between. The old name is dropped only once no site's frontend
// asks for it — and a site's frontend is its own file, so that day arrives per site, not per engine.
const DATA_SIGNAL = (source) => ({
  "X-Papertrail-Data": source,
  "X-Peace-Paths-Data": source,
});

export async function onRequest(context) {
  // The KV binding is named per deployment (`peace_data` on this site, `site_data` in the engine
  // template). Reading whichever one exists keeps one set of Functions deployable to either.
  const kv = context.env.peace_data || context.env.site_data || context.env.DATA;
  if (!kv) {
    return new Response("Data not available", {
      status: 503,
      headers: { "Cache-Control": "no-store", ...DATA_SIGNAL("none") },
    });
  }
  let body = await kv.get("data.json", { cacheTtl: 60 });
  let source = "kv";

  if (unusable(body)) {
    const snapshot = await kv.get("data.json.prev", { cacheTtl: 60 });
    if (unusable(snapshot)) {
      return new Response("Data not available", {
        status: 503,
        headers: { "Cache-Control": "no-store", ...DATA_SIGNAL("none") },
      });
    }
    body = snapshot;
    source = "snapshot";
  }

  const headers = { ...JSON_HEADERS, ...DATA_SIGNAL(source) };
  if (source === "snapshot") {
    // A rescue answer must not sit in any cache while the primary is being fixed, and
    // Warning: 110 tells a honest cache (and the frontend) the content is stale.
    headers["Cache-Control"] = "public, max-age=0, s-maxage=15";
    headers["CF-CDN-Cache-Control"] = "public, max-age=15";
    headers["Warning"] = '110 - "served from the last good publish (data.json.prev)"';
  }
  return new Response(body, { headers });
}
