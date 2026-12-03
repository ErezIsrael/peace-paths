"""Build the papertrail engine tree out of this repository.

Why a script and not a folder copy: the seam between the engine and this deployment has to be
reproducible and reviewable. Anything that leaves with the engine is listed here, anything that
stays is listed with a reason, and the handful of files that leave *changed* (the HTML shell becomes
a template) are transformed here, so a reader can see exactly what was genericised rather than
trusting a memory.

    python tools/papertrail-export.py --dest ../papertrail [--fixtures real]

What the engine takes: the pipeline, the front door, the Cloudflare Functions, the checkers, the
example config files (which are tested, not documentation), the local dev server, the contract and
the invariants.

What stays here: this site's frontend brand, its corpus fixtures, its diary (the audit log), its
deployment helpers, and anything naming this deployment.
"""
import argparse
import io
import json
import os
import shutil
import stat
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
CR, NL = chr(13), chr(10)

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

# ── what leaves, verbatim
ENGINE_FILES = [
    ".env.example", ".gitignore", "LICENSE",
    "ai-analyze-prod.py", "pt.py",
    "categories.example.json", "prompts.example.json", "rss-feeds.example.json",
    "site.example.json", "source-profiles.example.json", "stakeholders.example.json",
    "taxonomy.example.json", "vocabulary.example.json", "wrangler.example.toml",
    "CONFIG.md",
]
# the local dev server: pt serve runs it, and it is generic (it reads PP_DATA_FILE
# and PT_AI_SERVER rather than any address of mine)
ENGINE_LOOSE = ["test/dev-serve.py"]
ENGINE_DIRS = ["functions", "tools"]           # minus the EXCLUDE entries below
EXCLUDE = {
    ".gitattributes": "generated into the engine tree, never copied from a deployment",
    "tools/papertrail-export.py": "it builds an engine tree out of a deployment repository; inside the engine repository it would have nothing to export",
    "tools/check-export.py": "it measures that tool. An engine checkout has no export tool in it, so the check could only skip — and a check that can only skip is noise in someone else's battery",
    "tools/build-og.py": "draws this site's social card: its brand, its colours, its source count",
    "tools/build-fonts.py": "subsets the fonts this site chose; a site picks its own typefaces",
    "engine/docs/m2-cutover.md": "one deployment's Cloudflare runbook, with its project name in it",
    "admin/index.html": "the admin panel is being rebuilt against the engine (PLAN M6); not shippable",
    "tools/check-admin.py": "it measures that panel: its tab wiring, its settings write path, its "
                            "unit-file surgery. A tree that ships no admin panel has nothing here for it "
                            "to measure, and a check that can only skip is noise in someone else's battery",
    "app/og.png": "this site's social card image",
    "app/index.html": "transformed into a template, see TRANSFORMS",
    "app/404.html": "transformed into a template, see TRANSFORMS",
    "app/translations.json": "two values name this site; genericised in the export",
    "assets": "README art and full TTF sources for this site's typefaces",
    "tests/fixtures": "1 MB of this site's real corpus — headlines, trackers, sources. The engine "
                      "ships no corpus; a site keeps its own fixtures next to its config",
    "start-updates.sh": "systemd unit names for this deployment",
    "stop-updates.sh": "systemd unit names for this deployment",
    "sync-local-config.sh": "copies this deployment's local config between laptop and server",
    "AUDIT-2026-11.md": "this site's diary, not the engine's",
    "PLAN.md": "the engine roadmap moves to the engine repo; this copy tracks this site",
    "AGENTS.md": "instructions for working on this deployment",
    "README.md": "this site's README; the engine's is written for the engine",
}

# ── what leaves changed: the HTML shell becomes a template
BRAND_COMMENT = """    <!-- Brand and social preview tags are the one place this file still carries the site's own
         identity, and deliberately so: a crawler that does not run JavaScript must read the real
         name here, and app.js overwrites it from the payload's `meta` the moment data arrives. When
         the frontend is generated from the engine template, `pt publish` substitutes these tags from
         site.json instead of leaving a placeholder for JavaScript to fix. -->"""
TEMPLATE_COMMENT = """    <!-- Identity lives in site.json. `pt build` substitutes these markers into static HTML before
         a deploy, because a crawler that does not run JavaScript has to read the real name here —
         leaving a placeholder for the browser to fix is how a site starts lying to search engines. -->"""

INDEX_MARKERS = [
    ('<html lang="he" dir="rtl">', '<html lang="{{LANG}}" dir="{{DIR}}">'),
    (BRAND_COMMENT, TEMPLATE_COMMENT),
    ("<title>Peace Paths — נתיבי השלום</title>", "<title>{{SITE_TITLE}}</title>"),
    ('content="מעקב אחרי יוזמות שלום קונקרטיות במזרח התיכון: מה קרה השבוע, לאן הגיעו, ומה הצעד הבא. '
     'Tracking concrete peace initiatives in the Middle East with layered narratives."',
     'content="{{DESCRIPTION}}"'),
    ('<meta property="og:site_name" content="Peace Paths">',
     '<meta property="og:site_name" content="{{SITE_NAME}}">'),
    ('<meta property="og:title" content="Peace Paths — נתיבי השלום">',
     '<meta property="og:title" content="{{SITE_TITLE}}">'),
    ('<meta property="og:description" content="מעקב אחרי יוזמות שלום קונקרטיות במזרח התיכון — מה התקדם השבוע, באיזה שלב נמצא כל מהלך, ומה הצעד הבא.">',
     '<meta property="og:description" content="{{DESCRIPTION}}">'),
    # A social card is a picture this site must own. The template asks the build for the tags rather
    # than naming a file: a site with no card gets no tags, and naming a file that is not there is a
    # promise a crawler collects as a 404.
    ('<meta property="og:image" content="https://peace-paths.pages.dev/og.png">',
     '{{OG_IMAGE_TAGS}}'),
    # The card's measurements describe one site's picture, drawn by that site's own tool. A template may
    # not promise 1200x630 for a picture its site might never have, so they go with the tag they measure.
    ('<meta property="og:image:width" content="1200">\n    ', ''),
    ('<meta property="og:image:height" content="630">\n    ', ''),
    ('<meta property="og:locale" content="he_IL">\n    <meta property="og:locale:alternate" content="en_US">\n    <meta property="og:locale:alternate" content="ar">',
     '<meta property="og:locale" content="{{OG_LOCALE}}">\n    {{OG_LOCALE_ALTERNATES}}'),
    ('<meta name="twitter:title" content="Peace Paths — נתיבי השלום">',
     '<meta name="twitter:title" content="{{SITE_TITLE}}">'),
    ('<meta name="twitter:description" content="מעקב אחרי יוזמות שלום קונקרטיות במזרח התיכון — מה התקדם השבוע, באיזה שלב נמצא כל מהלך, ומה הצעד הבא.">',
     '<meta name="twitter:description" content="{{DESCRIPTION}}">'),
    ('<meta name="twitter:image" content="https://peace-paths.pages.dev/og.png">',
     ''),
    ('    <script type="application/ld+json">\n    {"@context":"https://schema.org","@type":"WebSite"'
     'PLACEHOLDER', None),   # never used; kept out to avoid a silent near-miss
]

JSONLD_START = '    <script type="application/ld+json">'
JSONLD_END = '    </script>'

TAIL_MARKERS = [
    ('<link rel="preload" href="./fonts/heebo-hebrew.woff2" as="font" type="font/woff2" crossorigin>',
     '{{FONT_PRELOAD}}'),
    ('class="skip-link">דלגו לפתרונות<', 'class="skip-link">{{T:skipToContent}}<'),
    ('aria-label="Peace Paths"', 'aria-label="{{SITE_NAME}}"'),
    ('<span id="logoText">Peace Paths</span>', '<span id="logoText">{{SITE_NAME}}</span>'),
    ('<div class="tagline" id="taglineText">לאן מכוונות מאמצי השלום</div>',
     '<div class="tagline" id="taglineText">{{SITE_TAGLINE}}</div>'),
    ('title="מצב כהה/בהיר"', 'title="{{T:darkMode}}"'),
    ('ℹ איך זה עובד', 'ℹ {{T:howItWorks}}'),
    ('title="התעדכן אוטומטי כל 15 דקות"', 'title="{{T:autoRefresh}}"'),
    ('<span class="live-dot"></span>פעילות אחרונה<', '<span class="live-dot"></span>{{T:recentActivity}}<'),
    ('<div class="section-header">פתרונות</div>', '<div class="section-header">{{T:solutions}}</div>'),
    ('class="section-header collapsible-toggle quiet-header" id="quietTracksHeader" type="button">מהלכים ללא התפתחויות חדשות<',
     'class="section-header collapsible-toggle quiet-header" id="quietTracksHeader" type="button">{{T:quietTracks}}<'),
    ('<p>Peace Paths הוא פרויקט ניסיוני למטרות מידע בלבד.</p>', '<p>{{T:footerDisclaimer}}</p>'),
    ('<p>נתונים מ-<span id="feedCount">72</span> מקורות RSS · סיווג בעזרת AI</p>',
     '<p>{{T:footerDataBefore}}<span id="feedCount">{{FEED_COUNT}}</span> {{T:footerDataAfter}}</p>'),
    ('<p>ההערכות הן אלגוריתמיות, לא תחזיות.</p>', '<p>{{T:footerAlgorithmic}}</p>'),
    ('<button class="modal-close" id="modalClose">סגור</button>',
     '<button class="modal-close" id="modalClose">{{T:close}}</button>'),
]

FOOTER_NAV_START = '            <nav class="footer-links" aria-label="Footer links">'
FOOTER_NAV_END = '            </nav>'

NOTFOUND_MARKERS = [
    ('<html lang="he" dir="rtl">', '<html lang="{{LANG}}" dir="{{DIR}}">'),
    ("<title>לא נמצא — Peace Paths</title>", "<title>{{T:notFoundTitle}} — {{SITE_NAME}}</title>"),
    ('<link rel="preload" href="./fonts/heebo-hebrew.woff2" as="font" type="font/woff2" crossorigin>',
     '{{FONT_PRELOAD}}'),
    ('aria-label="Peace Paths"', 'aria-label="{{SITE_NAME}}"'),
    ('<h1 class="logo"><a href="/">🕊 Peace Paths</a></h1>',
     '<h1 class="logo"><a href="/">{{LOGO}} {{SITE_NAME}}</a></h1>'),
    ('<div class="tagline">לאן מכוונות מאמצי השלום</div>', '<div class="tagline">{{SITE_TAGLINE}}</div>'),
    ('<p class="welcome-text">הדף הזה לא נמצא.</p>', '<p class="welcome-text">{{T:notFoundBody}}</p>'),
    ('<p class="momentum-summary">\n                    ייתכן שהקישור השתנה. אפשר לחזור למסך הראשי, שם מוצגים כל מהלכי השלום\n                    שאנחנו עוקבים אחריהם.\n                </p>',
     '<p class="momentum-summary">{{T:notFoundExplain}}</p>'),
    ('<a class="footer-link" href="/">חזרה למסך הראשי</a>',
     '<a class="footer-link" href="/">{{T:backHome}}</a>'),
    ('<a class="footer-link" href="https://github.com/ErezIsrael/peace-paths/issues">דווחו על קישור שבור</a>',
     '<a class="footer-link" href="{{ISSUES_URL}}">{{T:reportBrokenLink}}</a>'),
]

# Values in translations.json that name this deployment, rewritten for the engine.
TRANSLATION_FIXES = {
    "missionText": {
        "en": "This page tracks the concrete efforts under way on its subject: what moved this week, "
              "how far each effort has come, and what its next step is.",
        "he": "הדף הזה עוקב אחרי המאמצים הקונקרטיים בתחום שהוא עוסק בו: מה התקדם השבוע, באיזה שלב "
              "נמצא כל מהלך, ומה הצעד הבא.",
        "ar": "تتتعقب هذه الصفحة الجهود الملموسة الجارية في موضوعها: ما الذي تقدم هذا الأسبوع، وإلى أي "
              "مرحلة وصل كل جهد، وما هي خطوته التالية.",
    },
    "footerDisclaimer": {
        "en": "This site is an automated tracker, for information only.",
        "he": "אתר זה הוא מעקב אוטומטי, למטרות מידע בלבד.",
        "ar": "هذا الموقع متتبع آلي، لأغراض معلوماتية فقط.",
    },
}

# Shell strings the static HTML needs before app.js runs. app.js translates its own UI; these are the
# labels a crawler and a no-JS reader see, so they are substituted at build time instead.
# Reader-visible strings that would otherwise name the deployment the template was exported
# from. The **keys** stay as they are — a key is protocol, a value is vocabulary — and the
# payload's `meta` overrides most of these at runtime. What is left here is the fallback a
# reader sees before the payload arrives, and the privacy text, which never comes from config.
TEMPLATE_UI_VALUES = {
    "siteTitle": {"en": "This site", "he": "אתר זה", "ar": "هذا الموقع"},
    "siteSubtitle": {
        "en": "An automated tracker of what actually happened",
        "he": "מעקב אוטומטי אחרי מה שקרה בפועל",
        "ar": "متتبع آلي لما حدث فعلاً",
    },
    "tagline": {
        "en": "What has advanced, what is left, and the next step",
        "he": "מה התקדם, מה נשאר, ומה הצעד הבא",
        "ar": "ما الذي تقدم، وما بقي، وما الخطوة التالية",
    },
    "loading": {"en": "Loading…", "he": "טוען…", "ar": "جارٍ التحميل…"},
    "privacyPolicyBody": {
        "en": "This site collects no personal data. It uses no tracking cookies or analytics. "
              "It only stores your language and theme settings in your browser local storage.",
        "he": "אתר זה אינו אוסף מידע אישי. אין בו עוגיות מעקב או כלי ניתוח. האתר שומר רק את "
              "הגדרות השפה וערכת הצבעים שלך בזיכרון המקומי של הדפדפן.",
        "ar": "لا يجمع هذا الموقع أي بيانات شخصية. لا توجد فيه ملفات تعريف ارتباط للتتبع ولا "
              "أدوات تحليل. يحفظ الموقع فقط إعدادات اللغة والمظهر في التخزين المحلي للمتصفح.",
    },
    "infoTitle": {"en": "How this site works", "he": "איך האתר הזה עובד",
                  "ar": "كيف يعمل هذا الموقع"},
    "infoClassifies": {
        "en": "<strong>Classifies</strong> each item against the subjects this site tracks",
        "he": "<strong>מסווג</strong> כל ידי לפי הנושאים שהאתר עוקב אחריהם",
        "ar": "<strong>يصنف</strong> كل خبر بحسب المواضيع التي يتتبعها الموقع",
    },
    # a stage label and a sentiment label: both were the site's subject vocabulary
    "peacePhase": {"en": "Stage", "he": "שלב", "ar": "مرحلة"},
    "sentimentPositive": {"en": "Positive", "he": "חיובי", "ar": "إيجابي"},
}


TRANSLATION_ADDITIONS = {
    "skipToContent": {"en": "Skip to the trackers", "he": "דלגו לפתרונות", "ar": "انتقل إلى المتتبعات"},
    "autoRefresh": {"en": "Refreshes automatically", "he": "התעדכן אוטומטי", "ar": "يتحدث تلقائياً"},
    "footerDataBefore": {"en": "Data from", "he": "נתונים מ-", "ar": "بيانات من"},
    "footerDataAfter": {"en": "RSS feeds · AI-assisted classification",
                        "he": "מקורות RSS · סיווג בעזרת AI",
                        "ar": "مصادر RSS · تصنيف بمساعدة الذكاء الاصطناعي"},
    "notFoundTitle": {"en": "Not found", "he": "לא נמצא", "ar": "غير موجود"},
    "notFoundBody": {"en": "This page was not found.", "he": "הדף הזה לא נמצא.",
                     "ar": "لم يتم العثور على هذه الصفحة."},
    "notFoundExplain": {
        "en": "The link may have changed. The main screen lists every effort this site tracks.",
        "he": "ייתכן שהקישור השתנה. במסך הראשי מוצגים כל המהלכים שהאתר עוקב אחריהם.",
        "ar": "ربما تغير الرابط. الشاشة الرئيسية تسرد كل الجهود التي يتتبعها الموقع.",
    },
    "footerDataNoCount": {"en": "Data from RSS feeds \u00b7 AI-assisted classification",
                        "he": "\u05e0\u05ea\u05d5\u05e0\u05d9\u05dd \u05de\u05de\u05e7\u05d5\u05e8\u05d5\u05ea RSS \u00b7 \u05e1\u05d9\u05d5\u05d5\u05d2 \u05d1\u05e2\u05d6\u05e8\u05ea AI",
                        "ar": "بيانات من مصادر RSS \u00b7 تصنيف بمساعدة الذكاء الاصطناعي"},
    "backHome": {"en": "Back to the main screen", "he": "חזרה למסך הראשי", "ar": "العودة إلى الشاشة الرئيسية"},
    "reportBrokenLink": {"en": "Report a broken link", "he": "דווחו על קישור שבור",
                         "ar": "أبلغ عن رابط معطوب"},
}


def load(p):
    return io.open(os.path.join(ROOT, p), encoding="utf-8")


def wipe_except_history(path):
    """Delete a previous export, but never the destination's git history, and never a
    read-only bit that would make the delete fail: an engine checkout that has become a
    repository must survive a re-export of the files inside it.
    """
    for base, dirs, names in os.walk(path, topdown=False):
        if os.path.relpath(base, path).split(os.sep)[0] == ".git":
            continue
        for n in names:
            f = os.path.join(base, n)
            try:
                os.chmod(f, stat.S_IWRITE)
            except OSError:
                pass
            os.remove(f)
        for d in dirs:
            if d == ".git":
                continue
            try:
                os.rmdir(os.path.join(base, d))
            except OSError:
                pass


# A deployment repository on Windows holds CRLF. An engine repository gets cloned on Linux and
# macOS too, and a pinned copy that alternates endings between machines turns every review diff
# into noise (one export of this tree showed 1,372 added and 1,372 removed lines that were
# nothing but carriage returns). So the export normalises, and ships a .gitattributes that keeps
# it that way.
TEXT_SUFFIXES = (".py", ".mjs", ".js", ".json", ".md", ".html", ".css", ".toml", ".txt",
                 ".sh", ".svg", ".gitignore")


def normalise_line_endings(path):
    """CRLF -> LF for the text files the engine ships. Binary (fonts, images) is left alone."""
    changed = 0
    for base, _dirs, names in os.walk(path):
        if ".git" in base.split(os.sep):
            continue
        for n in names:
            if not n.endswith(TEXT_SUFFIXES) and ".example" not in n:
                continue
            f = os.path.join(base, n)
            try:
                with io.open(f, encoding="utf-8", newline="") as fh:
                    text = fh.read()
            except (UnicodeDecodeError, OSError):
                continue
            flat = text.replace(CR + NL, NL)
            if flat != text:
                with io.open(f, "w", encoding="utf-8", newline="") as fh:
                    fh.write(flat)
                changed += 1
    return changed


def write_gitattributes(path):
    lines = [
        "# The engine repository is LF everywhere: it is cloned on Linux and macOS as well, and a"
        "# pinned copy that flips endings between machines makes every diff unreadable.",
        "* text=auto eol=lf",
        "*.woff2 binary",
        "*.png binary",
        "*.ttf binary",
        "*.zip binary",
    ]
    with io.open(path, "w", encoding="utf-8", newline="") as fh:
        for line in lines:
            fh.write(line + chr(10))


def _ignore_copy(dirpath, names):
    """copytree helper: never carry a site's runtime state into an engine tree."""
    return [n for n in names if n in ("__pycache__", ".locks", ".state")]


def copy_to(src_rel, dest_root):
    target = os.path.join(dest_root, src_rel)
    if not _gate(target):
        return None
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.copyfile(os.path.join(ROOT, src_rel), target)
    return target


def copy_text(dest, text):
    if not _gate(dest):
        return
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    io.open(dest, "w", encoding="utf-8", newline="").write(text)


def write(dest, text):
    if not _gate(dest):
        return
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    io.open(dest, "w", encoding="utf-8", newline="").write(text)


# ── what this run is allowed to write ────────────────────────────────────────────
# Every write in this tool goes through one gate, because the tool's danger is not any
# single path: it copies a lot, and "a lot" silently reverts whatever the engine
# repository gained since the last export. Measured: an export run for a two-line tool
# fix also rewrote README.md, CONTRACT.md and docs/invariants.md out of the deployment's
# legacy `engine/` directory — copies that stopped being current the day the pin started
# shipping the real files — and the tag that followed carried three reverted files into
# every pinned site, where they read like an engine change (README 11,793 bytes at
# v0.9.15 and 11,476 at v0.9.16; docs/invariants.md 20,394 then 17,508).
DEST = None
POLICY = {"dry": False, "only": None, "pinned": False}
BLOCKED_DEST = set()
WRITTEN, NOT_DONE = [], []


def _rel_of(dest_path):
    return os.path.relpath(dest_path, DEST).replace("\\", "/") if DEST else dest_path


def _gate(dest_path):
    rel = _rel_of(dest_path)
    if rel in BLOCKED_DEST:
        NOT_DONE.append((rel, "the engine's own prose, and this site holds a copy of it only because "
                              "the pin put it here. Writing it back would revert prose the engine "
                              "repository wrote after the last export."))
        return False
    if POLICY["only"] is not None and rel not in POLICY["only"]:
        NOT_DONE.append((rel, "not among the paths this run was asked to export"))
        return False
    if POLICY["dry"]:
        NOT_DONE.append((rel, "would be written — this is a dry run"))
        return False
    WRITTEN.append(rel)
    return True


def substitute_shell(text, pairs, label, problems):
    for old, new in pairs:
        if old is None or new is None:
            continue
        n = text.count(old)
        if n != 1:
            problems.append(f"{label}: expected the template to find {old[:48]!r} once, found {n}")
            continue
        text = text.replace(old, new, 1)
    return text


def replace_jsonld(text, label, problems):
    """The two hand-written JSON-LD blocks become one marker; `pt build` emits them from config."""
    start = text.find('    <script type="application/ld+json">')
    if start == -1:
        problems.append(f"{label}: no JSON-LD block found to replace")
        return text
    end = text.rfind('    </script>')
    if end <= start:
        problems.append(f"{label}: JSON-LD block never closed")
        return text
    return text[:start] + "    {{JSON_LD}}" + text[end + len('    </script>'):]


def replace_footer_nav(text, label, problems):
    start = text.find(FOOTER_NAV_START)
    end = text.find(FOOTER_NAV_END, start)
    if start == -1 or end == -1:
        problems.append(f"{label}: footer nav not found")
        return text
    inner = start + len(FOOTER_NAV_START)
    return text[:inner] + chr(10) + "              {{FOOTER_LINKS}}" + chr(10) + text[end:]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dest", required=True)
    ap.add_argument("--clean", action="store_true",
                    help="wipe the destination first (default: keep local config and runtime state)")
    ap.add_argument("--fixtures", choices=("none", "real"), default="none",
                    help="real: copy this site's corpus too (development only — the engine ships none)")
    ap.add_argument("--dry-run", action="store_true",
                    help="answer 'what would this write?' and write nothing — that question is what a "
                         "check can ask without a check being allowed to rewrite a live repository")
    ap.add_argument("--only", action="append", default=[], metavar="PATH",
                    help="export just these paths (repeatable, comma-separated ok). A legacy fix to one "
                         "or two engine files should not be an excuse to rewrite 60 of them.")
    a = ap.parse_args()

    dest = os.path.abspath(a.dest)
    if dest == ROOT:
        raise SystemExit("--dest is this repository")
    problems = []

    global DEST
    DEST = dest
    POLICY["dry"] = a.dry_run
    only = sorted({p.strip().replace("\\", "/") for arg in a.only for p in arg.split(",") if p.strip()})
    POLICY["only"] = only or None
    POLICY["pinned"] = os.path.exists(os.path.join(ROOT, "ENGINE.lock"))
    if POLICY["pinned"]:
        # The three files the docs loop used to copy are the engine's own prose. A pinned site has
        # copies of them because the pin put them there; they are not a source.
        BLOCKED_DEST.update({"CONTRACT.md", "docs/invariants.md", "README.md"})
    legacy_engine = []
    if os.path.isdir(os.path.join(ROOT, "engine")):
        for base, _d, ns in os.walk(os.path.join(ROOT, "engine")):
            for n in ns:
                legacy_engine.append(os.path.relpath(os.path.join(base, n), ROOT).replace("\\", "/"))
    if POLICY["pinned"] and legacy_engine:
        print(f"  legacy `engine/` directory here ({len(legacy_engine)} file(s): "
              f"{', '.join(sorted(legacy_engine)[:6])}) — NOT read. A pinned site receives these files "
              "from the pin, so the copies in that directory are as old as the last export that touched "
              "them; delete the directory. (Before this rule they were the export's docs source, which "
              "is how engine prose got reverted.)")

    kept = []
    if os.path.isdir(dest):
        if a.clean and not POLICY["dry"]:
            wipe_except_history(dest)
        else:
            # A re-export must not wipe the local config of a checkout that has been used: site.json,
            # .env, the runtime state and any build output are the operator's, and a tool that erases
            # them on every run trains people to be afraid of their own tooling.
            for name in ("site.json", ".env", ".state", ".locks", "build",
                         os.path.join("app", "data.json")):
                if os.path.exists(os.path.join(dest, name)):
                    kept.append(name)
    os.makedirs(dest, exist_ok=True)

    copied, changed, skipped = [], [], []
    for name in ENGINE_FILES:
        copy_to(name, dest)
        copied.append(name)

    for rel in ENGINE_LOOSE:
        copy_to(rel, dest)
        copied.append(rel)

    for d in ENGINE_DIRS:
        for base, dirs, names in os.walk(os.path.join(ROOT, d)):
            # A compiled cache is a machine's, not a repository's: 25 .pyc files rode into the engine
            # tree before this line existed, which check-export noticed by counting what was in the tree
            # it built rather than trusting what the tool said it copied.
            dirs[:] = [x for x in dirs if x != "__pycache__" and not x.startswith(".")]
            for n in names:
                if n.endswith((".pyc", ".pyo")):
                    continue
                rel = os.path.relpath(os.path.join(base, n), ROOT).replace("\\", "/")
                if rel in EXCLUDE:
                    skipped.append(rel)
                    continue
                copy_to(rel, dest)
                copied.append(rel)

    # The frontend: generic code, templated shell, genericised translation values.
    for rel in ("app/app.js", "app/styles.css", "app/_headers", "app/_routes.json",
                "app/robots.txt"):
        copy_to(rel, dest)
        copied.append(rel)
    for rel in ("app/fonts/heebo-hebrew.woff2", "app/fonts/heebo-latin.woff2",
                "app/fonts/arabic.woff2"):
        if os.path.exists(os.path.join(ROOT, rel)):
            copy_to(rel, dest)
            copied.append(rel)

    # robots.txt: a template that ships another site's Sitemap line tells crawlers about the
    # site it was exported from. The URL becomes a marker `pt build` fills from site.json, and
    # comments out when a site has no base_url yet.
    robots_lines = [
        "# This site is meant to be read, cited and indexed: every /s/<tracker> page of",
        "# it exists to be linked to.",
        "#",
        "# `pt build` fills the Sitemap line below from site.json.",
        "# With no base_url set, that line is commented out instead of pointing a crawler",
        "# at a site that is not this one.",
        "User-agent: *",
        "Allow: /",
        "",
        "Sitemap: {{BASE_URL}}/sitemap.xml",
        "",
    ]
    write(os.path.join(dest, "app", "robots.txt"), chr(10).join(robots_lines))
    changed.append("app/robots.txt -> the Sitemap line is {{BASE_URL}}, not one site's domain")

    idx = substitute_shell(load("app/index.html").read(), INDEX_MARKERS + TAIL_MARKERS,
                           "app/index.html", problems)
    idx = replace_jsonld(idx, "app/index.html", problems)
    idx = replace_footer_nav(idx, "app/index.html", problems)
    write(os.path.join(dest, "app/index.html"), idx)
    nf = substitute_shell(load("app/404.html").read(), NOTFOUND_MARKERS, "app/404.html", problems)
    write(os.path.join(dest, "app/404.html"), nf)
    changed += ["app/index.html → markers ({{SITE_NAME}}, {{JSON_LD}}, {{FOOTER_LINKS}}, {{T:…}})",
                "app/404.html → markers"]


    appjs = load("app/app.js").read()
    head, sep, rest = appjs.partition(chr(10))
    if "Peace Paths" in head:
        appjs = "/* papertrail frontend - the default template */" + sep + rest
        changed.append("app/app.js -> its file header names the engine, not one site")
    copy_text(os.path.join(dest, "app", "app.js"), appjs)

    css = load("app/styles.css").read()
    head, sep, rest = css.partition(chr(10))
    if "Peace Paths" in head:
        css = "/* papertrail styles - the default template */" + sep + rest
        changed.append("app/styles.css -> its file header names the engine, not one site")
    copy_text(os.path.join(dest, "app", "styles.css"), css)

    tr = json.load(load("app/translations.json"))
    for key, langs in list(TRANSLATION_FIXES.items()) + list(TEMPLATE_UI_VALUES.items()):
        for lang, val in langs.items():
            if key in tr.get(lang, {}):
                tr[lang][key] = val
    for key, langs in TRANSLATION_ADDITIONS.items():
        for lang, val in langs.items():
            tr.setdefault(lang, {})[key] = val
    write(os.path.join(dest, "app/translations.json"),
          json.dumps(tr, ensure_ascii=False, indent=4) + "\n")
    changed.append("app/translations.json → this site's name removed from missionText/footerDisclaimer; "
                   "shell labels added")

    # Docs: the contract and the invariants travel; the README is written for the engine.
    for src, target in (("engine/CONTRACT.md", "CONTRACT.md"),
                        ("engine/docs/invariants.md", "docs/invariants.md"),
                        ("engine/README.md", "README.md")):
        if os.path.exists(os.path.join(ROOT, src)):
            write(os.path.join(dest, target), load(src).read())
            copied.append(target)

    if a.fixtures == "real":
        if POLICY["dry"] or (POLICY["only"] is not None and "tests" not in POLICY["only"]):
            NOT_DONE.append(("tests/", "the real corpus, and this run was a dry run or a narrow one"))
        else:
            shutil.copytree(os.path.join(ROOT, "tests"), os.path.join(dest, "tests"), ignore=_ignore_copy)
            changed.append("tests/fixtures copied — real corpus, do not publish this")
    else:
        write(os.path.join(dest, "tests", "fixtures", "README.md"),
              "The engine ships no corpus. The fixtures that make the checkers bite belong to a site: "
              "they are that site's own published archive, captured on a date, with the fold-pairs and "
              "no-fold pairs named beside them. A site repo keeps them next to its config; the engine's "
              "checkers skip loudly when they are absent, so nothing passes that has not been measured.\n")
        skipped.append("tests/fixtures/*")

    # A whole-tree rewrite is exactly what a narrow export must not do: `--only tools/check-x.py` that
    # also renormalises every file in the engine tree is a second, unasked-for change in one commit.
    if POLICY["dry"] or POLICY["only"] is not None:
        NOT_DONE.append(("the whole tree (line endings) and .gitattributes",
                         "this run was a dry run or a narrow one"))
    else:
        fixed = normalise_line_endings(dest)
        write_gitattributes(os.path.join(dest, ".gitattributes"))
        if fixed:
            changed.append(f"{fixed} file(s) rewritten with LF endings (the deployment repository holds CRLF)")
        copied.append(".gitattributes")
    print(f"engine tree at {dest}")
    if kept:
        print("  kept the checkout's own local files: " + ", ".join(kept))
    if POLICY["dry"]:
        print(f"  DRY RUN — nothing was written. {len(NOT_DONE)} file(s) would have been touched.")
    elif POLICY["only"] is not None:
        print(f"  narrow export (--only): {len(WRITTEN)} path(s) written, "
              f"{len(NOT_DONE)} of the usual export left alone this time")
    else:
        print(f"  {len(copied)} files copied, {len(changed)} transformed, {len(skipped)} left behind")
    print()
    for line in changed:
        print(f"  changed  {line}")
    if WRITTEN and (POLICY["only"] is not None or POLICY["dry"]):
        print()
        for rel in sorted(WRITTEN):
            print(f"  written  {rel}")
    if BLOCKED_DEST:
        print("\n  never exported from a pinned site — these belong to the engine repository:")
        for rel in sorted(BLOCKED_DEST):
            print(f"  blocked  {rel}")
    print()
    for name, why in sorted(EXCLUDE.items()):
        print(f"  stays    {name:34} {why}")
    if problems:
        print("\nFAILURES — the export did not find what it expected:")
        for p in problems:
            print("  ✗ " + p)
        return 1
    print("\nexport clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
