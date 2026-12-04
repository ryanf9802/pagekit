"""The contents overlay: a slim rail of ticks at the edge of the page that opens a card of links to its headings.

Built from the same headings as <pk-contents> (tags.with_ids). A profile turns it off or configures it with a
[contents] table in profile.toml, and styles it in theme.css against the pk-toc classes below. toc.js, which
runs in the page, does the behavior: scroll tracking, opening and closing, and live counts.
"""

from __future__ import annotations

import html
from importlib import resources

from .profiles import ProfileError
from .tags import Heading

DEFAULTS: dict[str, object] = {"overlay": True, "side": "right", "max-level": 3, "min-headings": 4, "title": "Contents"}
SIDES = ("left", "right")
_ICON = '<i data-icon="list"></i>'


def _fail(key: str, rule: str, value: object) -> ProfileError:
    return ProfileError(f"profile.toml [contents]: {key} must be {rule}, not {value!r}")


def contents_settings(config: dict) -> dict:
    """The [contents] table with defaults filled in. A wrong value is an error that names the key."""
    table = config.get("contents", {})
    if not isinstance(table, dict):
        raise ProfileError("profile.toml: contents must be a table: write [contents] and then its settings")
    unknown = sorted(set(table) - set(DEFAULTS))
    if unknown:
        raise ProfileError(f"profile.toml [contents]: unknown setting {unknown[0]!r}: it takes {', '.join(sorted(DEFAULTS))}")
    settings = {**DEFAULTS, **table}
    if not isinstance(settings["overlay"], bool):
        raise _fail("overlay", "true or false", settings["overlay"])
    if settings["side"] not in SIDES:
        raise _fail("side", '"left" or "right"', settings["side"])
    level = settings["max-level"]
    if isinstance(level, bool) or not isinstance(level, int) or not 2 <= level <= 6:
        raise _fail("max-level", "a whole number from 2 to 6", level)
    minimum = settings["min-headings"]
    if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 1:
        raise _fail("min-headings", "a whole number of 1 or more", minimum)
    if not isinstance(settings["title"], str):
        raise _fail("title", "text", settings["title"])
    return settings


def _attr(value: str) -> str:
    return html.escape(value, quote=True)


def overlay_html(headings: list[Heading], settings: dict) -> str:
    """The overlay's markup and script, or nothing when the page has too few headings."""
    shown = [h for h in headings if 2 <= h.level <= settings["max-level"]]
    if not settings["overlay"] or len(shown) < settings["min-headings"]:
        return ""
    title = str(settings["title"])
    label = _attr(title or "Contents")
    # More headings are packed closer, so a long page's rail still fits.
    gap = 7 if len(shown) <= 24 else 4 if len(shown) <= 48 else 2
    ticks, links = [], []
    for heading in shown:
        level = min(heading.level, 6)
        ticks.append(f'<span class="pk-toc-tick pk-toc-l{level}"></span>')
        count = f' data-count="{_attr(heading.count)}"' if heading.count else ""
        count += f' data-count-label="{_attr(heading.count_label)}"' if heading.count and heading.count_label else ""
        badge = '<span class="pk-toc-count" hidden></span>' if heading.count else ""
        links.append(
            f'<li><a class="pk-toc-link pk-toc-l{level}" href="#{_attr(heading.id)}"{count}>'
            f'<span class="pk-toc-text">{html.escape(heading.text)}</span>{badge}</a></li>'
        )
    title_html = f'<p class="pk-toc-title">{html.escape(title)}</p>' if title else ""
    script = resources.files("pagekit").joinpath("static", "toc.js").read_text(encoding="utf-8")
    return (
        f'<nav class="pk-toc pk-toc-{settings["side"]}" aria-label="{label}" data-pk-toc data-pk-ignore '
        f'style="--pk-toc-gap:{gap}px">'
        f'<button type="button" class="pk-toc-rail" aria-label="{label}" aria-expanded="false" '
        f'aria-controls="pk-toc-card" aria-keyshortcuts="t">{"".join(ticks)}</button>'
        f'<button type="button" class="pk-toc-fab" aria-label="{label}" aria-expanded="false" '
        f'aria-controls="pk-toc-card">{_ICON}</button>'
        '<div class="pk-toc-scrim"></div>'
        f'<div class="pk-toc-card" id="pk-toc-card">{title_html}<ul class="pk-toc-list">{"".join(links)}</ul></div>'
        f"</nav>\n<script>\n{script}\n</script>"
    )
