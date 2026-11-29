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
import { mkdtempSync, copyFileSync } from "node:fs";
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

const kv = (store) => ({ env: { peace_data: { get: async (k) => store[k] ?? null } } });

// Dense payloads: padding *outside* the JSON would make "truncation" fake (the object
// would still parse and simply be followed by spaces) — the first version of this test
// did exactly that and proved nothing.
function body(n, filler = 6000) {
  const each = n ? Math.floor(filler / n) : 0;
  return JSON.stringify({
    lastUpdated: "2026-11-29T10:00:00+00:00",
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
  const src = res.headers.get("X-Peace-Paths-Data");
  const warn = res.headers.get("Warning");
  const ok = res.status === wantStatus && src === wantSource &&
             (wantWarning ? (warn || "").startsWith(wantWarning) : warn === null);
  check(name, ok, `status=${res.status} source=${src} warning=${warn ? "yes" : "no"} ` +
                  `cache=${res.headers.get("Cache-Control")}`);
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

console.log(fails ? `\n${fails} FAILURE(S)` : "\nall function tests passed");
process.exit(fails ? 1 : 0);
