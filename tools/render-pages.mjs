#!/usr/bin/env node
/* Render /s/<id> locally from what is published, so the page can be opened in a browser.
 *
 *   node tools/render-pages.mjs                       # the site this checkout is
 *   node tools/render-pages.mjs --site rust-watch     # a site nested in the engine checkout
 *   node tools/render-pages.mjs --base http://localhost:8770 --out C:/tmp/pp-pages
 *   node tools/render-pages.mjs --id geneva-initiative --lang ar
 *
 * There is no `wrangler pages dev` workflow here (no dev server dependency in this repo), so
 * instead of pretending one exists this drives the real function code with the real published
 * data: the payload and the archives are fetched over HTTP, the KV and ASSETS bindings are
 * stubbed, and the HTML that comes out is the same bytes the route would return.
 * node tools/test-functions.mjs asserts the contract; this is for looking at it.
 *
 * Two ways this used to answer about the wrong site, both measured 2026-12-04. A flag it does not
 * take was ignored, so `--site rust-watch` ran as the engine checkout; and the shipped example was
 * the fallback address, so it went out to `papertrail-example.pages.dev` — a site that does not
 * exist — and reported a bare `[TypeError: fetch failed]`. An unknown flag is an error now, and the
 * example is never a silent choice: rendering a mock site proves nothing about yours.
 */
import { copyFileSync, mkdirSync, readFileSync, writeFileSync, mkdtempSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const ENGINE = join(dirname(fileURLToPath(import.meta.url)), "..");

function arg(name, dflt = null) {
  const i = process.argv.indexOf(`--${name}`);
  return i === -1 ? dflt : process.argv[i + 1];
}

const KNOWN = new Set(["base", "out", "id", "lang", "site"]);
const unknown = process.argv.slice(2).filter((a) => a.startsWith("--") && !KNOWN.has(a.slice(2)));
if (unknown.length) {
  console.error(`unknown flag(s): ${unknown.join(", ")} — this tool takes --site, --base, --out, `
    + "--id, --lang");
  process.exit(1);
}

const onlyId = arg("id", null);
const onlyLang = arg("lang", null);
const siteArg = arg("site", null);
const ROOT = siteArg ? join(ENGINE, "sites", siteArg) : ENGINE;
if (siteArg && !existsSync(join(ROOT, "site.json"))) {
  console.error(`--site ${siteArg}: no site.json at ${ROOT} — make the site first (pt new / pt wizard)`);
  process.exit(1);
}

// Where the site lives is in the site's own config. A tool that carries someone else's address
// measures their site and reports yours.
function siteBase() {
  try { return (JSON.parse(readFileSync(join(ROOT, "site.json"), "utf8")).base_url || "").trim(); }
  catch { return ""; }
}
const base = (arg("base", siteBase())).replace(/\/+$/, "");
if (!base) {
  console.error(siteArg
    ? `site ${siteArg} has no base_url in ${join(ROOT, "site.json")} — pass --base <url>. A local `
      + `preview answers it: python pt.py serve --site ${siteArg} --port 8770`
    : "no address to render — pass --site <slug> for a site of this checkout, or --base "
      + "<url> for one that is published. The pages have to be rendered as some real site, or the "
      + "check proves nothing; site.example.json is deliberately not a fallback.");
  process.exit(1);
}
console.log(`rendering ${siteArg ? `site ${siteArg} ` : ""}as served from ${base}`);
const outDir = arg("out", join(process.env.TEMP || tmpdir(), "papertrail-pages"));

const tmp = mkdtempSync(join(tmpdir(), "pp-render-"));
if (!existsSync(join(ROOT, "functions/s/[id].js"))) {
  console.error(`${join(ROOT, "functions/s/[id].js")} is not here — nothing to render`);
  process.exit(1);
}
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
// The languages are the site's, read from the payload it just published. This list used to be
// hardcoded to he/en/ar, which rendered Arabic pages for a site that publishes only English.
const siteLangs = (data.meta && Array.isArray(data.meta.languages) && data.meta.languages.length)
  ? data.meta.languages : ["he", "en", "ar"];
const defaultLang = (data.meta && data.meta.defaultLanguage) || (siteLangs.includes("he") ? "he" : siteLangs[0]);
const langs = onlyLang ? [onlyLang] : siteLangs;
for (const sol of data.solutions || []) {
  if (onlyId && sol.id !== onlyId) continue;
  for (const lang of langs) {
    const query = lang === defaultLang ? "" : `?lang=${lang}`;
    const res = await onRequest({
      params: { id: sol.id },
      request: new Request(`${base}/s/${sol.id}${query}`),
      env,
    });
    const html = await res.text();
    const file = join(outDir, `s-${sol.id}${lang === defaultLang ? "" : `-${lang}`}.html`);
    writeFileSync(file, html);
    const title = /<title>([^<]*)/.exec(html)?.[1] ?? "";
    console.log(`${String(res.status)} ${String(html.length).padStart(6)} B  ${file}\n     ${title}`);
  }
}
console.log(`\nopen them with:  cd "${outDir}" && python -m http.server 8791`);
console.log("(the pages link /styles.css and /fonts/, so copy app/* next to them or serve app/ as the root)");
