"""Pages on disk: scaffold, build, check, pack, save, prune. The folder is the database."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import mimetypes
import os
import re
import shlex
import shutil
import socket
import subprocess
import threading
import time
import tomllib
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from importlib import resources
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .charts import ChartError, expand_charts
from .diagrams import DiagramError, expand_diagrams
from .icons import IconError, expand_icons, tab_icon_svg
from .images import add_image_sizes
from .library import consistency_warnings, library_css_for
from .tags import TagError, expand_tags, with_ids
from .toc import contents_settings, overlay_html
from .profiles import NAME_RE, RESERVED_NAMES, Profile

DEFAULT_PORT = 8766
DEFAULT_TTL_DAYS = 30.0
PRUNE_THROTTLE_SECONDS = 86400
SAVED_DIR = "saved"
FALLBACK_NAME_ATTRS = ("data-pk-name", "name", "id")
NON_FIELD_INPUTS = {"button", "submit", "reset", "image", "hidden", "password"}
GROUP_INPUTS = {"radio", "checkbox"}
ASSET_ATTR_RE = re.compile(r"""(\b(?:src|href|poster)=)(["'])(assets/[^"']+)\2""")
ASSET_URL_RE = re.compile(r"""url\((["']?)(assets/[^)"']+)\1\)""")
CSS_EXTERNAL_RE = re.compile(r"""(?:url\(\s*["']?|@import\s+["'])((?:https?:)?//[^)"'\s]+)""")
WIDE_FIXED_RE = re.compile(r"(?<![-\w])(?:min-)?width\s*:\s*(\d{3,})px")
PLACEHOLDER_RE = re.compile(r"\{\{(\w+)\}\}")
PHONE_WIDTH_PX = 390
CHECK_TIMEOUT_SECONDS = 120
MAX_CHECK_LINES = 40
COPY_ICON = (
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">'
    '<rect x="5.5" y="5.5" width="8" height="8" rx="1.5"/>'
    '<path d="M10.5 5.5v-2a1 1 0 0 0-1-1h-6a1 1 0 0 0-1 1v6a1 1 0 0 0 1 1h2"/></svg>'
)


class PageError(Exception):
    pass


def pages_root() -> Path:
    return Path(os.environ.get("PAGEKIT_HOME") or Path.home() / "pages").expanduser()


def ttl_days() -> float:
    try:
        return float(os.environ.get("PAGEKIT_TTL_DAYS", DEFAULT_TTL_DAYS))
    except ValueError:
        return DEFAULT_TTL_DAYS


def server_port() -> int:
    try:
        return int(os.environ.get("PAGEKIT_PORT", DEFAULT_PORT))
    except ValueError:
        return DEFAULT_PORT


def server_running(port: int | None = None) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.2)
        return sock.connect_ex(("127.0.0.1", port or server_port())) == 0


def server_settings_file() -> Path:
    return Path.home() / ".pagekit" / "server.toml"


def public_url() -> str:
    """The address another device reaches this server at, such as a private tailnet name."""
    try:
        return str(tomllib.loads(server_settings_file().read_text(encoding="utf-8")).get("public_url", "")).rstrip("/")
    except (OSError, tomllib.TOMLDecodeError):
        return ""


def set_public_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.netloc or parts.path.strip("/"):
        raise PageError(f"public URL must look like https://host, not {url!r}")
    path = server_settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"public_url = {json.dumps(url.rstrip('/'))}\n", encoding="utf-8")


def default_session() -> str:
    """Who made a page, shown on the index, for tools that set PAGEKIT_SESSION."""
    return " ".join(os.environ.get("PAGEKIT_SESSION", "").split())[:40]


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: str) -> float | None:
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def _display_date(value: str) -> str:
    stamp = _parse_iso(value)
    return datetime.fromtimestamp(stamp).strftime("%m/%d/%Y") if stamp else ""


@dataclass
class Page:
    dir: Path
    meta: dict

    @property
    def slug(self) -> str:
        return self.meta["slug"]

    @property
    def profile(self) -> str:
        return self.meta["profile"]

    @property
    def content(self) -> Path:
        return self.dir / "content.html"

    @property
    def index(self) -> Path:
        return self.dir / "index.html"

    @property
    def assets(self) -> Path:
        return self.dir / "assets"

    @property
    def url_path(self) -> str:
        return f"/p/{self.profile}/{self.slug}/"

    def url(self) -> str:
        """The link to give people: the private address once set up, otherwise localhost."""
        return f"{public_url() or f'http://localhost:{server_port()}'}{self.url_path}"

    def write_meta(self) -> None:
        lines = []
        for key, value in self.meta.items():
            rendered = str(value).lower() if isinstance(value, bool) else json.dumps(value)
            lines.append(f"{key} = {rendered}")
        (self.dir / "page.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def expires_at(self) -> float | None:
        ttl = ttl_days()
        updated = _parse_iso(self.meta.get("updated", ""))
        if ttl <= 0 or self.meta.get("pinned") or updated is None:
            return None
        return updated + ttl * 86400

    def to_json(self, opened: dict[str, str] | None = None) -> dict:
        opened = load_opened() if opened is None else opened
        return {
            "slug": self.slug,
            "profile": self.profile,
            "title": self.meta.get("title", self.slug),
            "summary": self.meta.get("summary", ""),
            "updated": self.meta.get("updated", ""),
            "opened": opened.get(f"{self.profile}/{self.slug}", ""),
            "session": self.meta.get("session", ""),
            "pinned": bool(self.meta.get("pinned")),
            "expires": self.expires_at(),
            "built": self.index.is_file(),
            "url": self.url_path,
            "path": str(self.index),
        }


def _validate_slug(slug: str) -> None:
    if not NAME_RE.match(slug):
        raise PageError(f"invalid slug {slug!r}: use lowercase letters, digits, and hyphens")


def _page_dir(profile_name: str, slug: str) -> Path:
    return pages_root() / profile_name / slug


def load_page_dir(directory: Path) -> Page:
    try:
        return Page(directory, tomllib.loads((directory / "page.toml").read_text(encoding="utf-8")))
    except FileNotFoundError as exc:
        raise PageError(f"no page at {directory}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise PageError(f"{directory}/page.toml: {exc}") from exc


def load_page(profile: Profile, slug: str) -> Page:
    _validate_slug(slug)
    return load_page_dir(_page_dir(profile.name, slug))


_SLOTS_SCAFFOLD = """<!-- Page body only. The profile adds the header, title, theme, and footer.
     The title is already the page's <h1>, so start at <h2>. -->
<section class="pk-section">
  <h2>Section</h2>
  <p>Content goes here.</p>
</section>
"""

_FREE_SCAFFOLD = """<!doctype html>
<html lang="en">
<head>
{{head}}
</head>
<body>
<main class="pk-main">
  <h1>{{title}}</h1>
</main>
{{footer}}
</body>
</html>
"""


def new_page(
    profile: Profile,
    slug: str,
    title: str | None,
    summary: str | None,
    mode: str,
    icon: str | None = None,
    toc: bool | None = None,
) -> tuple[Page, bool]:
    """Create a page, or return the existing one so an update stays at the same path.

    `icon` names the page's own tab icon. None leaves it as it is, and an empty string goes back to the profile's.
    `toc` False leaves the contents overlay off this page, True puts it back, and None leaves it as it is.
    """
    _validate_slug(slug)
    if icon:
        try:
            tab_icon_svg(icon, _INK_LIGHT, _INK_DARK)
        except IconError as exc:
            raise PageError(f"--icon: {exc}") from exc
    directory = _page_dir(profile.name, slug)
    if (directory / "page.toml").is_file():
        page = load_page_dir(directory)
        if title:
            page.meta["title"] = title
        if summary is not None:
            page.meta["summary"] = summary
        if icon is not None:
            if icon:
                page.meta["icon"] = icon
            else:
                page.meta.pop("icon", None)
        if toc is False:
            page.meta["toc"] = False
        elif toc:
            page.meta.pop("toc", None)
        page.meta["updated"] = _now_iso()
        page.write_meta()
        return page, False
    if not title:
        raise PageError("a new page needs --title")
    (directory / "assets").mkdir(parents=True, exist_ok=True)
    now = _now_iso()
    page = Page(
        directory,
        {
            "slug": slug,
            "title": title,
            "summary": summary or "",
            "profile": profile.name,
            "mode": mode,
            "created": now,
            "updated": now,
            "session": default_session(),
            "pinned": False,
            **({"icon": icon} if icon else {}),
            **({"toc": False} if toc is False else {}),
        },
    )
    page.write_meta()
    page.content.write_text(_FREE_SCAFFOLD if mode == "free" else _SLOTS_SCAFFOLD, encoding="utf-8")
    return page, True


def _asset_text(name: str) -> str:
    return resources.files("pagekit").joinpath("static", name).read_text(encoding="utf-8")


def _data_uri(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"


def logo_html(profile: Profile, brand: str) -> str:
    logo = profile.brand_file("logo.svg")
    dark = profile.brand_file("logo-dark.svg")
    wordmark = profile.brand_file("wordmark.svg")
    parts = []
    if logo:
        alt = "" if wordmark else html.escape(brand)
        source = f'<source media="screen and (prefers-color-scheme: dark)" srcset="{_data_uri(dark)}">' if dark else ""
        parts.append(f'<picture>{source}<img class="pk-logo" src="{_data_uri(logo)}" alt="{alt}"></picture>')
    if wordmark:
        parts.append(f'<img class="pk-wordmark" src="{_data_uri(wordmark)}" alt="{html.escape(brand)}">')
    print_logo = profile.brand_file("logo-print.png")
    if print_logo:
        parts.append(f'<img class="pk-logo-print" src="{_data_uri(print_logo)}" alt="{html.escape(brand)}">')
    return "".join(parts)


_INK_LIGHT, _INK_DARK = "#1b1b1f", "#e5e5ea"
_COLOR_RE = re.compile(r"^(#[0-9a-fA-F]{3,8}|[a-z]+\([0-9a-zA-Z.,%\s/-]+\))$")


def _accent_colors(theme: str) -> tuple[str, str]:
    """The theme's accent in light and in dark, where the last declaration wins in each, for a tab icon's ink."""
    css = re.sub(r"/\*.*?\*/", "", theme, flags=re.DOTALL)
    outside: list[str] = []
    dark: list[str] = []
    depth, last, opened = 0, 0, 0
    for index, char in enumerate(css):
        if char == "{":
            if depth == 0:
                opened = index
            depth += 1
        elif char == "}" and depth:
            depth -= 1
            if depth == 0:
                prelude = css[last:opened].strip()
                body = css[opened + 1 : index]
                if prelude.startswith("@media") and "prefers-color-scheme: dark" in prelude:
                    dark.append(body)
                else:
                    outside.append(f"{prelude} {{{body}}}")
                last = index + 1

    def accent(parts: list[str]) -> str | None:
        found = re.findall(r"--pk-accent\s*:\s*([^;}]+)", "\n".join(parts))
        value = found[-1].strip() if found else ""
        return value if _COLOR_RE.match(value) else None

    light = accent(outside)
    return light or _INK_LIGHT, accent(dark) or (light or _INK_DARK)


def _favicon_html(profile: Profile, icon: str = "") -> str:
    """The tab icon: the page's own Lucide icon in the profile's accent, else the profile's logo."""
    if icon:
        light, dark = _accent_colors(profile.theme())
        svg = tab_icon_svg(icon, light, dark)
        return f'<link rel="icon" href="data:image/svg+xml;base64,{base64.b64encode(svg.encode()).decode()}">'
    logo = profile.brand_file("favicon.svg") or profile.brand_file("logo.svg")
    return f'<link rel="icon" href="{_data_uri(logo)}">' if logo else ""


def _render(template: str, values: dict[str, str]) -> str:
    # One pass, so "{{...}}" inside page content is left as written.
    return PLACEHOLDER_RE.sub(lambda m: values.get(m.group(1), m.group(0)), template)


def _head_html(
    profile: Profile, title: str, meta: dict[str, str], component_css: str = "", extra: str = "", icon: str = ""
) -> str:
    meta_json = json.dumps(meta).replace("<", "\\u003c")
    # After the styles, so a saved choice of light or dark applies before the page is first drawn.
    theme_toggle = profile.config.get("theme_toggle", True) is not False
    theme_script = f"<script>\n{_asset_text('theme.js')}\n</script>" if theme_toggle else ""
    return "\n".join(
        part
        for part in (
            '<meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">',
            f"<title>{title}</title>",
            _favicon_html(profile, icon),
            f'<script type="application/json" id="pagekit-meta">{meta_json}</script>',
            profile.concat("head.html"),
            f"<style>\n{profile.fonts()}\n{profile.theme()}\n{component_css}\n</style>",
            theme_script,
            extra,
        )
        if part
    )


REPO_URL = "https://github.com/ryanf9802/pagekit"


def _footer_text_html(text: str) -> str:
    """Escape the footer text, linking the word pagekit to the repo."""
    escaped = html.escape(text)
    link = f'<a href="{REPO_URL}" target="_blank" rel="noopener">pagekit</a>'
    return re.sub(r"\bpagekit\b", link, escaped, count=1)


def _footer_html(profile: Profile, updated: str = "", version: str = "") -> str:
    footer_text = str(profile.config.get("footer", ""))
    copyright_holder = str(profile.config.get("copyright", ""))
    copyright_html = f"<span>&copy; {html.escape(copyright_holder)}</span>" if copyright_holder else ""
    updated_html = f"<span>Updated {_display_date(updated)}</span>" if updated else ""
    # The number alone, so it reads the same under any brand. A profile can leave it out.
    show_version = version and version != UNKNOWN_VERSION and profile.config.get("version_stamp", True) is not False
    version_html = f"<span>v{html.escape(version)}</span>" if show_version else ""
    # The button stays hidden until export.js finds something to copy.
    return (
        '<footer class="pk-footer" data-pk-ignore>\n'
        '<div class="pk-bar"><div class="pk-footer-meta">'
        f"<span>{_footer_text_html(footer_text)}</span>"
        f"{copyright_html}"
        f"{updated_html}{version_html}</div>\n"
        '<span id="pk-export-status" class="pk-visually-hidden" role="status"></span>\n'
        f'<button type="button" id="pk-export" class="pk-button" hidden>{COPY_ICON}'
        '<span id="pk-export-label">Copy state</span></button></div>\n'
        '</footer>\n<div class="pk-print-spacer" aria-hidden="true"><div></div></div>'
        f"\n<script>\n{_asset_text('export.js')}\n</script>"
    )


def _shell_values(
    profile: Profile, head: str, title: str, summary: str, updated: str = "", version: str = ""
) -> dict[str, str]:
    brand = str(profile.config.get("brand", ""))
    return {
        "head": head,
        "footer": _footer_html(profile, updated, version),
        "title": title,
        "summary": summary,
        "brand": html.escape(brand),
        "logo": logo_html(profile, brand),
        "contents": "",
    }


def _fill_template(profile: Profile, values: dict[str, str], content: str) -> str:
    # Content goes in last so its own "{{...}}" text is left as written.
    marker = "\x00pagekit-content\x00"
    template = profile.read("template.html")
    if values.get("contents") and "{{contents}}" not in template:
        # A template with no slot for the contents overlay gets it at the end of the body.
        end = template.rfind("</body>")
        template = f"{template[:end]}{{{{contents}}}}\n{template[end:]}" if end >= 0 else f"{template}\n{{{{contents}}}}"
    return _render(template, {**values, "content": marker}).replace(marker, content)


def render_index(profile: Profile) -> str:
    """The index, in the same shell as any page built with this profile."""
    title = "Your pages"
    meta = {"slug": "index", "title": title, "profile": profile.name, "rev": ""}
    head = _head_html(profile, "pagekit", meta, extra=_asset_text("index-head.html"))
    values = _shell_values(profile, head, title, '<p class="pk-summary" id="count"></p>')
    return expand_icons(_fill_template(profile, values, _asset_text("index.html")), profile)


UNKNOWN_VERSION = "unknown"


def build_version() -> str:
    """The pagekit version a build is made with, as `pagekit --version` prints it."""
    from .update import installed_version  # update.py imports this module, so it cannot be loaded at the top

    return str(installed_version())


def build_page(profile: Profile, page: Page) -> None:
    built = _now_iso()
    version = build_version()
    page.meta["updated"] = built
    page.meta["profile"] = profile.name
    # Read back when generating a PDF, which has only the page to go on.
    page.meta.pop("pdf_margin", None)
    if profile.config.get("pdf_margin"):
        page.meta["pdf_margin"] = str(profile.config["pdf_margin"])
    page.write_meta()
    title = html.escape(page.meta.get("title", page.slug))
    summary = page.meta.get("summary", "")
    export_meta = {
        "slug": page.slug,
        "title": page.meta.get("title", page.slug),
        "profile": profile.name,
        "source": str(page.index),
        "built": built,
        # Which pagekit made this page, so a later update can tell it is stale.
        "version": version,
        # Keys saved answers: a style-only rebuild keeps them, a content change resets them.
        "rev": hashlib.sha256(page.content.read_bytes()).hexdigest()[:12],
    }
    if profile.config.get("interactive", True) is False:
        export_meta["readonly"] = True
    source = add_image_sizes(page.content.read_text(encoding="utf-8"), page.dir)
    if error := raw_tag_error(source):
        raise PageError(f"{page.content}: {error}")
    try:
        source = expand_tags(source)
    except TagError as exc:
        raise PageError(str(exc)) from exc
    try:
        head = _head_html(profile, title, export_meta, library_css_for(source, profile), icon=page.meta.get("icon", ""))
    except IconError as exc:
        raise PageError(f"{page.dir / 'page.toml'}: icon: {exc}") from exc
    summary_html = f'<p class="pk-summary">{html.escape(summary)}</p>' if summary else ""
    values = _shell_values(profile, head, title, summary_html, built, version)
    settings = contents_settings(profile.config)
    on = page.meta.get("toc", True)
    if not isinstance(on, bool):
        raise PageError(f"{page.dir / 'page.toml'}: toc must be true or false, not {on!r}")
    if on and settings["overlay"]:
        with_links, headings = with_ids(source)
        values["contents"] = overlay_html(headings, settings)
        # Headings get ids only when the overlay links to them.
        if values["contents"]:
            source = with_links
    if page.meta.get("mode") == "free":
        for required in ("{{head}}", "{{footer}}"):
            if required not in source:
                raise PageError(f"{page.content}: a free-mode page must contain {required}")
        document = _render(source, values)
    else:
        document = _fill_template(profile, values, source)
    try:
        document = expand_diagrams(document, page.dir, profile.fonts(), profile.theme())
        document = expand_charts(document, page.dir)
        document = expand_icons(document, profile)
    except (DiagramError, ChartError, IconError) as exc:
        raise PageError(str(exc)) from exc
    page.index.write_text(document, encoding="utf-8")


_HTML_ELEMENTS = frozenset(
    """a abbr acronym address area article aside audio b base bdi bdo big blockquote body br button canvas caption center
    cite code col colgroup data datalist dd del details dfn dialog dir div dl dt em embed fieldset figcaption figure font
    footer form frame frameset h1 h2 h3 h4 h5 h6 head header hgroup hr html i iframe img input ins kbd label legend li link
    main map mark menu meta meter nav noscript object ol optgroup option output p param picture pre progress q rp rt ruby s
    samp script search section select slot small source span strike strong style sub summary sup table tbody td textarea
    tfoot th thead time title tr track tt u ul var video wbr""".split()
)
# Allowed once the page has an inline <svg>: its shapes, and MathML.
_SVG_ELEMENTS = frozenset(
    """svg g defs desc title symbol use path rect circle ellipse line polyline polygon text tspan textpath image marker
    mask pattern clippath lineargradient radialgradient stop filter fe foreignobject switch view style a math mrow mi mo
    mn msup msub mfrac msqrt mtext mspace mtable mtr mtd semantics annotation""".split()
)


class _RawTagFinder(HTMLParser):
    """Finds the first start tag a browser would read as a real element that never closes."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: tuple[int, str, str] | None = None
        self.svg = False

    def handle_starttag(self, tag, attrs):
        self.svg = self.svg or tag == "svg"
        known = tag in _HTML_ELEMENTS or "-" in tag or (self.svg and (tag in _SVG_ELEMENTS or tag.startswith("fe")))
        if (tag == "template" or not known) and not self.found:
            self.found = (self.getpos()[0], tag, self.get_starttag_text() or "")


def raw_tag_error(source: str) -> str | None:
    """A message for text such as `<template ID from the fields panel>` or `<uuid>`, which the browser parses as a tag."""
    finder = _RawTagFinder()
    finder.feed(source)
    finder.close()
    if not finder.found:
        return None
    line, _, text = finder.found
    text = text if len(text) <= 80 else text[:77] + "..."
    return (
        f"line {line}: `{text}` is read as an HTML tag and swallows the rest of the page; "
        "write &lt; and &gt; to show it as text"
    )


# Not what a reader sees as page content: comments, scripts, styles, the head, the footer, and the header bar.
_HIDDEN_BLOCK_RE = re.compile(
    r"<!--.*?-->|<(script|style|head)\b.*?</\1\s*>|<(footer|header)\b[^>]*\bpk-\2\b.*?</\2\s*>", re.DOTALL | re.IGNORECASE
)
_ANY_TAG_RE = re.compile(r"<[^>]*>")


class _Scanner(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.has_viewport = False
        self.in_title = False
        self.in_style = False
        self.styles: list[str] = []
        self.external: list[str] = []
        self.unnamed: list[str] = []
        self.singles: dict[str, int] = {}
        self.asset_refs: set[str] = set()
        self.export_button = False

    def handle_starttag(self, tag, attrs):
        attr = {key: (value or "") for key, value in attrs}
        if tag == "title":
            self.in_title = True
        elif tag == "style":
            self.in_style = True
        elif tag == "meta" and attr.get("name") == "viewport":
            self.has_viewport = True
        elif tag == "button" and attr.get("id") == "pk-export":
            self.export_button = True
        for key in ("src", "href", "poster"):
            if attr.get(key, "").startswith("assets/"):
                self.asset_refs.add(unquote(attr[key].split("#")[0].split("?")[0]))
        ref = ""
        if tag in {"script", "img", "video", "audio", "source", "iframe", "embed"}:
            ref = attr.get("src", "")
        elif tag == "link" and "stylesheet" in attr.get("rel", ""):
            ref = attr.get("href", "")
        if ref and (urlsplit(ref).netloc or ref.startswith("//")):
            self.external.append(ref)
        self._scan_control(tag, attr)

    def _scan_control(self, tag: str, attr: dict[str, str]) -> None:
        kind = attr.get("type", "text").lower()
        is_input = tag == "input" and kind not in NON_FIELD_INPUTS
        editable = "contenteditable" in attr and attr["contenteditable"].lower() != "false"
        if not (is_input or tag in {"select", "textarea"} or editable) or "data-pk-ignore" in attr:
            return
        name = next((attr[key] for key in FALLBACK_NAME_ATTRS if attr.get(key)), "")
        if not name:
            self.unnamed.append(f"<{tag}>" + (f' labelled "{attr["placeholder"]}"' if attr.get("placeholder") else ""))
        elif not (tag == "input" and kind in GROUP_INPUTS):
            self.singles[name] = self.singles.get(name, 0) + 1

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        elif tag == "style":
            self.in_style = False

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif self.in_style:
            self.styles.append(data)


@dataclass
class CheckResult:
    errors: list[str]
    warnings: list[str]
    # The profile's own check refused the page, so a build keeps the last good version.
    hook_failed: bool = False

    @property
    def ok(self) -> bool:
        return not self.errors


def run_profile_check(profile: Profile, page: Page) -> list[str]:
    """The profile's own check, if it names one. It runs without a shell, on every build and check."""
    command = profile.config.get("checks", {}).get("command")
    if not command:
        return []
    if not isinstance(command, list) or not all(isinstance(part, str) for part in command):
        return ['profile check: [checks] command must be a list, like ["python3", "lint.py"]']
    try:
        result = subprocess.run(
            [*(part.replace("{profile}", str(profile.checks_layer())) for part in command), str(page.index), str(page.dir)],
            cwd=page.dir,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=CHECK_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [f"profile check could not run: {exc}"]
    if result.returncode == 0:
        return []
    lines = [line for line in f"{result.stdout}\n{result.stderr}".splitlines() if line.strip()]
    shown = lines[:MAX_CHECK_LINES]
    if len(lines) > len(shown):
        shown.append(f"... and {len(lines) - len(shown)} more lines")
    return [f"profile check: {line}" for line in shown] or [f"profile check failed with exit code {result.returncode}"]


def _banned_wording(profile: Profile, page: Page) -> list[str]:
    """The profile's [[banned]] list, checked against the built page, so diagram text counts. Line numbers are kept."""
    rules = profile.config.get("banned", [])
    if not rules:
        return []
    keep_lines = lambda match: "\n" * match.group(0).count("\n")  # noqa: E731
    text = _HIDDEN_BLOCK_RE.sub(keep_lines, page.index.read_text(encoding="utf-8"))
    text = _ANY_TAG_RE.sub(keep_lines, text)
    errors = []
    for rule in rules:
        pattern = str(rule.get("pattern", ""))
        flags = 0 if rule.get("case_sensitive") else re.IGNORECASE
        try:
            compiled = re.compile(pattern, flags)
        except re.error as exc:
            errors.append(f"invalid banned pattern {pattern!r} in the profile: {exc}")
            continue
        why = str(rule.get("why", "")).strip()
        for number, line in enumerate(text.splitlines(), 1):
            for match in compiled.finditer(html.unescape(line)):
                detail = f" ({why})" if why else ""
                errors.append(f"banned wording {match.group(0)!r} on line {number} of index.html{detail}")
    return errors


def check_page(profile: Profile, page: Page) -> CheckResult:
    """The mechanical gate. Phone-width layout needs a browser, so that stays a warning."""
    errors: list[str] = []
    warnings: list[str] = []
    if not page.index.is_file():
        return CheckResult([f"not built: run pagekit build {page.slug}"], [])
    if page.content.stat().st_mtime > page.index.stat().st_mtime:
        errors.append(f"stale: content.html changed after the last build, run pagekit build {page.slug}")
    if error := raw_tag_error(page.content.read_text(encoding="utf-8")):
        errors.append(f"content.html {error}")
    document = page.index.read_text(encoding="utf-8")
    scan = _Scanner()
    scan.feed(document)
    style_text = "\n".join(scan.styles)

    if not scan.title.strip():
        errors.append("missing <title>")
    if not scan.has_viewport:
        errors.append("missing viewport meta")
    if "prefers-color-scheme: dark" not in style_text:
        errors.append("no dark-mode styles: the profile theme is not in the page")
    if not (scan.export_button and "pagekit-meta" in document and "window.pagekit" in document):
        errors.append("export button or script missing")
    footer_text = _footer_text_html(str(profile.config.get("footer", "")))
    if footer_text and footer_text not in document:
        errors.append(f"required footer text missing: {footer_text}")

    allowed = {str(host).lower() for host in profile.config.get("allowed_hosts", [])}
    external = scan.external + CSS_EXTERNAL_RE.findall(style_text)
    for ref in external:
        if urlsplit(ref if "//" in ref else f"//{ref}").netloc.lower() not in allowed:
            errors.append(f"external resource not in allowed_hosts: {ref}")

    if profile.config.get("ascii_only", True):
        for number, line in enumerate(document.splitlines(), 1):
            if not line.isascii():
                bad = next(ch for ch in line if not ch.isascii())
                errors.append(f"non-ASCII character {bad!r} on line {number} of index.html")
                break

    warnings.extend(profile.brand_warnings())
    errors.extend(_banned_wording(profile, page))
    if profile.config.get("interactive", True) is False and (scan.unnamed or scan.singles):
        warnings.append("form controls on a read-only page: this profile sets interactive = false, so answers cannot be copied")
    for control in scan.unnamed:
        errors.append(f"{control} has no name or id, so it cannot be exported")
    for name, count in scan.singles.items():
        if count > 1:
            errors.append(f"{count} controls share the name {name!r}, so the export would lose answers")

    for ref in sorted(scan.asset_refs | {m[1] for m in ASSET_URL_RE.findall(style_text)}):
        if not (page.dir / ref).is_file():
            errors.append(f"missing asset: {ref}")
    if page.assets.is_dir():
        decoded = unquote(document)
        for path in sorted(page.assets.rglob("*")):
            relative = path.relative_to(page.dir).as_posix()
            if path.is_file() and relative not in decoded:
                errors.append(f"unused asset: {relative}")

    for width in WIDE_FIXED_RE.findall(style_text + document):
        if int(width) > PHONE_WIDTH_PX:
            warnings.append(f"fixed width of {width}px may scroll sideways on a phone")
            break
    if page.meta.get("mode") != "free":
        warnings.extend(consistency_warnings(profile, page.content.read_text(encoding="utf-8")))
    warnings.extend(profile.machine_path_warnings())
    hook_errors = run_profile_check(profile, page)
    return CheckResult(errors + hook_errors, warnings, hook_failed=bool(hook_errors))


def answers_script(state: dict | None) -> str:
    """Answers held in the reader's browser, handed to a copy that has no storage of its own (a PDF, a download).
    Each copy gets its own id, so two downloaded copies opened from the same folder keep their answers apart."""
    if state is None:
        return ""
    payload = json.dumps(state).replace("<", "\\u003c")
    return f'<script>window.pagekitAnswers = {payload}; window.pagekitCopy = "{uuid.uuid4().hex}";</script>'


def packed_document(page: Page, state: dict | None = None) -> str:
    """The built page as one self-contained document, assets as data URIs, with any answers carried in."""
    if not page.index.is_file():
        raise PageError(f"not built: run pagekit build {page.slug}")
    assets_root = page.assets.resolve()

    def uri(ref: str) -> str | None:
        path = (page.dir / unquote(ref.split("#")[0].split("?")[0])).resolve()
        if not path.is_relative_to(assets_root) or not path.is_file():
            return None
        return _data_uri(path)

    def replace_attr(match: re.Match) -> str:
        data = uri(match.group(3))
        return f"{match.group(1)}{match.group(2)}{data}{match.group(2)}" if data else match.group(0)

    def replace_url(match: re.Match) -> str:
        data = uri(match.group(2))
        return f'url("{data}")' if data else match.group(0)

    document = ASSET_URL_RE.sub(replace_url, ASSET_ATTR_RE.sub(replace_attr, page.index.read_text(encoding="utf-8")))
    script = answers_script(state)
    return document.replace("</head>", f"{script}\n</head>", 1) if script else document


def pack_page(page: Page) -> Path:
    """One self-contained HTML file with assets as data URIs, for sharing."""
    document = packed_document(page)
    if page.content.stat().st_mtime > page.index.stat().st_mtime:
        raise PageError(f"stale: content.html changed after the last build, run pagekit build {page.slug}")
    target = page.dir / f"{page.slug}.pack.html"
    target.write_text(document, encoding="utf-8")
    return target


def send_page(profile: Profile, page: Page) -> str:
    """Pack the page and hand it to the command the profile names, run without a shell."""
    command = profile.config.get("send", {}).get("command")
    if not command:
        raise PageError("this profile has no [send] command: set one in profile.toml, or share the file from pagekit pack")
    packed = pack_page(page)
    named = packed.with_name(f"{page.slug}.html")
    shutil.copyfile(packed, named)
    values = {"{file}": str(named), "{slug}": page.slug, "{title}": page.meta.get("title", page.slug)}

    def filled(argument: str) -> str:
        for placeholder, value in values.items():
            argument = argument.replace(placeholder, value)
        return argument

    try:
        result = subprocess.run(
            [filled(str(argument)) for argument in command],
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise PageError(f"send command could not run: {exc}") from exc
    finally:
        named.unlink(missing_ok=True)
    if result.returncode != 0:
        raise PageError(f"send command failed: {result.stderr.strip()}")
    return result.stdout.strip()


def _save_dir(profile: Profile) -> Path:
    save = profile.config.get("save", {})
    if save.get("root_command"):
        # Runs only on an explicit save, without a shell, from the profile you chose to use.
        result = subprocess.run(shlex.split(str(save["root_command"])), capture_output=True, text=True, encoding="utf-8", errors="replace")
        root = result.stdout.strip()
        if result.returncode != 0 or not root:
            raise PageError(f"save.root_command failed: {result.stderr.strip() or 'no output'}")
        base = Path(root)
    elif save.get("root"):
        base = Path(str(save["root"])).expanduser()
    else:
        base = pages_root() / SAVED_DIR
    return base / str(save.get("subdir", ""))


def _embedded_meta(path: Path) -> dict | None:
    """The metadata a built page carries in its head, or None when there is none."""
    with path.open(encoding="utf-8", errors="replace") as handle:
        head = handle.read(8192)
    match = re.search(r'id="pagekit-meta">(.*?)</script>', head)
    if not match:
        return None
    try:
        meta = json.loads(match.group(1))
    except ValueError:
        return None
    return meta if isinstance(meta, dict) else None


def _embedded_identity(path: Path) -> tuple[str, str] | None:
    """The (profile, slug) a packed page was built from, read from its head."""
    meta = _embedded_meta(path)
    return None if meta is None else (meta.get("profile", ""), meta.get("slug", ""))


def stale_pages(current: str) -> list[Page]:
    """Built pages made with another pagekit version than `current`, including pages built before versions were stamped."""
    if current == UNKNOWN_VERSION:
        return []
    stale = []
    for page in iter_pages():
        meta = _embedded_meta(page.index) if page.index.is_file() else None
        if meta is not None and meta.get("version") != current:
            stale.append(page)
    return stale


def built_stamp(index: Path) -> dict[str, str] | None:
    """When a built page was built and a fingerprint of its content, which an open copy compares against."""
    meta = _embedded_meta(index) if index.is_file() else None
    if meta is None:
        return None
    return {"built": str(meta.get("built", "")), "rev": str(meta.get("rev", ""))}


@dataclass
class SaveResult:
    path: Path
    instructions: str


def save_page(profile: Profile, page: Page) -> SaveResult:
    """Copy the packed page somewhere prune never looks, and pin the working copy."""
    result = check_page(profile, page)
    if not result.ok:
        raise PageError("fix these before saving:\n  " + "\n  ".join(result.errors))
    packed = pack_page(page)
    directory = _save_dir(profile)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{page.slug}.html"
    if target.exists() and _embedded_identity(target) != (page.profile, page.slug):
        raise PageError(f"{target} already exists and is a different page: rename the slug")
    shutil.copyfile(packed, target)
    page.meta["pinned"] = True
    page.write_meta()
    template = profile.read("SAVE.md")
    instructions = _render(
        template,
        {
            "file": target.name,
            "path": str(target),
            "title": page.meta.get("title", page.slug),
            "summary": page.meta.get("summary", ""),
            "url": page.url(),
            "content": str(page.content),
            "profile": profile.name,
        },
    )
    return SaveResult(target, instructions.strip())


def iter_pages() -> list[Page]:
    root = pages_root()
    if not root.is_dir():
        return []
    pages = []
    for profile_dir in sorted(root.iterdir()):
        if profile_dir.name in RESERVED_NAMES or not profile_dir.is_dir() or profile_dir.is_symlink():
            continue
        for directory in sorted(profile_dir.iterdir()):
            if directory.is_dir() and not directory.is_symlink() and (directory / "page.toml").is_file():
                try:
                    pages.append(load_page_dir(directory))
                except PageError:
                    continue
    pages.sort(key=lambda p: p.meta.get("updated", ""), reverse=True)
    return pages


_OPENED_FILE = ".opened.json"
_opened_lock = threading.Lock()


def load_opened() -> dict[str, str]:
    """When each page was last opened in a browser, keyed "profile/slug". A missing or damaged file reads as empty."""
    try:
        data = json.loads((pages_root() / _OPENED_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(data, dict) else {}


def _write_opened(opened: dict[str, str]) -> None:
    root = pages_root()
    root.mkdir(parents=True, exist_ok=True)
    temp = root / f"{_OPENED_FILE}.{os.getpid()}.tmp"
    temp.write_text(json.dumps(opened, indent=1, sort_keys=True), encoding="utf-8")
    temp.replace(root / _OPENED_FILE)


def record_open(profile: str, slug: str) -> None:
    """Note that a page was opened now. This never touches the page, so it does not change `updated` or the expiry."""
    try:
        with _opened_lock:
            opened = load_opened()
            opened[f"{profile}/{slug}"] = _now_iso()
            _write_opened(opened)
    except OSError:
        pass


def forget_opened() -> None:
    """Drop the open times of pages that no longer exist."""
    try:
        with _opened_lock:
            opened = load_opened()
            kept = {k: v for k, v in opened.items() if (pages_root() / k / "page.toml").is_file() or (pages_root() / f"{k}.html").is_file()}
            if kept != opened:
                _write_opened(kept)
    except OSError:
        pass


def list_saved() -> list[dict]:
    """Copies under the saved folder of the pages root. Saves elsewhere stay listed through their pin."""
    folder = pages_root() / SAVED_DIR
    if not folder.is_dir():
        return []
    saved = []
    opened = load_opened()
    for path in sorted(folder.glob("*.html"), key=lambda p: p.stat().st_mtime, reverse=True):
        with path.open(encoding="utf-8", errors="replace") as handle:
            match = re.search(r"<title>(.*?)</title>", handle.read(8192))
        saved.append(
            {
                "slug": path.stem,
                "profile": SAVED_DIR,
                "title": html.unescape(match.group(1)) if match else path.stem,
                "summary": "",
                "updated": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "opened": opened.get(f"{SAVED_DIR}/{path.stem}", ""),
                "session": "",
                "pinned": True,
                "expires": None,
                "built": True,
                "url": f"/saved/{path.name}",
                "path": str(path),
            }
        )
    return saved


def prune_pages(days: float | None = None, dry_run: bool = False) -> list[Path]:
    """Delete unpinned pages not updated for the TTL. Only page folders are ever touched."""
    ttl = ttl_days() if days is None else days
    if ttl <= 0:
        return []
    cutoff = time.time() - ttl * 86400
    removed = []
    for page in iter_pages():
        updated = _parse_iso(page.meta.get("updated", ""))
        if page.meta.get("pinned") or updated is None or updated >= cutoff:
            continue
        removed.append(page.dir)
        if not dry_run:
            shutil.rmtree(page.dir)
    if not dry_run:
        forget_opened()
    return removed


def prune_if_due() -> None:
    """Expiry must work with no server running, so normal commands run it about once a day."""
    root = pages_root()
    stamp = root / ".last-prune"
    try:
        if stamp.exists() and time.time() - stamp.stat().st_mtime < PRUNE_THROTTLE_SECONDS:
            return
        root.mkdir(parents=True, exist_ok=True)
        stamp.touch()
        prune_pages()
    except OSError:
        pass
