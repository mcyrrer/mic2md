"""The web UI's files: nothing from the internet, nothing the page's own CSP would block."""

from __future__ import annotations

import json
import re
from pathlib import Path

from mic2md import llm, server

STATIC = Path(server.__file__).parent / "static"
CASES = Path(__file__).parent / "ui" / "normalize_cases.json"
SVG_NAMESPACE = "http://www.w3.org/2000/svg"


def test_no_inline_code_in_index():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"<style|\sstyle=|\son\w+=|javascript:", html)
    assert re.findall(r"<script[^>]*>(.*?)</script>", html, re.S) == [""]


def test_nothing_is_loaded_from_the_internet():
    files = [p for p in STATIC.rglob("*") if p.suffix in {".html", ".css", ".js", ".svg"}]
    assert len(files) > 10
    for path in files:
        text = path.read_text(encoding="utf-8").replace(SVG_NAMESPACE, "")
        assert not re.search(r"https?://", text), path


def test_files_named_by_the_page_exist():
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    names = re.findall(r"url\(([^)]+)\)", css) + re.findall(r'(?:href|src)="([^"]+)"', html)
    assert len(names) >= 6
    for name in names:
        assert (STATIC / name).is_file(), name
    assert (STATIC / "fonts" / "OFL.txt").is_file()
    for path in (STATIC / "js").rglob("*.js"):
        for name in re.findall(r'^import .*?from "([^"]+)";', path.read_text("utf-8"), re.M):
            assert (path.parent / name).is_file(), f"{path}: {name}"


def test_normalize_cases_are_what_python_gives():
    """``ui.test.js`` checks the JavaScript version against the same file."""
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    assert {text: llm.normalize_tag(text) for text in cases} == cases
