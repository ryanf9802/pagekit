from __future__ import annotations

import http.client
import json
import re
import shutil
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from pagekit.pages import PageError, build_page, new_page, pages_root, set_public_url
from pagekit.profiles import builtin_dir, load_profile
from pagekit.server import make_server


@pytest.fixture
def port(home: Path) -> Iterator[int]:
    server = make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()


def request(port: int, path: str, headers: dict | None = None) -> tuple[int, bytes, http.client.HTTPResponse]:
    connection = http.client.HTTPConnection("127.0.0.1", port)
    connection.request("GET", path, headers=headers or {})
    response = connection.getresponse()
    return response.status, response.read(), response


def built_page(home: Path):
    profile = load_profile()
    page, _ = new_page(profile, "demo", "Demo <b>", "A summary", "slots")
    page.content.write_text('<img src="assets/a.png">')
    (page.assets / "a.png").write_bytes(b"png")
    build_page(profile, page)
    return page


def post(port: int, path: str, body: bytes, headers: dict | None = None) -> tuple[int, bytes, http.client.HTTPResponse]:
    connection = http.client.HTTPConnection("127.0.0.1", port)
    connection.request("POST", path, body=body, headers=headers or {})
    response = connection.getresponse()
    return response.status, response.read(), response


def test_downloads_one_html_file_with_answers_and_no_browser(home: Path, port: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(home))
    monkeypatch.delenv("PAGEKIT_CHROME", raising=False)
    page = built_page(home)
    status, body, response = post(port, "/api/html/default/demo", b'{"notes": "</script><b>hi"}')
    assert status == 200
    assert response.headers["Content-Type"] == "text/html; charset=utf-8"
    assert 'filename="demo.html"' in response.headers["Content-Disposition"]
    document = body.decode()
    assert 'src="data:image/png;base64,cG5n"' in document and "assets/a.png" not in document
    assert 'window.pagekitAnswers = {"notes": "\\u003c/script>\\u003cb>hi"}' in document
    assert document.index("window.pagekitAnswers") < document.index("</head>")
    # Each download is its own copy, so copies opened side by side keep their answers apart.
    second = post(port, "/api/html/default/demo", b"{}")[1].decode()
    copies = [re.search(r'window\.pagekitCopy = "([0-9a-f]+)"', text) for text in (document, second)]
    assert all(copies) and copies[0].group(1) != copies[1].group(1)
    assert "window.pagekitAnswers = " not in page.index.read_text()


@pytest.mark.parametrize(
    ("path", "body", "code"),
    [
        ("/api/html/default/missing", b"{}", 404),
        ("/api/html/saved/demo", b"{}", 404),
        ("/api/html/default/demo", b"not json", 400),
        ("/api/zip/default/demo", b"{}", 404),
    ],
)
def test_html_download_refuses_bad_requests(home: Path, port: int, path: str, body: bytes, code: int) -> None:
    built_page(home)
    assert post(port, path, body)[0] == code


def test_html_download_refuses_a_foreign_origin(home: Path, port: int) -> None:
    built_page(home)
    assert post(port, "/api/html/default/demo", b"{}", {"Origin": "http://evil.example"})[0] == 403


def test_index_and_api_list_pages(home: Path, port: int) -> None:
    built_page(home)
    status, body, _ = request(port, "/")
    assert status == 200 and b"--pk-accent" in body
    status, body, _ = request(port, "/api/pages")
    entry = json.loads(body)[0]
    assert entry["url"] == "/p/default/demo/"
    assert entry["title"] == "Demo <b>"
    assert entry["expires"] is not None


def test_serves_page_and_assets(home: Path, port: int) -> None:
    built_page(home)
    status, _, response = request(port, "/p/default/demo")
    assert status == 302 and response.headers["Location"] == "/p/default/demo/"
    status, body, _ = request(port, "/p/default/demo/")
    assert status == 200 and b"pk-export" in body
    status, body, response = request(port, "/p/default/demo/assets/a.png")
    assert status == 200 and body == b"png" and response.headers["Content-Type"] == "image/png"


@pytest.mark.parametrize(
    "path",
    [
        "/p/default/demo/../../../secret.txt",
        "/p/default/demo/%2e%2e/%2e%2e/%2e%2e/secret.txt",
        "/p/default/demo/page.toml",
        "/p/default/demo/content.html",
        "/p/default/missing/",
        "/saved/../secret.txt",
    ],
)
def test_refuses_anything_else(home: Path, port: int, path: str) -> None:
    built_page(home)
    (home / "pages" / "secret.txt").write_text("secret")
    (home / "secret.txt").write_text("secret")
    status, body, _ = request(port, path)
    assert status == 404 and b"secret" not in body


def test_foreign_host_and_origin_are_rejected(home: Path, port: int) -> None:
    status, _, _ = request(port, "/api/pages", {"Host": "evil.example"})
    assert status == 403
    status, _, _ = request(port, "/api/pages", {"Host": "localhost:1", "Origin": "http://evil.example"})
    assert status == 403


def test_saved_copies_are_listed_and_served(home: Path, port: int) -> None:
    saved = pages_root() / "saved"
    saved.mkdir(parents=True)
    (saved / "kept.html").write_text("<html><title>Kept &amp; safe</title></html>")
    status, body, _ = request(port, "/api/pages")
    entry = json.loads(body)[0]
    assert entry["title"] == "Kept & safe" and entry["expires"] is None
    status, body, _ = request(port, entry["url"])
    assert status == 200 and b"Kept" in body


def test_public_address_is_refused_until_set_up_then_only_that_name(home: Path, port: int) -> None:
    host = "pages.example.ts.net"
    assert request(port, "/api/pages", {"Host": host})[0] == 403
    set_public_url(f"https://{host}/")
    assert request(port, "/api/pages", {"Host": host})[0] == 200
    assert request(port, "/api/pages", {"Host": host, "Origin": f"https://{host}"})[0] == 200
    assert request(port, "/api/pages", {"Host": "127.0.0.1:8766", "Origin": f"https://{host}"})[0] == 200
    assert request(port, "/api/pages", {"Host": "other.example.ts.net"})[0] == 403
    assert request(port, "/api/pages", {"Host": host, "Origin": "https://evil.example"})[0] == 403


@pytest.mark.parametrize("url", ["http://pages.example.ts.net", "pages.example.ts.net", "https://host/path"])
def test_public_url_must_be_plain_https(home: Path, url: str) -> None:
    with pytest.raises(PageError, match="public URL"):
        set_public_url(url)


def test_page_link_uses_the_private_address_once_set_up(home: Path) -> None:
    page = built_page(home)
    assert page.url() == "http://localhost:8766/p/default/demo/"
    set_public_url("https://pages.example.ts.net")
    assert page.url() == "https://pages.example.ts.net/p/default/demo/"


def test_index_can_be_installed_as_an_app(home: Path, port: int) -> None:
    status, body, _ = request(port, "/")
    assert status == 200 and b'rel="manifest"' in body
    assert b"<title>pagekit</title>" in body and b"<h1>Your pages</h1>" in body
    assert b'class="pk-logo"' in body and b'class="pk-wordmark"' in body and b'alt="pagekit"' in body
    status, body, response = request(port, "/manifest.webmanifest")
    manifest = json.loads(body)
    assert status == 200 and response.headers["Content-Type"] == "application/manifest+json"
    assert manifest["display"] == "standalone" and manifest["start_url"] == "/"
    assert manifest["name"] == manifest["short_name"] == "pagekit"
    # The bars and splash screen match the index's own background in the built-in theme.
    theme = (builtin_dir() / "theme.css").read_text()
    assert manifest["background_color"] == manifest["theme_color"] == "#16181c"
    assert "--pk-bg: #f6f7f9" in theme and "--pk-bg: #16181c" in theme
    index = request(port, "/")[1].decode()
    assert 'media="(prefers-color-scheme: light)" content="#f6f7f9"' in index
    assert 'media="(prefers-color-scheme: dark)" content="#16181c"' in index
    for icon in manifest["icons"]:
        status, body, response = request(port, icon["src"])
        assert status == 200 and response.headers["Content-Type"] == "image/png" and body.startswith(b"\x89PNG")


def test_index_uses_the_same_chrome_as_a_page(home: Path, port: int) -> None:
    built_page(home)
    page = request(port, "/p/default/demo/")[1].decode()
    index = request(port, "/")[1].decode()
    for document in (page, index):
        assert '<header class="pk-header"><div class="pk-bar">' in document
        assert '<span class="pk-header-title">' in document
        assert "Made with <a href=\"https://github.com/ryanf9802/pagekit\"" in document and "window.pagekit" in document
        assert 'id="pk-export" class="pk-button" hidden' in document
    # Only the shared theme sizes the logo, and the index's own inputs are not state to copy.
    assert ".pk-header .pk-logo" not in index and ".pk-header .pk-wordmark" not in index
    assert '<div class="ix-controls" data-pk-ignore>' in index
    assert "<span>Updated " in page and "<span>Updated " not in index


def test_built_stamp_follows_a_rebuild(home: Path, port: int) -> None:
    page = built_page(home)
    status, body, _ = request(port, "/api/built/default/demo")
    first = json.loads(body)
    assert status == 200 and first["built"] and first["rev"]
    assert f'"built": "{first["built"]}"' in page.index.read_text(encoding="utf-8")
    page.content.write_text("<p>New words</p>")
    build_page(load_profile(), page)
    second = json.loads(request(port, "/api/built/default/demo")[1])
    assert second["rev"] != first["rev"]


def test_built_stamp_is_not_found_for_unknown_or_unbuilt_pages(home: Path, port: int) -> None:
    new_page(load_profile(), "draft", "Draft", "", "slots")
    assert request(port, "/api/built/default/draft")[0] == 404
    assert request(port, "/api/built/default/missing")[0] == 404
    assert request(port, "/api/built/saved/anything")[0] == 404


def test_pages_watch_for_a_rebuild_only_when_served(home: Path, port: int) -> None:
    built_page(home)
    page = request(port, "/p/default/demo/")[1].decode()
    assert "/api/built/" in page and "pk-reload" in page


def opened_file(home: Path) -> Path:
    return pages_root() / ".opened.json"


def head(port: int, path: str) -> int:
    connection = http.client.HTTPConnection("127.0.0.1", port)
    connection.request("HEAD", path)
    return connection.getresponse().status


def test_opening_a_page_records_the_time_and_changes_nothing_else(home: Path, port: int) -> None:
    page = built_page(home)
    before = (page.dir / "page.toml").read_text()
    status, _, _ = request(port, "/p/default/demo/")
    assert status == 200
    opened = json.loads(opened_file(home).read_text())
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", opened["default/demo"])
    assert (page.dir / "page.toml").read_text() == before
    listed = json.loads(request(port, "/api/pages")[1])
    assert listed[0]["opened"] == opened["default/demo"]


def test_only_a_browser_opening_the_page_counts_as_an_open(home: Path, port: int) -> None:
    built_page(home)
    assert head(port, "/p/default/demo/") == 200
    assert request(port, "/api/built/default/demo")[0] == 200
    assert request(port, "/p/default/demo/assets/a.png")[0] == 200
    assert not opened_file(home).exists()
    assert json.loads(request(port, "/api/pages")[1])[0]["opened"] == ""


def test_a_damaged_opened_file_does_not_break_serving(home: Path, port: int) -> None:
    built_page(home)
    opened_file(home).write_text("{not json", encoding="utf-8")
    assert request(port, "/p/default/demo/")[0] == 200
    assert json.loads(request(port, "/api/pages")[1])[0]["opened"] != ""
    opened_file(home).write_text("[1, 2]", encoding="utf-8")
    assert json.loads(request(port, "/api/pages")[1])[0]["opened"] == ""


def test_pruning_forgets_the_open_times_of_deleted_pages(home: Path, port: int) -> None:
    from pagekit.pages import prune_pages

    page = built_page(home)
    request(port, "/p/default/demo/")
    shutil.rmtree(page.dir)
    prune_pages(days=1)
    assert not opened_file(home).exists() or "default/demo" not in json.loads(opened_file(home).read_text())
