from __future__ import annotations

import re
from pathlib import Path

import pytest

from pagekit.pages import Page, PageError, build_page, new_page
from pagekit.profiles import Profile, ProfileError, init_profile, load_profile

SECTIONS = "".join(f"<h2>Part {n}</h2><p>text</p>" for n in range(1, 5))


def make(profile: Profile, body: str = SECTIONS, mode: str = "slots", toc: bool | None = None) -> Page:
    page, _ = new_page(profile, "demo", "Demo", "", mode, toc=toc)
    if mode == "slots":
        page.content.write_text(body, encoding="utf-8")
    build_page(profile, page)
    return page


def built(profile: Profile, body: str = SECTIONS, **kwargs) -> str:
    return make(profile, body, **kwargs).index.read_text(encoding="utf-8")


def links(document: str) -> list[str]:
    return re.findall(r'class="pk-toc-link pk-toc-l\d" href="#([^"]+)"', document)


def with_settings(profile: Profile, **settings) -> Profile:
    profile.config["contents"] = {**profile.config["contents"], **settings}
    return profile


def test_overlay_is_on_by_default_and_lists_the_headings(home: Path) -> None:
    document = built(load_profile())
    assert '<nav class="pk-toc pk-toc-right" aria-label="Contents"' in document
    assert links(document) == ["part-1", "part-2", "part-3", "part-4"]
    assert '<h2 id="part-1">' in document and document.count('class="pk-toc-tick') == 4
    assert "data-pk-toc" in document and ".pk-toc-card" in document


def test_fewer_headings_than_min_headings_leaves_it_out(home: Path) -> None:
    document = built(load_profile(), "<h2>One</h2><h2>Two</h2><h2>Three</h2>")
    assert "pk-toc-card" not in document.split("</style>")[-1] and "data-pk-toc" not in document.replace("[data-pk-toc]", "")
    assert "<h2>One</h2>" in document  # no ids are added for an overlay that is not built
    assert "data-pk-toc" in built(with_settings(load_profile(), **{"min-headings": 3}), "<h2>One</h2><h2>Two</h2><h2>Three</h2>")


def test_overlay_false_omits_markup_and_script(home: Path) -> None:
    document = built(with_settings(load_profile(), overlay=False))
    assert 'class="pk-toc ' not in document and "RAIL_FROM" not in document


def test_toc_false_page_omits_it_and_rebuild_keeps_that(home: Path) -> None:
    profile = load_profile()
    page = make(profile, toc=False)
    assert 'class="pk-toc ' not in page.index.read_text(encoding="utf-8")
    assert page.meta["toc"] is False
    build_page(profile, page)
    assert 'class="pk-toc ' not in page.index.read_text(encoding="utf-8")
    page, _ = new_page(profile, "demo", None, None, "slots", toc=True)
    build_page(profile, page)
    assert 'class="pk-toc ' in page.index.read_text(encoding="utf-8")


def test_page_toc_must_be_true_or_false(home: Path) -> None:
    profile = load_profile()
    page = make(profile)
    page.meta["toc"] = "no"
    with pytest.raises(PageError, match="toc must be true or false"):
        build_page(profile, page)


def test_max_level_and_no_contents_are_respected(home: Path) -> None:
    body = SECTIONS + "<h3>Deep</h3><h2 data-pk-no-contents>Hidden</h2><h4>Deeper</h4>"
    document = built(load_profile(), body)
    assert "deep" in links(document) and "hidden" not in links(document) and "deeper" not in links(document)
    assert "deeper" in links(built(with_settings(load_profile(), **{"max-level": 4}), body))
    assert "deep" not in links(built(with_settings(load_profile(), **{"max-level": 2}), body))


def test_side_and_title_settings(home: Path) -> None:
    document = built(with_settings(load_profile(), side="left", title="On this page"))
    assert "pk-toc-left" in document and 'aria-label="On this page"' in document and "On this page</p>" in document
    untitled = built(with_settings(load_profile(), title=""))
    assert 'class="pk-toc-title"' not in untitled and 'aria-label="Contents"' in untitled


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"overlay": "yes"}, "overlay must be true or false"),
        ({"side": "top"}, 'side must be "left" or "right"'),
        ({"max-level": 1}, "max-level must be a whole number from 2 to 6"),
        ({"max-level": 7}, "max-level must be a whole number from 2 to 6"),
        ({"min-headings": 0}, "min-headings must be a whole number of 1 or more"),
        ({"title": 3}, "title must be text"),
        ({"colour": "red"}, "unknown setting 'colour'"),
    ],
)
def test_invalid_settings_error_clearly(home: Path, settings: dict, message: str) -> None:
    with pytest.raises(ProfileError, match=message):
        make(with_settings(load_profile(), **settings))


def test_slot_is_honored_and_body_text_is_not_substituted(home: Path) -> None:
    folder = home / "slotted"
    init_profile(folder, "slotted", "builtin")
    (folder / "template.html").write_text(
        "<!doctype html><html><head>{{head}}</head><body><aside>{{contents}}</aside>"
        "<main><h1>{{title}}</h1>{{content}}</main>{{footer}}</body></html>",
        encoding="utf-8",
    )
    document = built(load_profile(override=str(folder)), SECTIONS + "<p>write {{contents}} here</p>")
    assert document.count('<nav class="pk-toc ') == 1
    assert "<aside><nav" in document and "write {{contents}} here" in document


def test_without_a_slot_it_goes_before_the_end_of_the_body(home: Path) -> None:
    document = built(load_profile(), SECTIONS + "<p>write {{contents}} here</p>")
    assert "write {{contents}} here" in document
    assert document.index('<nav class="pk-toc ') > document.index("pk-footer") and document.rindex("</body>") > document.index("data-pk-toc")


def test_free_mode_gets_it_only_where_the_page_has_the_slot(home: Path) -> None:
    profile = load_profile()
    page, _ = new_page(profile, "free", "Free", "", "free")
    page.content.write_text(
        "<!doctype html><html><head>{{head}}</head><body><main><h1>{{title}}</h1>" + SECTIONS + "</main>{{footer}}</body></html>",
        encoding="utf-8",
    )
    build_page(profile, page)
    assert 'class="pk-toc ' not in page.index.read_text(encoding="utf-8")
    page.content.write_text(page.content.read_text(encoding="utf-8").replace("</main>", "</main>{{contents}}"), encoding="utf-8")
    build_page(profile, page)
    document = page.index.read_text(encoding="utf-8")
    assert 'class="pk-toc ' in document and "part-1" in links(document)


def test_headings_can_carry_a_live_count(home: Path) -> None:
    body = '<h2 data-pk-count=".open:not(.done)" data-pk-count-label="open items">Waiting</h2>' + SECTIONS
    document = built(load_profile(), body)
    assert 'data-count=".open:not(.done)" data-count-label="open items"' in document
    assert document.count('class="pk-toc-count" hidden') == 1
    assert "data-count=" not in built(load_profile())


def test_overlay_does_not_move_sideways_when_it_changes_state(home: Path) -> None:
    css = (Path(__file__).parent.parent / "src/pagekit/profile_default/theme.css").read_text(encoding="utf-8")

    def rule(selector: str) -> str:
        return "".join(re.findall(rf"(?m)^{re.escape(selector)} \{{([^}}]*)\}}", css))

    assert re.search(r"(?<![\w-])width: var\(--pk-toc-tick-max, ", rule(".pk-toc-rail"))
    assert "width" not in rule(".pk-toc-tick.is-current")
    assert "width" not in re.search(r"transition:([^;]*);", rule(".pk-toc-tick")).group(1)
    for selector in (".pk-toc-card", ".pk-toc-right .pk-toc-card", ".pk-toc-left .pk-toc-card", ".pk-toc.is-open .pk-toc-card"):
        for x in re.findall(r"translate\(\s*([^,)]+)", rule(selector)):
            assert x.strip() in ("0", "0px"), f"{selector} slides sideways"
