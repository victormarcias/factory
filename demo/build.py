"""Builds the demo: the page of the dashboard, with a mocked run inside."""

# pyright: strict

import shutil
from pathlib import Path

DEMO = Path(__file__).resolve().parent
ROOT = DEMO.parent
PAGE = ROOT / "src" / "factory" / "page.html"
ICON = ROOT / "favicon.png"
OUTPUT = DEMO / "dist"


def replace_once(text: str, old: str, new: str) -> str:
    """Fails when the page changed and the demo no longer fits in it."""
    if text.count(old) != 1:
        raise SystemExit(f"The page must have exactly one {old!r}.")
    return text.replace(old, new)


def build() -> None:
    # No text of the run can close its script
    run = (DEMO / "fixtures" / "run.json").read_text().replace("<", "\\u003c")
    mock = (
        f'<script type="application/json" id="demo-run">{run}</script>\n'
        '    <script src="mock.js"></script>\n'
        "    <script>"
    )
    page = replace_once(PAGE.read_text(), 'href="/favicon.png"', 'href="favicon.png"')
    page = replace_once(page, "<script>", mock)
    shutil.rmtree(OUTPUT, ignore_errors=True)
    OUTPUT.mkdir()
    (OUTPUT / "index.html").write_text(page)
    shutil.copy(DEMO / "mock.js", OUTPUT)
    shutil.copy(ICON, OUTPUT)
    print(f"Built {OUTPUT.relative_to(ROOT)}")


if __name__ == "__main__":
    build()
