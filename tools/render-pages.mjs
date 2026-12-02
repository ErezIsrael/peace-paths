#!/usr/bin/env node
/* Render /s/<id> locally from what is published, so the page can be opened in a browser.
 *
 *   node tools/render-pages.mjs                      # every solution in the live payload
 *   node tools/render-pages.mjs --base http://localhost:8766 --out C:/tmp/pp-pages
 *   node tools/render-pages.mjs --id geneva-initiative --lang ar
 *
 * There is no `wrangler pages dev` workflow here (no dev server dependency in this repo), so
 * instead of pretending one exists this drives the real function code with the real published
 * data: the payload and the archives are fetched over HTTP, the KV and ASSETS bindings are
 * stubbed, and the HTML that comes out is the same bytes the route would return.
 * node tools/test-functions.mjs asserts the contract; this is for looking at it.
 */
import { copyFileSync, mkdirSync, readFileSync, writeFileSync, mkdtempSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");

function arg(name, dflt = null) {
  const i = process.argv.indexOf(`--${name}`);
  return i === -1 ? dflt : process.argv[i + 1];
}

// Where the site lives is in the site's own config. A tool that carries someone else's address
// measures their site and reports yours.
function siteBase() {
  for (const name of ["site.json", "site.example.json"]) {
    try { return (JSON.parse(readFileSync(join(ROOT, name), "utf8")).base_url || "").trim(); }
    catch { /* try the next one */ }
  }
  return "";
}
const base = (arg("base", siteBase())).replace(/\/+$/, "");
if (!base) {
  console.error("no base_url — set it in site.json or pass --base <url>: the pages have to be "
    + "rendered as some real site, or the check proves nothing");
  process.exit(1);
}
const outDir = arg("out", join(process.env.TEMP || tmpdir(), "papertrail-pages"));
const onlyId = arg("id", null);
const onlyLang = arg("lang", null);

const tmp = mkdtempSync(join(tmpdir(), "pp-render-"));
copyFileSync(join(ROOT, "functions/s/[id].js"), join(tmp, "solution_page.mjs"));
const onRequest = (await import(pathToFileURL(join(tmp, "solution_page.mjs")).href)).onRequest;

async function text(path) {
  const res = await fetch(base + path);
  return res.ok ? await res.text() : null;
}

const raw = await text("/data.json");
if (!raw) {
  console.error(`could not read ${base}/data.json — is the site reachable?`);
  process.exit(1);
}
const data = JSON.parse(raw);
const translations = readFileSync(join(ROOT, "app", "translations.json"), "utf8");
const notFound = existsSync(join(ROOT, "app/404.html")) ? readFileSync(join(ROOT, "app/404.html"), "utf8") : "<!doctype html><title>404</title>";

const archiveCache = new Map();
for (const sol of data.solutions || []) {
  archiveCache.set(`events/${sol.id}.json`, await text(`/events/${sol.id}.json`));
}

const env = {
  peace_data: { get: async (k) => archiveCache.get(k) ?? (k === "data.json" ? raw : null) },
  ASSETS: {
    fetch: async (req) => {
      const p = new URL(req.url).pathname;
      if (p === "/translations.json") return new Response(translations, { status: 200 });
      if (p === "/404.html") return new Response(notFound, { status: 200 });
      return new Response("not found", { status: 404 });
    },
  },
};

mkdirSync(outDir, { recursive: true });
const langs = onlyLang ? [onlyLang] : ["he", "en", "ar"];
for (const sol of data.solutions || []) {
  if (onlyId && sol.id !== onlyId) continue;
  for (const lang of langs) {
    const query = lang === "he" ? "" : `?lang=${lang}`;
    const res = await onRequest({
      params: { id: sol.id },
      request: new Request(`${base}/s/${sol.id}${query}`),
      env,
    });
    const html = await res.text();
    const file = join(outDir, `s-${sol.id}${lang === "he" ? "" : `-${lang}`}.html`);
    writeFileSync(file, html);
    const title = /<title>([^<]*)/.exec(html)?.[1] ?? "";
    console.log(`${String(res.status)} ${String(html.length).padStart(6)} B  ${file}\n     ${title}`);
  }
}
console.log(`\nopen them with:  cd "${outDir}" && python -m http.server 8791`);
console.log("(the pages link /styles.css and /fonts/, so copy app/* next to them or serve app/ as the root)");
