#!/usr/bin/env python3
"""The frontend's cache-bust references agree with the version the app reports.

Measured twice on a live deployment (audit 56 and the row before it): `index.html` loaded
`styles.css?v=0.9.4` and `app.js?v=0.9.4` while the app itself was `v0.9.5`, so a reader holding
the old CSS got the new app's markup against it — and the file had already warned about this once.
The version lives in three hand-edited places (two `?v=` references in `index.html`, `APP_VERSION`
in `app.js`); nothing made them agree. This check does, so the drift is a red battery row instead
of a reader-visible mismatch.

It reads the engine's own template (`app/`). A site's `app/` is its own file and keeps its own
copy; the template is what a new site scaffolds, and what the engine can hold to a rule.

Run: python tools/check-assets.py
"""
import io
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

fails = []


def ok(name, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    if not cond:
        fails.append(name)


def norm(v):
    return (v or "").strip().lstrip("vV")


def main():
    index_p = os.path.join(ROOT, "app", "index.html")
    app_p = os.path.join(ROOT, "app", "app.js")
    if not (os.path.exists(index_p) and os.path.exists(app_p)):
        print("  [skip] no app/ template in this tree — nothing to measure")
        print("PASS: 0 problem(s)")
        return 0

    index = io.open(index_p, encoding="utf-8").read()
    app = io.open(app_p, encoding="utf-8").read()

    css_v = re.search(r'styles\.css\?v=([\w.]+)', index)
    js_v = re.search(r'app\.js\?v=([\w.]+)', index)
    app_v = re.search(r"APP_VERSION\s*=\s*'([^']+)'", app)

    ok("index.html cache-busts its stylesheet with a version", bool(css_v),
       css_v.group(1) if css_v else "no styles.css?v= reference found")
    ok("index.html cache-busts its app script with a version", bool(js_v),
       js_v.group(1) if js_v else "no app.js?v= reference found")
    ok("the app reports a version", bool(app_v), app_v.group(1) if app_v else "no APP_VERSION found")

    if css_v and js_v and app_v:
        css_v, js_v, app_v = norm(css_v.group(1)), norm(js_v.group(1)), norm(app_v.group(1))
        ok("the stylesheet, the app script and the version the app reports are one number",
           css_v == js_v == app_v,
           f"css={css_v} js={js_v} app={app_v}" if not (css_v == js_v == app_v)
           else f"all at v{app_v}")

    print(("PASS: " if not fails else "FAIL: ") + f"{len(fails)} problem(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())