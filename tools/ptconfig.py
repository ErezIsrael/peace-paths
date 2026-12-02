"""Which config a checker is reading — and a loud statement about it.

A clone of this repository has only the `*.example` files; a deployment has the real ones too. The
contracts these checkers pin are the same either way, so a checker reads the deployment's file when
the checkout has one and the shipped example when it does not.

What it must not do is fail, or pass, without saying which it used: green against mocks and green
against a live deployment are different claims, and `python tools/run-checks.py` prints the mode it
resolved so the difference is visible in the same screen as the verdicts.

It also fixes a diagnosability hole found the first time a clone ran the battery: the engine exits on
a missing `categories.json` / `rss-feeds.json`, and a checker that wrapped the call in
`contextlib.redirect_stdout(io.StringIO())` swallowed the ❌ line along with the process, so five
checks failed and said nothing about why. The fatal config messages now go to stderr for that reason.
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# engine module attribute -> file at the repo root
ATTRS = {
    "RSS_FEEDS_FILE": "rss-feeds.json",
    "CATEGORIES_FILE": "categories.json",
    "PROMPTS_FILE": "prompts.json",
    "SOURCE_PROFILES_FILE": "source-profiles.json",
    "VOCAB_FILE": "vocabulary.json",
    "STAKEHOLDERS_FILE": "stakeholders.json",
    "TAXONOMY_FILE": "taxonomy.json",
    "SITE_FILE": "site.json",
}


def resolve(name):
    """(path, is_mock) — the real file if this checkout has one, else its `.example` twin."""
    real = os.path.join(ROOT, name)
    if os.path.exists(real):
        return real, False
    stem, ext = os.path.splitext(name)
    mock = os.path.join(ROOT, f"{stem}.example{ext}")
    if os.path.exists(mock):
        return mock, True
    return real, False


def point_at_config(mod, quiet=False):
    """Set an engine module's config paths to whatever this checkout actually has.

    Returns the names that came from an example file. Call it right after loading the engine module,
    and again on every fresh instance a checker builds, or the instance will read a deployment's
    config that a clean clone does not have."""
    mocks = []
    for attr, name in ATTRS.items():
        path, is_mock = resolve(name)
        if hasattr(mod, attr):
            setattr(mod, attr, path)
        if is_mock:
            mocks.append(name)
    # Read the identity now, not lazily. load_site() is cached, and it is what applies the tuning
    # block — so a checkout that leaves it unread until some code asks for a language applies this
    # site's numbers in the middle of whatever a checker (or a run) was doing, overwriting values
    # that were set deliberately before it. Measured: a fresh clone's cap check set
    # ARCHIVE_PUBLISH_ROWS = 3, a later _langs() loaded site.example.json, and the engine printed
    # "archive_publish_rows: 3 -> 200" and published 6 rows where 3 were expected. Same process,
    # same constant, order decided the answer — which is the bug, not the test.
    if hasattr(mod, "load_site"):
        try:
            mod.load_site()
        except Exception:
            pass  # the engine's own message about a missing identity is louder than this helper
    if mocks and not quiet:
        print(f"  config: {', '.join(sorted(mocks))} read from the shipped examples "
              "(this checkout has no local config)")
    return mocks


def mode_line():
    """One line for a runner: what this checkout is configured as."""
    mocks = sorted(name for _attr, name in ATTRS.items() if resolve(name)[1])
    if not mocks:
        return "config: this deployment's own (every local config file is present)"
    if len(mocks) == len(ATTRS):
        return "config: example mocks only — this checkout has no local config at all"
    return f"config: example mocks for {', '.join(mocks)}"


if __name__ == "__main__":
    print(mode_line())
    for _attr, name in sorted(ATTRS.items()):
        path, is_mock = resolve(name)
        print(f"  {name:24} {'example' if is_mock else 'local  '} {path}")
