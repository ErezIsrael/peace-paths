/* ── Peace Paths — Frontend App v5 (Narrative Pipeline) ─── */

// No hardcoded categories — solutions render dynamically from data.activeSolutions

const MOMENTUM_CONFIG_KEYS = {
  advancing: 'momentumAdvancing',
  stable: 'momentumStable',
  stalling: 'momentumStalling',
};

const APP_VERSION = 'v0.10.1';

// Escape untrusted (feed-derived) text before interpolating into innerHTML
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}

const MOMENTUM_ICONS = {
  advancing: { icon: '🟢', cls: 'momentum-advancing' },
  stable:    { icon: '🟡', cls: 'momentum-stable' },
  stalling:  { icon: '🔴', cls: 'momentum-stalling' },
};

function getDirectionLabel(key) {
  return t(key) || key;
}

// Current language
let currentLang = 'he';
let translations = {};

/* ── Translation System ───────────────────────────────── */
// Start both requests the moment the script parses. boot() used to await
// translations.json *before* asking for data.json, which serialized two
// round-trips in front of the first contentful paint.
const _translationsReq = fetch('./translations.json')
  .then(r => (r.ok ? r.json() : null)).catch(() => null);
// The Pages Function says which copy answered, under two header names: the one the engine's CONTRACT
// declares (`X-Papertrail-Data`) and the older one this site has always read (`X-Peace-Paths-Data`). Both
// are sent on every answer, so read the new one and fall back — this page works whether the Functions in
// front of it are the pair or the old single name. Only the function knows whether it had to rescue the
// publish, and the payload cannot say that about itself.
function servedFromHeader(r) {
  return r.headers.get('X-Papertrail-Data') || r.headers.get('X-Peace-Paths-Data') || 'kv';
}
const _dataReq = fetch('./data.json').then(async r => {
  if (!r.ok) return null;
  const payload = await r.json();
  return { payload, servedFrom: servedFromHeader(r) };
}).catch(() => null);
// The pipeline's run report. A missing report is treated as "no evidence", never as
// good news — the banner then falls back to the payload's own timestamp.
const _healthReq = fetch('./health.json')
  .then(r => (r.ok ? r.json() : null)).catch(() => null);

async function loadTranslations() {
  try {
    const loaded = await _translationsReq;
    translations = loaded || { en: {}, he: {}, ar: {} };
  } catch (e) {
    console.warn('translations.json unavailable:', e);
    translations = { en: {}, he: {}, ar: {} };
  }
}

function t(key) {
  const lang = translations[currentLang] || {};
  return lang[key] || translations.en?.[key] || key;
}

/* ── The site's own identity, read from the payload ──────────────────────
   `meta` is written by the pipeline out of site.json: what the site is called, what it promises
   under that name, which languages it publishes and what its default is. The name and the address
   used to be typed into the renderer, which meant the engine could not describe another site — and
   meant a clone shipped the wrong brand. */
let siteMeta = null;

function setSiteMeta(meta) {
  siteMeta = (meta && typeof meta === 'object') ? meta : null;
}

function metaText(field) {
  const v = siteMeta ? siteMeta[field] : null;
  if (typeof v === 'string') return v.trim();
  if (v && typeof v === 'object') return String(v[currentLang] || v.en || '').trim();
  return '';
}

// The payload's word if it has one for this language, otherwise the UI word the site ships.
function brandName() { return metaText('name') || t('siteTitle'); }
function taglineText() { return metaText('tagline') || t('tagline'); }

// A language is offered only if the payload publishes it and the UI words cover it; a switcher that
// offers a language the payload cannot serve shows the reader English and tells them it is Arabic.
function availableLanguages() {
  const words = Object.keys(translations || {});
  const published = siteMeta && Array.isArray(siteMeta.languages)
    ? siteMeta.languages.map((l) => String(l).toLowerCase()) : null;
  const list = published ? published.filter((l) => words.includes(l)) : words;
  return list.length ? list : (words.length ? words : ['en']);
}

// One storage key per site, keyed by the slug in meta, so two trackers served from the same browser
// do not overwrite each other's language. The pre-rename key is still read for one release.
const LEGACY_LANG_KEY = 'peace-paths-lang';
function langStorageKey() {
  const slug = siteMeta && typeof siteMeta.slug === 'string' ? siteMeta.slug : '';
  return `${slug || 'papertrail'}-lang`;
}

/* Take the identity out of the payload and make the page match it. Called once the payload is in
   hand: until then the page is dressed with the words in translations.json, which is what a first
   paint has to use, and it is also why the language buttons are rebuilt here — they were built from
   the UI words, and only the payload says which languages this site publishes. */
function applySiteMeta() {
  setSiteMeta(data ? data.meta : null);
  initLanguageSwitcher();
  // Until the payload arrived, the language could only be guessed from the browser. The payload
  // declares one, and that declaration outranks the guess — unless the reader has already chosen,
  // in which case their choice wins and is left exactly where they left it.
  const chosen = localStorage.getItem(langStorageKey()) || localStorage.getItem(LEGACY_LANG_KEY)
    || (new URLSearchParams(window.location.search).get('lang') || '');
  if (!chosen || !availableLanguages().includes(currentLang)) currentLang = detectLanguage();
  applyLanguage(currentLang);
}

// Direction is a property of the language, not of this site: any right-to-left language the payload
// lists must render rtl, or a future language arrives broken.
const RTL_LANGS = new Set(['ar', 'dv', 'fa', 'he', 'ku', 'ps', 'sd', 'ug', 'ur', 'yi']);
const LANGUAGE_LABELS = {
  ar: '\u0627\u0644\u0639\u0631\u0628\u064a\u0629', de: 'Deutsch', en: 'English', es: 'Espa\u00f1ol',
  fr: 'Fran\u00e7ais', he: '\u05e2\u05d1\u05e8\u05d9\u05ea', it: 'Italiano', pl: 'Polski',
  pt: 'Portugu\u00eas', ru: '\u0420\u0443\u0441\u0441\u043a\u0438\u0439', tr: 'T\u00fcrk\u00e7e',
  uk: '\u0423\u043a\u0440\u0430\u0457\u043d\u0441\u044c\u043a\u0430',
};

function getLangDirection(lang) {
  return RTL_LANGS.has(lang || currentLang) ? 'rtl' : 'ltr';
}

function applyLanguage(lang) {
  currentLang = lang;
  document.documentElement.lang = lang;
  document.documentElement.dir = getLangDirection();
  localStorage.setItem(langStorageKey(), lang);
  document.title = brandName();

  // Update language switcher
  document.querySelectorAll('.lang-btn').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.lang === lang);
  });

  // Update static UI elements
  const logoText = document.getElementById('logoText');
  if (logoText) logoText.textContent = brandName();
  const tagline = document.querySelector('.tagline');
  if (tagline) tagline.textContent = taglineText();
  const infoBtn = document.getElementById('infoBtn');
  if (infoBtn) infoBtn.textContent = `ℹ ${t('howItWorks')}`;
  const modalClose = document.getElementById('modalClose');
  if (modalClose) modalClose.textContent = t('close');
  if (setSearchLabels) setSearchLabels();
  refreshSearchIfActive();

  // Section headers
  const sectionHeaders = document.querySelectorAll('.section-header');
  if (sectionHeaders[0]) {
    // Recent Activity — keep the live dot
    const dot = sectionHeaders[0].querySelector('.live-dot');
    sectionHeaders[0].textContent = '';
    if (dot) sectionHeaders[0].appendChild(dot);
    sectionHeaders[0].appendChild(document.createTextNode(' ' + (t('recentActivity') || 'Recent Activity')));
  }
  if (sectionHeaders[1]) sectionHeaders[1].textContent = t('solutions') || 'Solutions';

  // Footer
  const footer = document.querySelector('.footer');
  if (footer) {
    const ps = footer.querySelectorAll('p');
    if (ps[0]) ps[0].textContent = t('footerDisclaimer');
    if (ps[1]) {
      const fc = data?.feedCount || document.getElementById('feedCount')?.textContent || '';
      ps[1].innerHTML = t('footerData').replace('{n}', `<span id="feedCount">${esc(fc)}</span>`);
    }
    if (ps[2]) ps[2].textContent = t('footerAlgorithmic');
  }
  // Footer legal links
  const privacyLink = document.getElementById('privacyLink');
  if (privacyLink) privacyLink.textContent = t('privacyPolicy');
  const termsLink = document.getElementById('termsLink');
  if (termsLink) termsLink.textContent = t('termsService');
  const accessibilityLink = document.getElementById('accessibilityLink');
  if (accessibilityLink) accessibilityLink.textContent = t('accessibility');
  // Other footer links
  const footerLinks = document.querySelectorAll('.footer-links .footer-link:not(#versionTag):not(#privacyLink):not(#termsLink):not(#accessibilityLink)');
  if (footerLinks[0]) footerLinks[0].textContent = t('reportBug');
  if (footerLinks[1]) footerLinks[1].textContent = t('buyCoffee');
  if (footerLinks[2]) footerLinks[2].textContent = t('contactEmail');

  // Activity "show more" button
  const moreBtn = document.getElementById('showMoreActivity');
  if (moreBtn && moreBtn.style.display !== 'none' && activityFeedEvents.length > feedShowing) {
    const extra = Math.min(12, activityFeedEvents.length - feedShowing);
    moreBtn.textContent = `${extra} ${t('showMore')}`;
  }

  // Refresh info modal if open
  const overlay = document.getElementById('modalOverlay');
  if (overlay && overlay.classList.contains('active')) {
    renderInfoModal();
  }

  // Refresh refresh badge title
  const refreshBadge = document.getElementById('refreshBadge');
  if (refreshBadge) refreshBadge.title = t('refreshTitle');

  // Re-render momentum banner (direction label + trilingual summary)
  if (data?.overallMomentum) renderMomentum(data.overallMomentum);

  // Re-render with new language
  if (data) renderAll(data);
}

function detectLanguage() {
  const offered = availableLanguages();

  // A choice the reader already made, under this site's own key or the one written before keys
  // were per-site.
  const saved = localStorage.getItem(langStorageKey()) || localStorage.getItem(LEGACY_LANG_KEY);
  if (saved && offered.includes(saved)) return saved;

  const params = new URLSearchParams(window.location.search);
  const urlLang = (params.get('lang') || '').toLowerCase();
  if (offered.includes(urlLang)) return urlLang;

  // The language the site declares outranks a guess from the visitor's locale: "this site speaks
  // Hebrew first" is the operator's answer, not something to infer. The browser is consulted only
  // when nothing declares anything — which is what an English-only site needs, and it is then asked
  // for a language the payload actually publishes.
  const declared = siteMeta ? String(siteMeta.defaultLanguage || '').toLowerCase() : '';
  if (offered.includes(declared)) return declared;

  const browser = (navigator.language || 'en').slice(0, 2).toLowerCase();
  if (offered.includes(browser)) return browser;

  return offered[0];
}

/* ── Helpers ─────────────────────────────────────────── */
function parseDate(dateStr) {
  if (!dateStr) return null;
  let d = new Date(dateStr);
  if (!isNaN(d.getTime())) return d;
  const normalized = dateStr
    .replace(/^\w+,?\s*/, '')
    .replace(/\s+-\s+/, ' ');
  d = new Date(normalized);
  if (!isNaN(d.getTime())) return d;
  return null;
}

function formatTime(dateStr) {
  const d = parseDate(dateStr);
  if (!d) return t('recent') || 'recent';
  const now = new Date();
  const diffMs = now - d;
  const diffHrs = diffMs / 3600000;
  // Relative times used to be hardcoded English ("7m ago") even on the Hebrew
  // and Arabic UI.
  const rel = (key, fallback, n) => (t(key) || fallback).replace('{n}', n);
  if (diffHrs < 1) {
    const mins = Math.floor(diffMs / 60000);
    return mins < 1 ? (t('now') || 'now') : rel('minutesAgo', '{n}m ago', mins);
  }
  if (diffHrs < 24) return rel('hoursAgo', '{n}h ago', Math.floor(diffHrs));
  const days = Math.floor(diffHrs / 24);
  if (days < 7) return rel('daysAgo', '{n}d ago', days);
  return d.toLocaleDateString(currentLang === 'he' ? 'he-IL' : currentLang === 'ar' ? 'ar' : 'en-US', { month: 'short', day: 'numeric' });
}

/* ── Script Detection Regexes ─────────────────────────── */
const HE_BROADER = /[\u05D0-\u05EA\u05F0-\u05F4\uFB1D-\uFB4F]/; // Hebrew letters + presentation forms
const AR_BROADER = /[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]/; // Arabic + extended

function hasScriptText(lang, text) {
  // Returns true if `text` contains characters in the expected script for `lang`
  if (lang === 'he') return HE_BROADER.test(text);
  if (lang === 'ar') return AR_BROADER.test(text);
  return true; // English — no script check
}

function sanitizeText(text) {
  // Handle AI pipeline producing JSON array strings like ["text1", "text2"]
  // If the string starts with [ and ends with ], extract the first element
  if (typeof text !== 'string') return text;
  const trimmed = text.trim();
  if (trimmed.startsWith('[') && trimmed.endsWith(']')) {
    // First try standard JSON.parse
    try {
      const arr = JSON.parse(trimmed);
      if (Array.isArray(arr) && arr.length > 0) {
        return arr.filter(s => typeof s === 'string' && s.trim()).join(' · ');
      }
    } catch (e) {
      // JSON.parse failed (e.g. unescaped quotes inside strings like ארה"ב)
      // Fallback: strip outer brackets, find first '", "' separator, take first element
      const inner = trimmed.slice(1, -1).trim();
      const sepIdx = inner.indexOf('", "');
      if (sepIdx > 0) {
        let first = inner.slice(0, sepIdx);
        first = first.replace(/^"/, '').replace(/"$/, '').trim();
        if (first) return first;
      }
      // Ultimate fallback: just strip brackets and outer quotes
      return inner.replace(/^"|"$/g, '').trim();
    }
  }
  return text;
}

/* ── Multilingual Text Helper ─────────────────────────── */
function getLangText(obj, fallback) {
  if (typeof obj === 'string') return sanitizeText(obj);
  if (!obj || typeof obj !== 'object') return fallback || '';

  // If current language key exists and has content, use it
  if (obj[currentLang] && obj[currentLang].trim()) {
    const cur = sanitizeText(obj[currentLang]);
    // Guard: for RTL languages, verify the field actually contains native script
    // Catches: (a) empty fields, (b) English text stored in he/ar field,
    //         (c) pure-ASCII fallbacks that differ from en
    if (currentLang === 'he' || currentLang === 'ar') {
      if (hasScriptText(currentLang, cur)) {
        return cur; // Genuine Hebrew/Arabic text
      }
      // No native script found — this is untranslated English masquerading as he/ar
      // Fall through to English fallback below
    } else {
      return cur;
    }
  }

  // Fallback: prefer English over hiding the section entirely
  if (obj.en) return sanitizeText(obj.en);
  return fallback || '';
}

/* ── Data Loading ────────────────────────────────────── */
let data = null;
let dataServedFrom = 'kv';   // 'kv' | 'snapshot' | 'none'
let health = null;           // health.json, or null when nothing has been published
let activityFeedEvents = [];
const FEED_MAX = 4;
let feedShowing = FEED_MAX;

async function loadData() {
  let fresh = null;
  try {
    fresh = await _dataReq;
  } catch (err) {
    console.warn('data.json request failed:', err);
  }
  try {
    health = await _healthReq;
  } catch (e) {
    health = null;
  }
  if (fresh && fresh.payload) {
    data = fresh.payload;
    dataServedFrom = fresh.servedFrom;
    applySiteMeta();
    renderAll(data);
    return;
  }
  // The KV read failed (the Pages Function answers 503). There is no deployed
  // fallback file, so say so plainly instead of fetching a path that answers
  // 200 with index.html and then throws inside res.json().
  console.error('data.json unavailable');
  const grid = document.getElementById('solutionsGrid');
  if (grid) {
    grid.innerHTML = '';
    grid.setAttribute('aria-busy', 'false');
  }
  const ms = document.getElementById('momentumSummary');
  if (ms) ms.textContent = t('error') || 'Failed to load data';
}

/* ── Classification Warning ──────────────────────────── */
function renderClassificationWarning(aiHealth) {
  const container = document.getElementById('classificationWarning');
  if (!container) return;
  const method = aiHealth?.classificationMethod;
  if (method === 'keyword-fallback') {
    container.style.display = 'flex';
    container.innerHTML = `
      <span style="font-size:18px">⚠️</span>
      <div>
        <strong>${t('keywordFallback')}</strong><br>
        <span style="font-size:12px;color:var(--text-muted)">
          ${t('keywordFallbackDesc')}
        </span>
      </div>
    `;
  } else {
    container.style.display = 'none';
  }
}

/* ── Freshness ────────────────────────────────────────
   The payload renders whether it is an hour or a week old; only the pipeline knows
   whether a quiet page means a quiet news week or a job that died. health.json says
   when the last publish happened and how long to wait before saying so out loud. */
function renderFreshness() {
  const el = document.getElementById('staleWarning');
  if (!el) return;
  const made = data?.lastUpdated || health?.generatedAt;
  const madeDate = made ? new Date(made) : null;
  const ageH = madeDate && !isNaN(madeDate) ? (Date.now() - madeDate.getTime()) / 3600000 : NaN;
  const limit = (health && health.staleAfterHours) || 26;
  const rows = [];
  if (Number.isFinite(ageH) && ageH > limit) {
    const when = madeDate.toLocaleDateString(currentLang === 'he' ? 'he-IL'
      : currentLang === 'ar' ? 'ar' : 'en-US', { day: 'numeric', month: 'long', year: 'numeric' });
    rows.push({ icon: '⏳', title: t('staleData'), desc: t('staleDataDesc').replace('{time}', when) });
  } else if (dataServedFrom === 'snapshot') {
    rows.push({ icon: '🗂️', title: t('snapshotTitle'), desc: t('snapshotDesc') });
  }
  if (!rows.length) {
    el.style.display = 'none';
    el.innerHTML = '';
    return;
  }
  el.style.display = 'flex';
  el.innerHTML = rows.map(r => `
    <span class="status-icon" aria-hidden="true">${r.icon}</span>
    <div>
      <strong>${esc(r.title)}</strong><br>
      <span class="status-desc">${esc(r.desc)}</span>
    </div>`).join('<span class="status-sep" aria-hidden="true"></span>');
}

/* ── Source mix ──────────────────────────────────────────────────────
   The card used to speak with one anonymous voice. sourceMix comes from the tracker's
   whole archive: how many publishers stand behind it, how many of its developments a
   second publisher confirmed, and what share comes from its single biggest outlet.
   Twelve events from one outlet are not twelve reports, so the second-source number is
   shown even when it is zero — "0 confirmed" is the honest reading, not a blank. */
function leanLabel(key) {
  const map = (translations[currentLang] || {}).leanLabels
    || (translations.en || {}).leanLabels || {};
  return map[key] || key;   // an unknown lean is shown as-is, never dropped
}

function buildSourceMix(solution) {
  const mix = solution.sourceMix;
  if (!mix || !mix.publishers) return null;
  const attested = mix.attested || 0;
  const parts = [
    `<span class="lc-ev"><bdi>${mix.publishers}</bdi> <small>${esc(t('sourceMixPublishers'))}</small></span>`,
    `<span class="lc-ev"><bdi>${attested}</bdi> <small>${esc(t('sourceMixAttested'))}</small></span>`,
  ];
  if (mix.topShare) {
    parts.push(`<span class="lc-ev"><bdi>${mix.topShare}%</bdi> <small>${esc(t('sourceMixTopShare'))}</small></span>`);
  }
  const leans = (mix.leans || []).slice(0, 4).map(l =>
    `<span class="lc-lean">${esc(leanLabel(l.lean))} <bdi>${l.n}</bdi></span>`).join('');
  const el = document.createElement('div');
  el.className = 'lc-evidence';
  el.setAttribute('aria-label', t('sourceMixSummary')
    .replace('{publishers}', mix.publishers)
    .replace('{attested}', attested)
    .replace('{topShare}', mix.topShare || 0));
  el.innerHTML = parts.join('<span class="lc-ev-sep" aria-hidden="true">·</span>')
    + (leans ? `<span class="lc-ev-leans">${leans}</span>` : '');
  if (mix.top && mix.top.length) {
    el.title = mix.top.map(p => `${p.name} ×${p.n}`).join(', ');
  }
  return el;
}

/* ── Welcome / Momentum Banner ──────────────────────── */
function renderMomentum(momentum) {
  if (!momentum) return;
  const banner = document.getElementById('momentumBanner');
  const cfg = MOMENTUM_ICONS[momentum.direction] || MOMENTUM_ICONS.stable;
  banner.className = `momentum-banner ${cfg.cls}`;

  // One owner for a sentence that reports a measurement: the pipeline. `overallMomentum.summary` is
  // assembled from this site's own words (vocabulary.json), in the site's own languages. The browser
  // used to recount the directions out of solutions[] and build a second sentence out of
  // translations.json — two owners, and the two counts had already drifted apart once. The greeting
  // above it is voice, not measurement, and stays in translations.json.
  const welcomeEl = document.getElementById('welcomeText');
  const summaryEl = document.getElementById('momentumSummary');
  const said = getLangText(momentum.summary, '') || getLangText(momentum.label, '');
  welcomeEl.textContent = t('missionText');
  summaryEl.textContent = said;
}

/* ── Activity Feed ───────────────────────────────────── */
function buildActivityFeed() {
  const all = [];
  const nameById = {};
  (data.solutions || []).forEach(s => { nameById[s.id] = getLangText(s.name, ''); });

  // Usable in the current language? RTL builds must not fall back to English.
  const usableInLang = (txt) => {
    if (typeof txt === 'string') {
      return (currentLang === 'en') || hasScriptText(currentLang, sanitizeText(txt));
    }
    if (txt && txt[currentLang] && txt[currentLang].trim()) {
      const sanitized = sanitizeText(txt[currentLang]);
      return (currentLang === 'en') || hasScriptText(currentLang, sanitized);
    }
    return false;
  };

  if (data.recentEvents && data.recentEvents.length) {
    // New shape: the pipeline ships the recent events once, globally.
    data.recentEvents.forEach(ev => {
      if (!usableInLang(ev.text)) return;
      all.push({ ...ev, solutionId: ev.solutionId, solutionName: nameById[ev.solutionId] || '' });
    });
  } else {
    (data.solutions || []).forEach(sol => {
      (sol.events || []).forEach(ev => {
        if (!usableInLang(ev.text)) return;
        all.push({ ...ev, solutionId: sol.id, solutionName: getLangText(sol.name, '') });
      });
    });
  }
  all.sort((a, b) => {
    const da = parseDate(a.date) || new Date(0);
    const db = parseDate(b.date) || new Date(0);
    return db - da;
  });
  activityFeedEvents = all;
  renderActivityFeed();
}

function renderActivityFeed() {
  const container = document.getElementById('activityFeed');
  const show = activityFeedEvents.slice(0, feedShowing);
  container.innerHTML = '';

  show.forEach(ev => {
    const item = document.createElement('div');
    item.className = `activity-item sentiment-${ev.sentiment || 'neutral'}`;
    const evText = esc(getLangText(ev.text));
    /* The feed carries the exception, not the rule: 40 rows with three chips each is a table,
       not a news list. Only `major` is marked here - the rows where the initiative itself moved.
       notable/minor are readable in the card and in the archive, where they are compared. */
    item.innerHTML = `
      <span class="activity-time">${formatTime(ev.date)}</span>
      <span class="activity-solution">${esc(ev.solutionName)}</span>
      ${ev.tier === 'context' ? `<span class="lc-tier-chip">${esc(t('contextBadge'))}</span>` : ''}
      ${ev.signal_level === 'major' ? signalChip(ev) : ''}
      ${ev.link ? `<a href="${esc(ev.link)}" target="_blank" rel="noopener" class="activity-link">${evText}</a>` : `<span class="activity-text">${evText}</span>`}
    `;
    container.appendChild(item);
  });

  const moreBtn = document.getElementById('showMoreActivity');
  if (feedShowing >= activityFeedEvents.length) {
    moreBtn.style.display = 'none';
  } else {
    moreBtn.style.display = 'block';
    const extra = Math.min(12, activityFeedEvents.length - feedShowing);
    moreBtn.textContent = `${extra} ${t('showMore')}`;
  }
}

document.getElementById('showMoreActivity')?.addEventListener('click', () => {
  if (feedShowing < activityFeedEvents.length) {
    feedShowing += 12;
    renderActivityFeed();
  } else if (feedShowing === FEED_MAX) {
    feedShowing = activityFeedEvents.length;
    renderActivityFeed();
  }
});

/* ── Peace Path Progress Track ───────────────────────── */
/* ── Site search ─────────────────────────────────────
   Searches the rows the payload already ships (the recent feed and the inline card
   rows) instantly, and — on the first query that needs it — each tracker's archive,
   the same events/<id>.json files the "all events" layers fetch. The deep tier is
   lazy: a reader who never searches never pays for it, and an archive file the
   reader already opened is cached in `eventArchive` and counts as loaded.
   Matching normalises case, Hebrew niqqud and final letters, Arabic tashkeel and
   alef/ta-marbuta/alef-maqsura variants, and quote shapes, so a reader searching in
   the language they read also matches rows written with different orthography. */
const SEARCH_MIN_CHARS = 2;
const SEARCH_RESULT_CAP = 50;
let searchArchivePromise = null;
let setSearchLabels = null;

function normalizeForSearch(s) {
  return String(s == null ? '' : s)
    .toLowerCase()
    // Hebrew: niqqud and accents stripped; final letters folded to their base form
    .replace(/[\u0591-\u05BD\u05BF\u05C1-\u05C7]/g, '')
    .replace(/\u05DA/g, '\u05DB').replace(/\u05DD/g, '\u05DE')
    .replace(/\u05DF/g, '\u05E0').replace(/\u05E3/g, '\u05E4')
    .replace(/\u05E5/g, '\u05E6')
    // Arabic: tashkeel, Quranic marks and tatweel stripped; alef and ya variants folded
    .replace(/[\u064B-\u065F\u0670\u06D6-\u06ED\u0640]/g, '')
    .replace(/[\u0622\u0623\u0625]/g, '\u0627')
    .replace(/\u0629/g, '\u0647')
    .replace(/\u0649/g, '\u064A')
    // geresh/gershayim and straight quotes unified, so ארה"ב matches ארה'ב
    .replace(/[\u05F3\u05F4\u0022]/g, "'")
    .replace(/\s+/g, ' ')
    .trim();
}

function searchEventText(ev) {
  const txt = ev && ev.text;
  if (typeof txt === 'string') return txt;
  if (txt && typeof txt === 'object') return ['en', 'he', 'ar'].map(l => txt[l] || '').join(' ');
  return '';
}

function ensureSearchArchives() {
  if (searchArchivePromise) return searchArchivePromise;
  const ids = [...new Set(((data && data.solutions) || []).map(s => s.id).filter(Boolean))];
  searchArchivePromise = Promise.allSettled(ids.map(id => fetchEventArchive(id))).then(() => true);
  return searchArchivePromise;
}

function collectSearchRows(q) {
  const out = [];
  const seen = new Set();
  const nameById = {};
  (data.solutions || []).forEach(s => { nameById[s.id] = getLangText(s.name, '') || ''; });
  const push = (ev, solId) => {
    if (!ev) return;
    const key = ev.link || `${ev.date}|${ev.source}|${searchEventText(ev).slice(0, 60)}`;
    if (seen.has(key)) return;
    seen.add(key);
    const hay = normalizeForSearch(`${searchEventText(ev)} ${ev.source || ''} ${nameById[solId] || ''}`);
    if (!hay.includes(q)) return;
    const text = getLangText(ev.text, '');
    if (!text) return;   // a row the reader cannot read in this language is not a result
    out.push({ ev, solId, text });
  };
  (data.recentEvents || []).forEach(ev => push(ev, ev.solutionId));
  (data.solutions || []).forEach(s => (s.events || []).forEach(ev => push(ev, s.id)));
  eventArchive.forEach((arc, solId) => (arc.events || []).forEach(ev => push(ev, solId)));
  out.sort((a, b) => (parseDate(b.ev.date) || new Date(0)) - (parseDate(a.ev.date) || new Date(0)));
  return out;
}

function searchResultsLabel(n) {
  if (currentLang === 'ar') {
    if (n === 1) return t('searchResultsOne');
    if (n === 2) return t('searchResultsTwo');
    return t('searchResults').replace('{n}', n);
  }
  if (currentLang === 'he' && n === 1) return t('searchResultsOne');
  return t('searchResults').replace('{n}', n);
}

function renderSearchResults(rows, deep) {
  const resultsEl = document.getElementById('searchResults');
  const statusEl = document.getElementById('searchStatus');
  if (!resultsEl || !statusEl) return;
  if (!rows.length) {
    resultsEl.hidden = true;
    resultsEl.innerHTML = '';
    statusEl.textContent = t('searchNoResults');
    return;
  }
  const shown = rows.slice(0, SEARCH_RESULT_CAP);
  let label = searchResultsLabel(rows.length);
  if (!deep) label += ` · ${t('searchArchivesLoading')}`;
  statusEl.textContent = label;
  resultsEl.hidden = false;
  resultsEl.innerHTML = '';
  const nameById = {};
  (data.solutions || []).forEach(s => { nameById[s.id] = getLangText(s.name, '') || ''; });
  shown.forEach(({ ev, solId, text }) => {
    const item = document.createElement('div');
    item.className = 'search-result-item';
    item.innerHTML = `
      <span class="search-result-time">${esc(formatTime(ev.date))}</span>
      ${solId ? `<a class="search-result-solution" href="/s/${esc(encodeURIComponent(solId))}">${esc(nameById[solId] || solId)}</a>` : ''}
      ${ev.tier === 'context' ? `<span class="lc-tier-chip">${esc(t('contextBadge'))}</span>` : ''}
      ${ev.signal_level === 'major' ? signalChip(ev) : ''}
      ${ev.link ? `<a href="${esc(ev.link)}" target="_blank" rel="noopener" class="search-result-text">${esc(text)}</a>` : `<span class="search-result-text">${esc(text)}</span>`}
      ${ev.source ? `<span class="search-result-source">${esc(ev.source)}</span>` : ''}
    `;
    resultsEl.appendChild(item);
  });
  if (rows.length > SEARCH_RESULT_CAP) {
    const note = document.createElement('div');
    note.className = 'search-result-note';
    note.textContent = t('searchResultMore').replace('{n}', SEARCH_RESULT_CAP);
    resultsEl.appendChild(note);
  }
}

function runSiteSearch() {
  const input = document.getElementById('siteSearch');
  const statusEl = document.getElementById('searchStatus');
  if (!input || !statusEl || !data) return;
  const q = normalizeForSearch(input.value);
  const resultsEl = document.getElementById('searchResults');
  if (q.length < SEARCH_MIN_CHARS) {
    if (resultsEl) { resultsEl.hidden = true; resultsEl.innerHTML = ''; }
    statusEl.textContent = '';
    return;
  }
  renderSearchResults(collectSearchRows(q), eventArchive.size > 0);
  ensureSearchArchives().then(() => {
    const cur = document.getElementById('siteSearch');
    if (cur && normalizeForSearch(cur.value) === q) {
      renderSearchResults(collectSearchRows(q), true);
    }
  });
}

function refreshSearchIfActive() {
  const input = document.getElementById('siteSearch');
  if (input && normalizeForSearch(input.value).length >= SEARCH_MIN_CHARS) runSiteSearch();
}

function initSearch() {
  const input = document.getElementById('siteSearch');
  if (!input) return;
  setSearchLabels = () => {
    input.placeholder = t('searchPlaceholder') || '';
    input.setAttribute('aria-label', t('searchAriaLabel') || '');
  };
  setSearchLabels();
  let timer = null;
  input.addEventListener('input', () => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(runSiteSearch, 150);
  });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      input.value = '';
      runSiteSearch();
    }
  });
}

function buildPeacePath(solution) {
  const phases = solution.phases || [];
  const total = phases.length;
  if (total === 0) return null;
  const idx = Math.min(Math.max(solution.phaseIndex || 0, 0), total - 1);

  const pct = Math.round(((idx + 1) / total) * 100);

  const track = document.createElement('div');
  track.className = 'peace-path';

  const rail = document.createElement('div');
  rail.className = 'peace-path__rail';
  // total === 1 → single phase occupies the whole track (avoid NaN from /0)
  const fillPct = total > 1 ? (idx / (total - 1)) * 100 : 100;
  const fill = document.createElement('div');
  fill.className = 'peace-path__rail-fill';
  fill.style.width = `${fillPct}%`;
  const dash = document.createElement('div');
  dash.className = 'peace-path__rail-dash';
  dash.style.width = `${total > 1 ? Math.max(0, (1 - idx / (total - 1)) * 100) : 0}%`;
  rail.appendChild(fill);
  rail.appendChild(dash);
  track.appendChild(rail);

  const nodes = document.createElement('div');
  nodes.className = 'peace-path__nodes';

  // Peace path always LTR (CSS direction:ltr on .peace-path)
  const orderedPhases = phases;
  const activeIdx = idx;

  orderedPhases.forEach((p, i) => {
    const node = document.createElement('div');
    node.className = 'peace-path__node';
    const dot = document.createElement('div');
    if (i < activeIdx) dot.className = 'peace-path__dot done';
    else if (i === activeIdx) dot.className = 'peace-path__dot active';
    else dot.className = 'peace-path__dot future';
    const label = document.createElement('div');
    label.className = 'peace-path__label';
    if (i < activeIdx) label.classList.add('done');
    else if (i === activeIdx) label.classList.add('active');
    else label.classList.add('future');
    const phaseText = getLangText(p);
    const short = phaseText.length > 28 ? phaseText.slice(0, 26) + '…' : phaseText;
    label.textContent = `${i + 1}. ${short}`;
    label.title = phaseText;
    node.appendChild(dot);
    node.appendChild(label);
    nodes.appendChild(node);
  });

  track.appendChild(nodes);

  const pctBadge = document.createElement('div');
  pctBadge.className = 'peace-path__pct';
  pctBadge.textContent = `${pct}%`;
  track.appendChild(pctBadge);

  return track;
}

/* ── Type Badge ──────────────────────────────────────── */
function typeBadge(type) {
  const labels = { reporting: t('reporting'), analysis: t('analysis'), opinion: t('opinion') };
  const label = labels[type] || type;
  return `<span class="type-badge type-${type}">${label}</span>`;
}

/* ── How important a development was ──────────────────────────────────
   There used to be a number here (1-10). Measured over 158 published events it meant
   nothing: a quarter of events sat exactly on 5, nothing reached 9 or 10, and a strike
   could out-rank a signed agreement. The classifier now answers with three levels against
   a written rubric, so the reader sees the word the model actually chose. An older payload
   without signal_level renders no chip at all — a number we did not earn is worse than no
   number. */
function signalLabel(key) {
  const map = (translations[currentLang] || {}).signalLevels
    || (translations.en || {}).signalLevels || {};
  return map[key] || key;
}

function signalChip(ev) {
  const lvl = ev && ['major', 'notable', 'minor'].includes(ev.signal_level) ? ev.signal_level : null;
  if (!lvl) return '';
  return `<span class="lc-signal lc-sig-${lvl}" title="${esc(t('signalRubric'))}">${esc(signalLabel(lvl))}</span>`;
}

/* ── Event archives (lazy) ─────────────────────────────
   data.json used to carry every event of every solution — 110 KB, 59% of the
   payload — while the UI showed four of them in the activity feed and never
   listed the rest. The recent ones the feed needs stay inline; the full history
   of a solution now lives in KV at events/<id>.json and is fetched on demand
   (only when data.eventsFiles says the pipeline published them). */
const eventArchive = new Map();   // solutionId -> {events, milestones, weeklyHistory}

async function fetchEventArchive(solutionId) {
  if (eventArchive.has(solutionId)) return eventArchive.get(solutionId);
  try {
    const res = await fetch(`events/${encodeURIComponent(solutionId)}.json`, { headers: { accept: 'application/json' } });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const json = await res.json();
    // KV used to publish a bare array; an archive cached before this change still renders.
    const arc = Array.isArray(json)
      ? { events: json, milestones: [], weeklyHistory: [] }
      : { events: json.events || [], milestones: json.milestones || [], weeklyHistory: json.weeklyHistory || [] };
    eventArchive.set(solutionId, arc);
    return arc;
  } catch (err) {
    console.warn('event archive unavailable:', solutionId, err.message);
    return null;   // not cached, so the next click retries
  }
}

function archiveEventRow(ev, names) {
  const title = getLangText(ev.text, '') || (ev.text && ev.text.en ? sanitizeText(ev.text.en) : '');
  if (!title) return '';
  const when = ev.date ? formatTime(ev.date) : '';
  const attN = (ev.attestations || []).length;
  const inner = `
    <span class="lc-event-date">${esc(when)}</span>
    ${typeBadge(ev.type || 'reporting')}
    ${signalChip(ev)}
    ${ev.tier === 'context' ? `<span class="lc-tier-chip">${esc(t('contextBadge'))}</span>` : ''}
    ${ev.link ? `<a href="${esc(ev.link)}" target="_blank" rel="noopener" class="lc-event-title">${esc(title)}</a>` : `<span class="lc-event-title">${esc(title)}</span>`}
    ${attN ? `<span class="lc-attestations" title="${esc(t('attestedBy'))}">+${attN}</span>` : ''}
    ${alsoInChip(ev, names || trackerNames())}
    <span class="lc-source">${esc(ev.source || '')}</span>
  `;
  return `<div class="lc-event-item">${inner}</div>`;
}

/* The site's own trackers, named in the language the reader is reading in. Cross-listing is
   expressed by id in the payload and by name on the screen, so this is the only translation it needs. */
function trackerNames() {
  const names = {};
  (data.solutions || []).forEach(s => { if (s && s.id) names[s.id] = getLangText(s.name, ''); });
  return names;
}

/* A development another facet also reads. The chip says where else it can be read; it does not say
   the development belongs to two trackers, because it does not: the row is counted once, here. */
function alsoInChip(ev, names) {
  const ids = (ev.also_in || []).filter(id => id && id !== ev.solutionId && names[id]);
  if (!ids.length) return '';
  return ids.map(id => `<span class="lc-also" title="${esc(t('alsoInTip'))}">⧉ ${esc(names[id])}</span>`).join('');
}

/* The other side of the same fact, above the list it describes: which of these rows another facet
   reads too, and how many. Named with a count because a reader deciding what to open next wants the
   number, and because a bare list of names looks like a recommendation. */
function archiveSharedLine(solution, names) {
  const shared = (solution.sharedWith || []).filter(x => x && x.id && x.id !== solution.id && names[x.id]);
  if (!shared.length) return '';
  return `<div class="lc-archive-shared">${esc(t('alsoInHeading'))}: ` +
    shared.map(x => `${esc(names[x.id])} (<bdi>${Number(x.count) || 0}</bdi>)`).join(' · ') +
    `</div>`;
}

// The archive mixes the initiative's own developments with the news around it; the split
// belongs at the top of the list, not buried in a tooltip. A tracker with no initiative rows
// says so in one sentence rather than showing "0 of 86" and leaving the reader to do the maths.
function archiveTierNote(list) {
  const init = list.filter(ev => ev.tier === 'initiative').length;
  const ctx = list.length - init;
  if (!ctx) return '';
  if (!init) return `<div class="lc-archive-note lc-archive-nosteps">${esc(t('archiveNoSteps'))}</div>`;
  return `<div class="lc-archive-note">${init} ${esc(t('initiativeWord'))} · ${ctx} ${esc(t('contextWord'))}</div>`;
}

// A day can carry most of a tracker's archive: on 2026-12-01 the annexation tracker published 76
// of its 86 rows, and a reader scrolling that list has no idea where one day ends. A header is
// inserted only where a day is actually busy, so a normal archive is not interrupted.
const ARCHIVE_DAY_SPLIT = 8;

function archiveDayHeader(dateKey, n) {
  if (!dateKey) return '';
  // A day header names a day, so it is never relative: formatTime would print "23 hours ago" here.
  const d = parseDate(dateKey + 'T00:00:00Z');
  return '<div class="lc-archive-day">' + esc(d ? formatDate(d) : dateKey) +
         ' · <bdi>' + n + '</bdi> ' + esc(t('archiveDayReports')) + '</div>';
}

function archiveRows(solution, list, names) {
  const out = [];
  let i = 0;
  while (i < list.length) {
    const key = (list[i].date || '').slice(0, 10);
    let j = i;
    while (j < list.length && (list[j].date || '').slice(0, 10) === key) j++;
    if (j - i >= ARCHIVE_DAY_SPLIT) out.push(archiveDayHeader(key, j - i));
    for (let k = i; k < j; k++) out.push(archiveEventRow({ ...list[k], solutionId: solution.id }, names));
    i = j;
  }
  return out;
}

// The three archive layers are different depths and used to look identical: the reports cover the
// pipeline's window (8 days today), the milestones a few weeks, the weekly review as far back as the
// site has been running. A reader shown "87 developments" reads that as the subject's whole life, so
// the report list says how far it reaches.
// When the published file holds fewer rows than the tracker has, the page says so: an archive
// that quietly stops at 200 rows reads as "this subject happened 200 times".
function archiveShownLine(arc) {
  const total = Number(arc && arc.total) || 0, shown = Number(arc && arc.shown) || ((arc && arc.events) || []).length;
  if (!total || total <= shown) return '';
  const line = t('archiveShowing') || '';
  return line ? `<div class="lc-archive-span">${esc(line.replace('{shown}', shown).replace('{total}', total))}</div>` : '';
}

function archiveSpanLine(list) {
  const days = [...new Set(list.map(ev => (ev.date || '').slice(0, 10)).filter(Boolean))].sort();
  if (days.length < 2) return '';
  const from = parseDate(days[0] + 'T00:00:00Z'), to = parseDate(days[days.length - 1] + 'T00:00:00Z');
  if (!from || !to) return '';
  const range = `${formatDate(from)} – ${formatDate(to)}`;
  return `<div class="lc-archive-span">${esc((t('archiveSpan') || '{range}').replace('{range}', range))}</div>`;
}

// The archive used to be only a list of reports. The pipeline keeps a milestone timeline
// and a weekly review per solution — they used to stay in its own memory, in English, and
// were never published — so now they arrive with the archive and give the list a spine.
function archiveTimeline(arc) {
  const rows = (when, text, cls) =>
    `<li class="lc-tl-item ${cls}">` +
    (when ? `<span class="lc-tl-date">${esc(when)}</span>` : '') +
    `<p class="lc-tl-text">${esc(text)}</p></li>`;
  let html = '';
  const ms = (arc.milestones || []).filter(m => getLangText(m, ''));
  if (ms.length) {
    html += `<h4 class="lc-tl-head">${esc(t('timelineHeading'))}</h4><ul class="lc-timeline">` +
      ms.slice(0, 8).map(m =>
        rows(m.date ? formatTime(m.date) : '', getLangText(m, ''), 'lc-tl-milestone')).join('') +
      `</ul>`;
  }
  const weeks = (arc.weeklyHistory || []).filter(h => getLangText(h, ''));
  if (weeks.length) {
    html += `<h4 class="lc-tl-head">${esc(t('weeklyReview'))}</h4><ul class="lc-timeline">` +
      weeks.slice(0, 3).map(h =>
        rows(h.date ? formatTime(h.date) : (h.week || ''), getLangText(h, ''), 'lc-tl-week')).join('') +
      `</ul>`;
  }
  return html;
}

function archiveHtml(solution, arc) {
  const list = arc.events || [];
  const names = trackerNames();
  return archiveTimeline(arc) + archiveTierNote(list) + archiveSpanLine(list) + archiveShownLine(arc) +
    archiveSharedLine(solution, names) + archiveRows(solution, list, names).join('');
}

function buildArchiveLayer(solution) {
  const total = solution.eventCount != null ? solution.eventCount : (solution.events || []).length;
  if (!(data && data.eventsFiles) || total <= 0) return null;

  const layer = document.createElement('div');
  layer.className = 'lc-layer lc-layer-archive';

  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'lc-layer-title collapsible-toggle';
  btn.textContent = `\ud83d\udcc2 ${t('allEvents')} (${total})`;

  const body = document.createElement('div');
  body.className = 'collapsible-body';
  body.innerHTML = `<div class="lc-archive-note" role="status">${esc(t('loadingArchive'))}</div>`;

  let loaded = eventArchive.get(solution.id);
  if (loaded) body.innerHTML = archiveHtml(solution, loaded);

  btn.addEventListener('click', async () => {
    if (body.dataset.loaded) return;
    const arc = await fetchEventArchive(solution.id);
    if (!arc) {
      body.innerHTML = `<div class="lc-archive-note">${esc(t('archiveError'))}</div>`;
      return;
    }
    body.dataset.loaded = '1';
    body.innerHTML = archiveHtml(solution, arc);
  });

  layer.append(btn, body);
  return layer;
}

/* ── Solution Cards (Concept J — Layered Narrative) ──── */
function createSolutionCard(solution) {
  const card = document.createElement('div');

  // Check if narrative exists (new schema)
  const hasNarrative = solution.narrative && solution.narrative.longTerm;

  if (hasNarrative) {
    card.className = `layered-card ${solution.direction}`;
    card.appendChild(buildLayeredCard(solution));
  } else {
    // Fallback: old schema
    card.className = `solution-card ${solution.direction}`;
    card.appendChild(createLegacyCardTop(solution));
    const path = buildPeacePath(solution);
    if (path) card.appendChild(path);
    const events = buildLegacyEvents(solution);
    if (events) {
      const toggle = document.createElement('button');
      toggle.type = 'button';
      toggle.className = 'lc-layer-title collapsible-toggle';
      toggle.textContent = `⚡ ${t('events')}`;
      card.appendChild(toggle);
      card.appendChild(events);
    }
  }

  // Stakeholders
  if (solution.stakeholders && solution.stakeholders.length) {
    card.appendChild(buildStakeholders(solution.stakeholders));
  }

  return card;
}

function buildLayeredCard(solution) {
  const wrapper = document.createElement('div');
  wrapper.className = 'lc-wrapper';

  // Header
  const header = document.createElement('div');
  header.className = 'lc-header';
  const kv = solution.keyMetric || {};
  const n = solution.narrative || {};
  const freshEvents = (solution.events || []).length;
  const hasFreshEvents = freshEvents > 0;
  const archivedItems = (n.keyEvents || []).length + (n.keyOpinions || []).length;
  // What the number in the header means. The pipeline now separates developments of the
  // initiative itself from the war/politics around it, and the old raw row count was being
  // read as progress: "63 events" for one tracker and "7" for another measured how much
  // their feeds publish. When a tracker has only context, say so instead of implying progress.
  const totalEvents = solution.eventCount != null ? solution.eventCount : freshEvents;
  const initiativeEvents = solution.initiativeCount;
  let countDisplay, countLabel;
  if (initiativeEvents != null && initiativeEvents > 0) {
    countDisplay = String(initiativeEvents);
    countLabel = t('initiativeUpdates');
  } else if (initiativeEvents != null && totalEvents > 0) {
    countDisplay = String(totalEvents);
    countLabel = t('contextOnly');
  } else if (totalEvents > 0) {
    // A payload published before tiers existed: the count is honest but unlabelled, so
    // keep the pipeline's own word for it rather than implying these are context rows.
    countDisplay = String(totalEvents);
    countLabel = getLangText(kv.label, kv.label || '');
  } else if (archivedItems) {
    countDisplay = `${archivedItems} ${t('archived')}`;
    countLabel = getLangText(kv.label, kv.label || '');
  } else {
    countDisplay = kv.value || '—';
    countLabel = getLangText(kv.label, kv.label || '');
  }
  const solutionName = getLangText(solution.name) || (typeof solution.name === 'object' && solution.name.en ? sanitizeText(solution.name.en) : '');
  const dirLabel = getDirectionLabel(solution.direction);
  /* The card is a summary; its history is a page (/s/<id>, served by functions/s/[id].js).
     Linking the name is what makes that page reachable by a crawler and by a reader who
     wants the whole timeline instead of clicking open a panel. */
  header.innerHTML = `
    <span class="lc-icon">${esc(solution.icon)}</span>
    <h3 class="lc-name"><a href="/s/${esc(solution.id)}" title="${esc(t('historyPageTitle').replace('{name}', solutionName))}">${esc(solutionName)}</a></h3>
    <span class="lc-metric">${esc(countDisplay)} <small>${esc(countLabel)}</small></span>
    <span class="lc-direction ${solution.direction}">${esc(dirLabel)}</span>
  `;
  wrapper.appendChild(header);

  const evidence = buildSourceMix(solution);
  if (evidence) wrapper.appendChild(evidence);

  // Progress track
  const path = buildPeacePath(solution);
  if (path) wrapper.appendChild(path);

  // Shifts badges
  if (n.shifts && n.shifts.length) {
    const shiftsDiv = document.createElement('div');
    shiftsDiv.className = 'lc-shifts';
    n.shifts.slice(0, 3).forEach(s => {
      // A phase shift carries structured fields now. Its `desc` is a pipeline log line
      // ("Phase changed: X to Y") that used to be machine-translated into the Hebrew and
      // Arabic editorial text, and it contradicted the direction chip next to it. The
      // progress track under the header already shows where the phase is, so the badge
      // only has to say which way it moved.
      let text;
      if (s.type === 'phase') {
        text = t(s.direction === 'positive' ? 'phaseForward' : 'phaseBackward');
      } else {
        const desc = getLangText(s.desc, '');
        if (!desc) return; // Skip shifts with no translation for current language
        text = `${t('shiftDetected')}: ${desc}`;
      }
      const badge = document.createElement('span');
      badge.className = `lc-shift-badge ${s.direction}`;
      badge.textContent = text;
      shiftsDiv.appendChild(badge);
    });
    wrapper.appendChild(shiftsDiv);
  }

  // Long-term Arc layer
  let longTerm = getLangText(n.longTerm, '');
  // For archived solutions, fall back to English
  if (!longTerm && !hasFreshEvents) {
    longTerm = typeof n.longTerm === 'string' ? n.longTerm : (n.longTerm.en || '');
  }
  if (longTerm) {
    const layer = document.createElement('div');
    layer.className = 'lc-layer lc-layer-context';
    layer.innerHTML = `
      <div class="lc-layer-title">📖 ${t('longTerm')}</div>
      <div class="lc-layer-text">${esc(longTerm)}</div>
    `;
    wrapper.appendChild(layer);
  }

  // Weekly AI Narrative layer (always visible)
  let weekly = getLangText(n.weeklyHighlight, '');
  // For archived solutions, fall back to English for weekly highlight
  if (!weekly && !hasFreshEvents) {
    weekly = typeof n.weeklyHighlight === 'string' ? n.weeklyHighlight : (n.weeklyHighlight.en || '');
  }
  if (weekly) {
    const layer = document.createElement('div');
    layer.className = 'lc-layer lc-layer-signals';
    layer.innerHTML = `
      <div class="lc-layer-title">📝 ${t('weeklyHighlight')}</div>
      <div class="lc-layer-text">${esc(weekly)}</div>
    `;
    wrapper.appendChild(layer);
  }

  // This Week's Signals layer (collapsible)
  // Show keyEvents from narrative if no fresh events, or both if fresh events exist
  if (n.keyEvents && n.keyEvents.length) {
    const layer = document.createElement('div');
    layer.className = 'lc-layer lc-layer-signals';
    const title = document.createElement('button');
    title.type = 'button';
    title.className = 'lc-layer-title collapsible-toggle';
    // If no fresh events, label as "recent items" (archived from last daily)
    if (!hasFreshEvents) {
      title.textContent = `⚡ ${t('recentItems')} ${t('archived')}`;
    } else {
      title.textContent = `⚡ ${t('signalsHeading')}`;
    }
    layer.appendChild(title);

    const body = document.createElement('div');
    body.className = 'collapsible-body';

    n.keyEvents.forEach(ev => {
      // For archived items (no fresh events), fall back to English to avoid empty cards
      let evTitle = getLangText(ev.title, '');
      if (!evTitle && !hasFreshEvents) {
        evTitle = typeof ev.title === 'string' ? ev.title : (ev.title.en || '');
      }
      if (!evTitle) return; // Skip events with no translation
      const attCount = ev.attestations ? ev.attestations.length : 0;
      body.innerHTML += `
        <div class="lc-event-item">
          ${typeBadge(ev.type)}
          ${signalChip(ev)}
          ${ev.link ? `<a href="${esc(ev.link)}" target="_blank" rel="noopener" class="lc-event-title">${esc(evTitle)}</a>` : `<span class="lc-event-title">${esc(evTitle)}</span>`}
          <span class="lc-source">${esc(ev.source)}</span>
          ${attCount ? `<span class="lc-attestations" title="${t('attestations')}">${attCount} ${t('sources')}</span>` : ''}
          ${ev.cross_attestation_bonus ? `<span class="lc-cross-attest" title="${t('crossAttestation')}">✦</span>` : ''}
        </div>
      `;
    });
    // Only append layer if it has at least one event
    if (body.innerHTML.trim()) {
      layer.appendChild(body);
      wrapper.appendChild(layer);
    }
  }

  // Key Perspectives layer (collapsible)
  if (n.keyOpinions && n.keyOpinions.length) {
    const layer = document.createElement('div');
    layer.className = 'lc-layer lc-layer-opinions';
    const title = document.createElement('button');
    title.type = 'button';
    title.className = 'lc-layer-title collapsible-toggle';
    title.textContent = `💭 ${t('opinions')}`;
    layer.appendChild(title);

    const body = document.createElement('div');
    body.className = 'collapsible-body';
    n.keyOpinions.forEach(ev => {
      const quote = getLangText(ev.quote, '');
      if (!quote) return; // Skip opinions with no translation
      body.innerHTML += `
        <div class="lc-event-item">
          ${typeBadge('opinion')}
          ${signalChip(ev)}
          ${ev.link ? `<a href="${esc(ev.link)}" target="_blank" rel="noopener" class="lc-event-title">“${esc(quote)}”</a>` : `<span class="lc-event-title">“${esc(quote)}”</span>`}
          <span class="lc-source">${esc(ev.source)}</span>
        </div>
      `;
    });
    // Only append layer if it has at least one opinion
    if (body.innerHTML.trim()) {
      layer.appendChild(body);
      wrapper.appendChild(layer);
    }
  }

  // Full event history, fetched from KV on first open.
  const archive = buildArchiveLayer(solution);
  if (archive) wrapper.appendChild(archive);

  return wrapper;
}

function createLegacyCardTop(solution) {
  const top = document.createElement('div');
  top.className = 'card-top';
  const kv = solution.keyMetric || {};
  const n = solution.narrative || {};
  const eventsCount = (solution.events || []).length;
  const archivedItems = (n.keyEvents || []).length + (n.keyOpinions || []).length;
  let valHtml = eventsCount ? `${eventsCount}` : (archivedItems ? `${archivedItems} ${t('archived')}` : `${kv.value || '—'}`);
  if (kv.total && !eventsCount && !archivedItems) valHtml += ` / ${kv.total}`;
  const solutionName = getLangText(solution.name) || (typeof solution.name === 'object' && solution.name.en ? sanitizeText(solution.name.en) : '');
  const dirLabel = getDirectionLabel(solution.direction);
  top.innerHTML = `
    <span class="card-icon">${esc(solution.icon)}</span>
    <h3 class="card-name">${esc(solutionName)}</h3>
    <span class="card-metric"><span class="card-metric-value">${esc(valHtml)}</span><span class="card-metric-label">${esc(getLangText(kv.label, kv.label || ''))}</span></span>
    <span class="card-direction ${solution.direction}">${esc(dirLabel)}</span>
  `;
  return top;
}

function buildLegacyEvents(solution) {
  const events = (solution.events || []).slice().sort((a, b) => {
    const da = parseDate(a.date) || new Date(0);
    const db = parseDate(b.date) || new Date(0);
    return db - da;
  });

  if (!events.length) return null;
  const evDiv = document.createElement('div');
  evDiv.className = 'card-events collapsible-body';
  const SENTIMENT_KEYS = { positive: 'sentimentPositive', neutral: 'sentimentNeutral', negative: 'sentimentNegative' };

  events.forEach(ev => {
    const text = getLangText(ev.text);
    if (!text) return; // Skip events with no translation for current language
    const src = ev.source ? ` <span class="card-event-source">(${esc(ev.source)})</span>` : '';
    const sentKey = ev.sentiment ? (SENTIMENT_KEYS[ev.sentiment] || ev.sentiment) : '';
    const sentLabel = sentKey ? t(sentKey) : '';
    const item = document.createElement('div');
    item.className = 'card-event';
    item.innerHTML = `
      <span class="card-event-dot sentiment-${ev.sentiment || 'neutral'}"></span>
      ${sentLabel ? `<span class="card-event-sentiment sentiment-${ev.sentiment}">${sentLabel}</span>` : ''}
      <span class="card-event-time">${formatTime(ev.date)}</span>
      ${ev.link ? `<a href="${esc(ev.link)}" target="_blank" rel="noopener" class="card-event-text">${esc(text)}</a>` : `<span class="card-event-text">${esc(text)}</span>`}
      ${src}
    `;
    evDiv.appendChild(item);
  });
  return evDiv;
}

function buildStakeholders(stakeholders) {
  const div = document.createElement('div');
  div.className = 'card-players';
  const title = document.createElement('div');
  title.className = 'card-players-title';
  title.textContent = t('keyPlayers');
  div.appendChild(title);

  const row = document.createElement('div');
  row.className = 'card-players-row';
  stakeholders.forEach((p, i) => {
    if (i > 0) {
      const sep = document.createElement('span');
      sep.className = 'card-players-sep';
      sep.textContent = ',';
      row.appendChild(sep);
    }
    const chip = document.createElement('span');
    chip.className = 'card-player-chip';
    if (p.contact) {
      const link = document.createElement('a');
      link.className = 'card-player-link';
      link.href = p.contact;
      link.target = '_blank';
      link.rel = 'noopener';
      link.textContent = p.name;
      link.title = `${p.name} — ${p.role}`;
      chip.appendChild(link);
    } else {
      chip.textContent = p.name;
      chip.title = `${p.name} — ${p.role}`;
    }
    if (p.email) {
      const em = document.createElement('a');
      em.className = 'card-player-email';
      em.href = `mailto:${p.email}`;
      em.textContent = '✉';
      em.title = `Email: ${p.email}`;
      chip.appendChild(em);
    }
    row.appendChild(chip);
  });
  div.appendChild(row);
  return div;
}

/* ── Quiet tracks (dormant solutions) ──────────────────
   The pipeline keeps solutions that had no events in the current window inside
   `data.solutions` — their narrative is the long-term archive — but drops them
   from `activeSolutions`. The grid filters on `activeSolutions`, so until now
   those solutions were paid for in the payload (2 of them cost 14.9 KB, 9.7% of
   it) and never shown anywhere. They now get one collapsed row each. */
function lastActivityDate(solution) {
  const n = solution.narrative || {};
  const dates = [];
  (solution.events || []).forEach(e => dates.push(e.date));
  (n.keyEvents || []).forEach(e => dates.push(e.date));
  (n.keyOpinions || []).forEach(e => dates.push(e.date));
  (n.shifts || []).forEach(s => dates.push(s.date));
  return dates.map(parseDate).filter(Boolean).sort((a, b) => b - a)[0] || null;
}

// Quiet tracks are by definition older than the relative-time window, so show a
// plain localized date rather than "47d ago".
function formatDate(date) {
  const loc = currentLang === 'he' ? 'he-IL' : currentLang === 'ar' ? 'ar' : 'en-US';
  try { return date.toLocaleDateString(loc, { month: 'short', day: 'numeric' }); }
  catch (e) { return date.toISOString().slice(0, 10); }
}

function dormantHasArchive(solution) {
  const n = solution.narrative || {};
  if ((n.keyEvents || []).length || (n.keyOpinions || []).length) return true;
  if (getLangText(n.longTerm, '')) return true;
  return !!(n.longTerm && typeof n.longTerm === 'object' && n.longTerm.en);
}

function createDormantRow(solution) {
  const wrap = document.createElement('div');
  wrap.className = `dormant-row ${solution.direction || 'unknown'}`;

  const toggle = document.createElement('button');
  toggle.type = 'button';
  toggle.className = 'dormant-toggle collapsible-toggle';

  const icon = document.createElement('span');
  icon.className = 'dormant-icon';
  icon.setAttribute('aria-hidden', 'true');
  icon.textContent = solution.icon || '\ud83d\udd4a';

  const name = document.createElement('span');
  name.className = 'dormant-name';
  name.textContent = getLangText(solution.name, '') ||
    (solution.name && solution.name.en ? sanitizeText(solution.name.en) : '');

  const status = document.createElement('span');
  status.className = 'dormant-status';
  status.textContent = t('noNewDevelopments');

  const last = document.createElement('span');
  last.className = 'dormant-last';
  const when = lastActivityDate(solution);
  if (when) last.textContent = `${t('lastActivity')} ${formatDate(when)}`;

  toggle.append(icon, name, status, last);

  // Reusing the full card keeps the archive readable once opened (long-term arc,
  // weekly highlight, key events) instead of duplicating that markup here.
  const panel = document.createElement('div');
  panel.className = 'collapsible-body dormant-panel';
  panel.appendChild(buildLayeredCard(solution));

  wrap.append(toggle, panel);
  return wrap;
}

function renderQuietTracks(data, activeIds) {
  const section = document.getElementById('quietTracks');
  const header = document.getElementById('quietTracksHeader');
  const list = document.getElementById('quietTracksList');
  if (!section || !header || !list) return;
  list.innerHTML = '';

  const quiet = (data.solutions || [])
    .filter(s => !activeIds.includes(s.id) && !(s.events || []).length)
    .filter(dormantHasArchive)
    .sort((a, b) => (lastActivityDate(b) || 0) - (lastActivityDate(a) || 0));

  if (!quiet.length) {
    section.hidden = true;
    return;
  }
  section.hidden = false;
  header.textContent = `${t('quietTracks')} (${quiet.length})`;
  quiet.forEach(s => list.appendChild(createDormantRow(s)));
}

/* ── Render All ──────────────────────────────────────── */
function renderAll(data) {
  renderMomentum(data.overallMomentum);
  renderClassificationWarning(data.aiHealth);
  renderFreshness();

  if (data.lastUpdated) {
    const ts = document.getElementById('lastUpdated');
    ts.textContent = `${t('lastUpdated')} ${formatTime(data.lastUpdated)}`;
  }

  const vt = document.getElementById('versionTag');
  if (vt) {
    // The pipeline version carries a per-release description after the semver
    // ("3.17.0-a-feed-a-filter-…" — 53 characters of it landed in the footer).
    // The display shows the version; the tooltip keeps the full string, because
    // the description is what an operator reads when a run behaves oddly.
    if (data.aiVersion) {
      const full = String(data.aiVersion);
      vt.textContent = `${APP_VERSION} AI ${full.split('-')[0]}`;
      vt.title = `${APP_VERSION} · AI ${full}`;
    } else {
      vt.textContent = APP_VERSION;
      vt.title = APP_VERSION;
    }
  }

  // The footer claims a source count — keep it honest with what the pipeline
  // actually read (it used to be a hardcoded 75 in the HTML).
  const fc = document.getElementById('feedCount');
  if (fc && data.feedCount) fc.textContent = data.feedCount;

  buildActivityFeed();
  refreshSearchIfActive();

  const grid = document.getElementById('solutionsGrid');
  if (grid) grid.innerHTML = '';
  if (grid) grid.setAttribute('aria-busy', 'false');
  const activeIds = data.activeSolutions || data.solutions.map(s => s.id);

  // Helper: check if a solution has any displayable content
  function hasContent(sol) {
    if ((sol.events || []).length > 0) return true;
    const n = sol.narrative || {};
    if ((n.keyEvents || []).length > 0) return true;
    if ((n.keyOpinions || []).length > 0) return true;
    const lt = getLangText(n.longTerm, '');
    if (lt) return true;
    const wh = getLangText(n.weeklyHighlight, '');
    if (wh) return true;
    return false;
  }

  (data.solutions || [])
    .filter(solution => activeIds.includes(solution.id) && hasContent(solution))
    .sort((a, b) => {
      // Biggest movement first, judged by the levels rather than by a sum of numbers.
      // The old sort added up signal_score of the narrative's key events, which rewarded
      // volume: a tracker with many middling rows beat one with a single signed agreement.
      // signalCounts comes from the whole archive, so one major outweighs any number of
      // minor reports; initiativeCount is the last tiebreak.
      const impact = (s) => {
        const c = s.signalCounts;
        if (c && Number.isFinite(c.major)) {
          return c.major * 1000 + (c.notable || 0) * 100 + (c.minor || 0) * 10 + (s.initiativeCount || 0);
        }
        // Older payload without levels: fall back to the previous behaviour.
        return (s.narrative?.keyEvents || []).reduce((sum, e) => sum + (e.effective_signal || e.signal_score || 0), 0)
          || parseInt(s.keyMetric?.value || 0);
      };
      return impact(b) - impact(a);
    })
    .slice(0, 8)
    .forEach(solution => {
      const card = createSolutionCard(solution);
      if (grid) grid.appendChild(card);
    });

  renderQuietTracks(data, activeIds);

  // Re-init collapsible toggles after DOM rebuild
  initCollapsibles();
}

/* ── Language Switcher ───────────────────────────────── */
function initLanguageSwitcher() {
  const container = document.getElementById('langSwitcher');
  if (!container) return;

  // Whatever the payload publishes and the words cover — no more, no fewer. An English-only site
  // gets one button, and it is not the Hebrew one.
  const langs = availableLanguages().map((code) => ({
    code,
    label: LANGUAGE_LABELS[code] || code,
    dir: RTL_LANGS.has(code) ? 'rtl' : 'ltr',
  }));

  container.innerHTML = '';
  langs.forEach(l => {
    const btn = document.createElement('button');
    btn.className = 'lang-btn';
    btn.dataset.lang = l.code;
    btn.textContent = l.label;
    btn.title = `${l.label} (${l.dir})`;
    btn.addEventListener('click', () => applyLanguage(l.code));
    container.appendChild(btn);
  });
}

/* ── Info Modal ──────────────────────────────────────── */
function renderInfoModal() {
  const content = document.getElementById('modalContent');
  content.innerHTML = `
    <h2>${t('infoTitle')}</h2>

    <h3>${t('infoDataCollection')}</h3>
    <p>${t('infoDataCollectionText')}</p>

    <h3>${t('infoAI')}</h3>
    <p>${t('infoAIText')}</p>
    <ul>
      <li>${t('infoClassifies')}</li>
      <li>${t('infoType')}</li>
      <li>${t('infoSignal')}</li>
      <li>${t('infoSourceWeight')}</li>
    </ul>
    <p>${t('infoEffectiveSignal')}</p>

    <h3>${t('infoClustering')}</h3>
    <p>${t('infoClusteringText')}</p>

    <h3>${t('infoNarrative')}</h3>
    <p>${t('infoNarrativeText')}</p>
    <ul>
      <li>${t('infoNarrativeLongTerm')}</li>
      <li>${t('infoNarrativeWeekly')}</li>
      <li>${t('infoNarrativeOpinions')}</li>
    </ul>

    <h3>${t('infoMultilingual')}</h3>
    <p>${t('infoMultilingualText')}</p>

    <h3>${t('infoLimitations')}</h3>
    <ul>
      <li>${t('infoLimit1')}</li>
      <li>${t('infoLimit2')}</li>
      <li>${t('infoLimit3')}</li>
    </ul>
  `;
}

/* ── Modal open/close with focus management ───────────── */
let modalTriggerEl = null;

function openModal() {
  const overlay = document.getElementById('modalOverlay');
  modalTriggerEl = document.activeElement;
  overlay.classList.add('active');
  document.getElementById('modalClose')?.focus();
}

function closeModal() {
  const overlay = document.getElementById('modalOverlay');
  if (!overlay.classList.contains('active')) return;
  overlay.classList.remove('active');
  if (modalTriggerEl && typeof modalTriggerEl.focus === 'function') modalTriggerEl.focus();
  modalTriggerEl = null;
}

document.getElementById('infoBtn')?.addEventListener('click', (e) => {
  e.preventDefault();
  renderInfoModal();
  openModal();
});

function renderLegalModal(titleKey, bodyKey) {
  const content = document.getElementById('modalContent');
  content.innerHTML = `
    <h2>${esc(t(titleKey))}</h2>
    <p>${esc(t(bodyKey))}</p>
  `;
  openModal();
}

// Footer legal links
for (const [id, titleKey, bodyKey] of [
  ['privacyLink', 'privacyPolicy', 'privacyPolicyBody'],
  ['termsLink', 'termsService', 'termsServiceBody'],
  ['accessibilityLink', 'accessibility', 'accessibilityBody'],
]) {
  document.getElementById(id)?.addEventListener('click', (e) => {
    e.preventDefault();
    renderLegalModal(titleKey, bodyKey);
  });
}

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') closeModal();
});

document.getElementById('modalClose')?.addEventListener('click', closeModal);

document.getElementById('modalOverlay')?.addEventListener('click', (e) => {
  if (e.target === e.currentTarget) {
    document.getElementById('modalOverlay').classList.remove('active');
  }
});

/* ── Theme Toggle ────────────────────────────────────── */
let currentTheme = localStorage.getItem('theme') || 'dark';

function applyTheme(theme) {
  currentTheme = theme;
  document.documentElement.setAttribute('data-theme', theme);
  localStorage.setItem('theme', theme);
  const btn = document.getElementById('themeToggle');
  if (btn) {
    btn.textContent = theme === 'dark' ? '☀️' : '🌙';
    btn.title = theme === 'dark' ? t('lightMode') : t('darkMode');
  }
}

/* ── Collapsible Sections ──────────────────────────── */
function initCollapsibles() {
  document.querySelectorAll('.collapsible-toggle').forEach(toggle => {
    const findBody = () => {
      const isBody = (el) => !!el && el.classList.contains('collapsible-body');
      let next = toggle.nextElementSibling;
      if (isBody(next)) return next;
      const parent = toggle.parentElement;
      if (parent) {
        for (const child of parent.children) {
          if (child === toggle) {
            next = child.nextElementSibling;
            break;
          }
        }
      }
      if (isBody(next)) return next;
      // A label can be wrapped (e.g. <h2 class="section-heading"><button></h2>) to
      // give the page heading structure — then the panel is a sibling of the
      // wrapper, not of the button.
      let up = toggle.parentElement;
      for (let depth = 0; up && depth < 3; depth++, up = up.parentElement) {
        if (isBody(up.nextElementSibling)) return up.nextElementSibling;
      }
      return null;
    };
    const body = findBody();
    // Every disclosure needs a name, an owned panel and a state — previously
    // these were plain <div>s with an onclick, so keyboard and screen-reader
    // users could not open a single layer on the page.
    if (body) {
      if (!body.id) body.id = `panel-${(++initCollapsibles._n || (initCollapsibles._n = 1))}`;
      toggle.setAttribute('aria-controls', body.id);
      toggle.setAttribute('aria-expanded', String(body.classList.contains('open')));
    }
    if (toggle.tagName !== 'BUTTON') {
      if (!toggle.hasAttribute('tabindex')) toggle.tabIndex = 0;
      if (!toggle.hasAttribute('role')) toggle.setAttribute('role', 'button');
    }
    const flip = () => {
      const target = findBody();
      if (!target) return;
      const isOpen = target.classList.contains('open');
      target.classList.toggle('open', !isOpen);
      toggle.classList.toggle('open', !isOpen);
      toggle.setAttribute('aria-expanded', String(!isOpen));
    };
    // onclick (not addEventListener) so re-renders replace instead of stack handlers
    toggle.onclick = flip;
    // A <div role="button"> gets no Enter/Space behaviour for free — the
    // section headers are still divs, so wire the keys explicitly.
    if (toggle.tagName !== 'BUTTON') {
      toggle.onkeydown = (e) => {
        if (e.key === 'Enter' || e.key === ' ' || e.key === 'Spacebar') {
          e.preventDefault();
          flip();
        }
      };
    }
  });
}
initCollapsibles._n = 0;

/* ── Boot ────────────────────────────────────────────── */
(async function boot() {
  await loadTranslations();
  applyTheme(currentTheme);
  initLanguageSwitcher();
  applyLanguage(detectLanguage());
  initSearch();
  const themeToggle = document.getElementById('themeToggle');
  if (themeToggle) {
    themeToggle.addEventListener('click', () => {
      applyTheme(currentTheme === 'dark' ? 'light' : 'dark');
    });
  }
  loadData();
})();

// Auto-refresh — re-fetch every 15 min; re-render only if data actually changed.
// The freshness line is re-evaluated even when the payload did not change: that is
// exactly the case where it can have become true.
setInterval(async () => {
  if (!data) return;
  try {
    const res = await fetch('./data.json', { cache: 'no-store' });
    if (res.ok) {
      const fresh = await res.json();
      dataServedFrom = servedFromHeader(res);
      if (fresh.lastUpdated !== data.lastUpdated) {
        data = fresh;
        applySiteMeta();
        renderAll(fresh);
      } else {
        renderFreshness();
      }
    }
    fetch('./health.json', { cache: 'no-store' })
      .then(r => (r.ok ? r.json() : null))
      .then(h => { if (h) { health = h; renderFreshness(); } })
      .catch(() => {});
  } catch (e) { /* keep current data on failure */ }
}, 15 * 60 * 1000);