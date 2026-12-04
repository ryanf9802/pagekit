"""The page index: pages ranked by recent use, and nothing that draws a picture of a page."""

from __future__ import annotations

import http.client
import re
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from pagekit.browser import find_chrome
from pagekit.pages import build_page, new_page, pages_root
from pagekit.profiles import init_profile, load_profile
from pagekit.server import make_server

REAL_CHROME = find_chrome()  # Found now, since the home fixture hides anything installed under the real home.


@pytest.fixture
def port(home: Path) -> Iterator[int]:
    server = make_server("127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()


def get(port: int, path: str) -> tuple[int, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", port)
    connection.request("GET", path)
    response = connection.getresponse()
    return response.status, response.read()


def built_page(slug: str, title: str, profile=None, pinned: bool = False):
    profile = profile or load_profile()
    page, _ = new_page(profile, slug, title, f"About {title}", "slots")
    page.content.write_text("<h2>Section</h2>")
    build_page(profile, page)
    if pinned:
        page.meta["pinned"] = True
        page.write_meta()
    return page


def has_profile_column(dom: str) -> bool:
    """A row carries a profile tag only when there is more than one profile. The style rules name it too, so look at a row."""
    return 'class="ix-tag"' in dom


def dump_index(port: int, tmp_path: Path) -> str:
    command = [
        str(REAL_CHROME), "--headless=new", "--no-sandbox", "--disable-gpu", "--virtual-time-budget=4000",
        f"--user-data-dir={tmp_path / 'chrome'}", "--dump-dom", f"http://127.0.0.1:{port}/",
    ]
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                            stdin=subprocess.DEVNULL, timeout=90)
    return result.stdout


def test_the_index_ranks_by_recent_use_with_chips_and_no_pictures(home: Path, port: int) -> None:
    index = get(port, "/")[1].decode()
    assert 'el("a", "ix-row")' in index and "Jump back in" in index
    assert "Math.max(stamp(p.opened), stamp(p.updated))" in index
    for heading in ("Today", "Yesterday", "This week", "Older"):
        assert f'"{heading}"' in index
    assert '["all", "All"], ["saved", "Saved"]' in index and 'id="profile"' not in index
    assert "/api/thumb" not in index and "ix-thumb" not in index and 'loading = "lazy"' not in index and "<img" not in index.split("<main")[1]


def test_nothing_draws_a_picture_of_a_page(home: Path, port: int) -> None:
    page = built_page("demo", "Demo")
    assert get(port, "/api/thumb/default/demo")[0] == 404
    assert get(port, "/api/thumb/default/demo?scheme=dark")[0] == 404
    assert not list(page.dir.glob("*thumb*")) and not list(page.dir.glob(".thumb-*"))


@pytest.mark.skipif(not REAL_CHROME, reason="needs Chrome or Chromium")
def test_a_real_browser_ranks_by_recent_use_and_marks_saved_pages(home: Path, port: int, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PAGEKIT_CHROME", str(REAL_CHROME))
    built_page("older", "Older one")
    built_page("saved", "Saved one", pinned=True)
    # Opened after both were built, so it ranks first and fills the strip.
    (pages_root() / ".opened.json").write_text('{"default/older": "2999-01-01T00:00:00Z"}', encoding="utf-8")
    dom = dump_index(port, tmp_path)
    assert len(re.findall(r'class="ix-item"', dom)) == 2
    assert dom.index('class="ix-title">Older one') < dom.index('class="ix-title">Saved one')
    assert '<span class="ix-pill ix-saved">Saved</span>' in dom and "opened" in dom
    assert 'class="ix-summary">About Saved one' in dom
    assert 'class="ix-card"' in dom and not has_profile_column(dom)


@pytest.mark.skipif(not REAL_CHROME, reason="needs Chrome or Chromium")
def test_a_real_browser_adds_profile_chips_only_when_there_are_several(
    home: Path, port: int, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("PAGEKIT_CHROME", str(REAL_CHROME))
    built_page("one", "Default page")
    assert ">acme<" not in dump_index(port, tmp_path)
    repo = home / "repo"
    init_profile(repo / ".pagekit" / "profile", "acme", "builtin", "Acme")
    built_page("two", "Acme page", profile=load_profile(repo))
    dom = dump_index(port, tmp_path)
    assert has_profile_column(dom) and 'class="ix-tag">acme<' in dom and ">acme</button>" in dom


@pytest.mark.skipif(not REAL_CHROME, reason="needs Chrome or Chromium")
def test_a_saved_copy_is_a_place_and_not_a_second_profile(home: Path, port: int, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PAGEKIT_CHROME", str(REAL_CHROME))
    built_page("one", "Default page")
    saved = pages_root() / "saved"
    saved.mkdir(parents=True)
    (saved / "kept.html").write_text("<html><title>A saved copy</title></html>")
    dom = dump_index(port, tmp_path)
    assert "A saved copy" in dom and len(re.findall(r'class="ix-item"', dom)) == 2
    assert not has_profile_column(dom)
