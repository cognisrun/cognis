"""Making a document of another instance safe to show here (spec section 10.2).

Everything that arrives from there is hostile until it passed this module. The result is
shown by the same viewer as a local document, inside this instance's own page, so it must
not contain anything that a browser would load by itself or that acts as this instance:

- no string starts a Markdown image, an embedded player or a frame, whatever else it has. The
  viewer shows a list or an object as one text, so a string can be the first or the second
  half of something;
- no name starts with two underscores. The viewer keeps its own notes in a block under such
  names and trusts them, also where it builds HTML;
- no name becomes one that means something only because it was cleaned;
- no field of a picture holds an address. The pictures of a document have a media key,
  which the viewer turns into a route of this instance;
- a link names a web address, a mail address or a phone number, never a page of this
  instance, and never the user interface of the instance it came from. The host decides, as a
  browser reads it. An address whose host is not certain is no link;
- no bare address stands next to the host of one of the two. Where the viewer ends such an
  address is not guessed here: a text without a space in it that has the start of an address,
  and one of the two names where a host can begin, is no link.

Live data is never checked against a model, because its columns are the author's. So every
rule holds for every string at any depth, whatever the value around it claims to be. What
data cannot tell is which kind of block it fills. Two rules therefore belong to the viewer,
which knows (``foreignInstance`` in ``ui/src/lib/components/rich``): a picture loads only
from the routes of this document, and a diagram is drawn only if it is plain.

The patterns are linear in the length of a hostile string. Keep them so. Each of them also
keeps every other thread waiting until it is through, so none may need much more than a tenth
of a microsecond for a character, and a string has at most ``MAX_TEXT_CHARS``.
"""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Iterator
from functools import lru_cache
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import idna

from cognis.core.federation.identity import (
    InstanceOrigin,
    InvalidIdentityError,
    canonicalize_host,
    origin_host,
)
from cognis.core.rich_custom import asset_type
from cognis.core.svg_sanitizer import sanitize_svg
from cognis.models.deliverable import (
    RichPayloadValidationError,
    normalize_required_rich_payload,
)
from cognis.rendering.rich_video import parse_video_source

# Invisible. Between two characters it keeps them from being syntax together.
_JOINER = "\u2060"
# Invisible too. A space to the viewer, which ends an address there.
_END = "\ufeff"

_IMAGE = re.compile(r"!(?=\[)")
_FRAME = re.compile(r"<(?=/?iframe)", re.IGNORECASE)
# CSS functions that load something, for the values that become part of a style.
_CSS_LOADS = [
    "url",
    "src",
    "image",
    "image-set",
    "-webkit-image-set",
    "cross-fade",
    "-webkit-cross-fade",
]
# The last letter of one. To begin with what few characters are is several times as fast.
_CSS_LOAD = re.compile(
    r"[LlCcEeTt](?=\()(?:"
    + "|".join(rf"(?<=(?i:(?<![A-Za-z0-9_\-]){name}))" for name in _CSS_LOADS)
    + ")"
)
# No part of it gives back what it has read. It could not match then either.
_SIMPLE_LINK = re.compile(
    r"!?\[(?P<label>[^\[\]\n]{0,500}+)\]\(\s{0,8}+<?+(?P<to>[^\s()<>]{0,2048}+)>?+"
    r"(?:\s{1,8}+\"[^\"\n]{0,300}+\")?+\s{0,8}+\)"
)
# Where a Markdown link or a link definition points to. Only what stands directly behind the
# bracket counts: with a tab before it, or without its closing mark, an address is a relative one.
_LINK = re.compile(
    r"\](?P<kind>[(:])(?P<gap>[ \t\r\n]*)"
    r"(?:<(?P<marked>[^<>\n\]]*)(?P<closed>>)?|(?P<bare>[^\x00-\x20\]]*))(?P<cut>(?=\]))?"
)
# The start of a link in a field, up to its path, and what can follow without being Markdown.
_LINK_START = re.compile(r"(?:https?://[^/?#]*|mailto:|tel:|#)", re.IGNORECASE)
_LINK_PLAIN = "-./?#=&%+:,;@_"
# What the viewer counts as a space. Python has other ones.
_SPACES = r"\t-\r \xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_AUTOLINK = re.compile(rf"<(?=(?P<to>(?a:https?):[^{_SPACES}<>]*))", re.IGNORECASE)
_WEB = frozenset({"http", "https"})
_ADDRESS = re.compile(
    r"(?a:https?)://(?P<host>[\w.\-]+)(?::(?P<port>[0-9]{1,5}))?(?:[/?#].*)?",
    re.IGNORECASE | re.DOTALL,
)
_CONTACT = re.compile(r"(?:mailto|tel):(?!//)", re.IGNORECASE)
# The viewer shows a link with one of these as its text alone, which joins what is around it.
_NO_ADDRESS = re.compile(r"[\x00-\x20\x7f\\\ud800-\udfff]")

# The viewer makes a link of every bare address, up to a space or a tag. It can start inside of a
# word and end before any character. A link or a definition around it ends with it.
_RUN = re.compile(rf"[^{_SPACES}<]+")
# It looks for a few characters first, as ``_CSS_LOAD`` does.
_START = re.compile(
    r"[\]<HhWw](?:(?:(?<=\])[(:][ \t\r\n]*<?|(?<=<))"
    r"(?P<linked>[Hh][Tt][Tt][Pp][Ss]?:(?=//)|[Ww]{3}(?=\.))"
    r"|(?<=[Hh])[Tt][Tt][Pp][Ss]?:(?=//)|(?<=[Ww])[Ww]{2}(?=\.))"
)
# The character before the place where a browser can begin to read the host. It takes a
# backslash for a slash.
_HOST_BEGINS = r"[@/\\](?:(?<=[@\\])|(?<=[/\\]/))"
# In the text of a list, a control character is written as a backslash and letters. So what
# follows is the host there.
_BARE_CUT = re.compile(r"(?a:https?):(?=//[/\\]*[\x00-\x1f])", re.IGNORECASE)
# An address with a path, and what every reader of it counts as a part of it. None of these
# characters ends an address or a piece of Markdown, so no other link starts among them. It
# must stand alone: the viewer takes a mail address directly before it together with its start.
_WITH_PATH = re.compile(
    r"(?<![^\s(<\"'])(?a:https?)://[A-Za-z0-9\-]++(?:\.[A-Za-z0-9\-]++)*+(?::[0-9]{1,5})?(?=[/?#])",
    re.IGNORECASE,
)
# What comes after a thousand underscores is judged like text that is no address.
_PATH = re.compile(r"(?:[A-Za-z0-9\-./?#=&%+:,;@]++|(?<=[A-Za-z0-9])_{1,8}(?=[A-Za-z0-9])){0,2000}")
_WRITTEN_HOST = re.compile(
    _HOST_BEGINS + r"(\[[0-9A-Fa-f:.]*\]|[^:\[!\"#$&'()*+,/;<=>?@\\\]^`{|}~]+)"
)
# What a string can add to the host of an address that the string before it began.
_CONTINUED = re.compile(rf"[^{_SPACES}/\\?#]*")
_PLAIN_HOST = re.compile(r"[a-z0-9._\-]+")
# A browser takes these off the end of an address.
_CONTROLS = "".join(map(chr, range(0x21)))
# What Markdown and HTML turn into other characters.
_ESCAPE = re.compile(r"\\([!-/:-@\[-`{-~])")
# The viewer leaves every word to the browser, which reads only the start of some: ``&nbspa_a;``.
_ENTITY = re.compile(
    r"&(?:#[0-9]{1,7};|#[xX][0-9a-fA-F]{1,6};|[A-Za-z0-9_]{1,32}+(?:;|(?=[A-Za-z0-9_]++;)))"
)
_ESCAPES = re.compile(r"\\(?=[!-/:-@\[-`{-~])|&(?=[#A-Za-z])|<(?=/)")
# One without its opening tag disappears, which joins what is around it.
_CLOSING_TAG = re.compile(r"</[A-Za-z]{1,16}\s{0,8}>")
# Stands before what one of these three makes, and twice for what may disappear.
_READ = "\ufdd0"

# The viewer loads what these fields name, or what is in ``url`` or ``href`` of a picture.
_PICTURE_FIELDS = frozenset(
    {
        "src",
        "srcset",
        "image",
        "image_url",
        "poster",
        "thumbnail",
        "photo",
        "icon_url",
        "avatar_url",
    }
)
_PICTURES = frozenset({"media", "images"})
_PICTURE_BLOCKS = frozenset({"figure", "image", "gallery", "photo"})
# These draw every child as the block that it is. Others show the text of a child as Markdown.
_CONTAINERS = frozenset({"section", "stack", "columns", "grid", "card_grid"})
# The parts of a definition that a page shows.
_SHOWN = frozenset({"blocks", "pages", "sources", "datasets", "assets", "exports"})
_LINK_FIELDS = frozenset({"url", "href", "link", "source_url"})
_COLOR_FIELDS = frozenset({"color", "colors", "chart_colors", "series_colors"})
_DATA_PICTURE = re.compile(r"data:image/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/=]+")
_NAME = re.compile(r"[A-Za-z0-9_\-]{1,128}")
_COLOR = re.compile(r"[#A-Za-z0-9_\- ]{0,64}")

# More than the longest text of a document or answer that is shown.
MAX_TEXT_CHARS = 1024 * 1024

_RASTER = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp", "image/avif"})
_MAX_SVG_BYTES = 1024 * 1024


class ForeignContentError(ValueError):
    """The other instance sent something that cannot be shown here."""


class ForeignText:
    """Cleans the strings of one document."""

    def __init__(self, origin: InstanceOrigin, *, here: InstanceOrigin) -> None:
        """No link leads to ``origin``, the instance it came from, or to ``here``, this one.

        The reader has no account there, and is signed in here.
        """
        self._instances = {(origin_host(each), urlsplit(each).port) for each in (origin, here)}
        # One for each, because to look for one of several is slower than to look several times.
        self._named = [re.compile(_written(host)) for host, _ in self._instances]

    def text(self, value: str) -> str:
        """Clean one string that may be shown as Markdown.

        Raises :class:`ForeignContentError` when it is too long to be shown.
        """
        if len(value) > MAX_TEXT_CHARS:
            raise ForeignContentError("A text is too long")
        # It disappears in a page, which joins what is around it.
        value = value.replace("\x00", "\ufffd")
        if "](" in value or "]:" in value:
            # Taking a link out can put two characters together that become a new one or an
            # image, so each step looks at the result of the one before.
            value = _SIMPLE_LINK.sub(self._simple_link, value)
            value = _LINK.sub(self._link, value)
            value = _IMAGE.sub(_no_image, value)
        elif "![" in value:
            # Its address can be in the next string.
            value = value.replace("![", f"!{_JOINER}[")
        if "<" in value:
            value = _FRAME.sub(f"<{_JOINER}", value)
            value = _AUTOLINK.sub(self._autolink, value)
        if "(" in value:
            value = _CSS_LOAD.sub(lambda match: match[0] + _JOINER, value)
        value = self._without_bare_links(value)
        if ("&" in value or "\\" in value or "</" in value) and self._hides_address(value):
            # Only reading it as Markdown makes the address. So it is shown as it is written.
            value = _ESCAPES.sub(lambda match: match[0] + _JOINER, value)
        return value

    def _hides_address(self, value: str) -> bool:
        """Whether Markdown or HTML can make an address near one of the two hosts.

        What they change can begin an address, end it or be in it, and the viewer does not look for
        all of its links after the same step. So nothing around it counts as the path of an address
        on another server.
        """
        text = _CLOSING_TAG.sub(_READ * 2, value)
        text = _ESCAPE.sub(lambda match: _READ + match[1], text)
        text = _ENTITY.sub(lambda match: _READ + (_entity(match[0]) or _READ), text)
        if _BARE_CUT.search(text.replace(_READ, "")) is not None:
            return True
        for run in _RUN.finditer(text):
            if _READ not in run[0] or not _has_start(joined := run[0].replace(_READ, "")):
                continue
            if self._names_ours(joined):
                return True
            # An accent behind a line break does not change the letter before it.
            if _READ * 2 in run[0] and self._names_ours(
                run[0].replace(_READ * 2, "\n").replace(_READ, "")
            ):
                return True
        return False

    def _completes_address(self, value: str) -> bool:
        """Whether an address at the end of another string would lead to one of the two.

        The viewer puts a comma or quotes between two strings, which a name before an ``@`` can
        have. So ``https://a`` and ``@host/`` are an address of ``host``.
        """
        for text in (value, *_as_markdown(value)):
            found = _CONTINUED.match(text)
            if found and self._names_ours(found[0]):
                return True
        return False

    def _simple_link(self, match: re.Match[str]) -> str:
        return match[0] if self.link(match["to"]) else match["label"]

    def _link(self, match: re.Match[str]) -> str:
        """Break every link that the simple form missed, unless its address is allowed."""
        kind, target, whole = match["kind"], match["marked"], match["cut"] is None
        if target is not None:
            whole = match["closed"] is not None
            # As the viewer writes it into the page.
            target = target.replace(" ", "%20")
        else:
            target = match["bare"]
            if kind == "(" and (end := _closing(target)) is not None:
                target, whole = target[:end], True
            elif kind == "(" and match.string[match.end() : match.end() + 1] != " ":
                # The next string could complete it.
                whole = False
        if kind == "(" and match["gap"].strip(" "):
            # In the text of a list, a new line is written as a backslash and a letter. So it is
            # a part of the address, here as well as behind one.
            whole = False
        allowed = (
            whole
            and _NO_ADDRESS.search(target) is None
            and (
                target.startswith("#") or _CONTACT.match(target) is not None or self._is_web(target)
            )
        )
        return match[0] if allowed else f"]{_JOINER}{match[0][1:]}"

    def _autolink(self, match: re.Match[str]) -> str:
        target = match["to"]
        allowed = _NO_ADDRESS.search(target) is None and self._is_web(target)
        return "<" if allowed else f"<{_JOINER}"

    def _is_web(self, target: str) -> bool:
        """Whether it is the full address of a page that is on neither of the two instances."""
        address = _ADDRESS.fullmatch(target)
        if address is None:
            return False
        port = int(address["port"]) if address["port"] else None
        if port is not None and port > 65535:
            return False
        host = _host(address["host"])
        return host is not None and not self._is_ours(host, port)

    def _is_ours(self, host: str, port: int | None) -> bool:
        """Whether an address leads to one of the two, also with its port written out.

        A browser that knows that a host wants ``https`` also takes ``http`` on port 443 there.
        """
        return (host, port) in self._instances or (
            port in {80, 443} and (host, None) in self._instances
        )

    def _without_bare_links(self, value: str) -> str:
        """Keep the viewer from making links of the addresses of the two instances."""
        if not _has_start(value):
            return value
        value = _BARE_CUT.sub(lambda match: match[0] + _JOINER, value)
        near = self._near_ours(value)
        nothing = (len(value), len(value) + 1)
        start, end = next(near, nothing)

        def replace(match: re.Match[str]) -> str:
            nonlocal start, end
            linked = match["linked"]
            at = match.start("linked" if linked else 0)
            while end <= at:
                start, end = next(near, nothing)
            if at < start:
                return match[0]
            # A link with a broken address would be a relative one.
            text = f"{match[0][0]}{_JOINER}{match[0][1:]}" if linked else match[0]
            return f"{text}{_JOINER}"

        return _START.sub(replace, value)

    def _near_ours(self, value: str) -> Iterator[tuple[int, int]]:
        """Find where no address may start, because a host of the two instances is near.

        The path or query of an address on another server is left out. It may name them.
        """
        for run in _RUN.finditer(value):
            if not _has_start(run[0]):
                continue
            at, parts = 0, []
            for start, end in self._addresses(run[0]):
                parts.append((at, start))
                at = end
            parts.append((at, len(run[0])))
            if any(self._names_ours(run[0][start:end]) for start, end in parts):
                yield from ((run.start() + start, run.start() + end) for start, end in parts)

    def _addresses(self, value: str) -> Iterator[tuple[int, int]]:
        """Find the addresses with a path that are on neither of the two instances."""
        at = 0
        while (found := _WITH_PATH.search(value, at)) is not None:
            at = found.end()
            if self._is_web(found[0]) and (path := _PATH.match(value, at)) is not None:
                at = path.end()
                yield found.start(), at

    def _names_ours(self, value: str) -> bool:
        """Whether one of the two hosts stands where a host can begin, whatever follows it.

        A host that cannot be read could be one.
        """
        text = _as_host(value)
        if any(named.search(text) for named in self._named):
            return True
        written = {found[1].rstrip("._" + _CONTROLS) for found in _WRITTEN_HOST.finditer(text)}
        return any(host and _host(host) is None for host in written)

    def link(self, value: str) -> str | None:
        """Return an address that a reader may follow, or None."""
        value = value.strip()
        if value.startswith("#"):
            return None if "\\" in value else value
        if _NO_ADDRESS.search(value):
            return None
        try:
            parsed = urlsplit(value)
            written, port = parsed.hostname, parsed.port
        except ValueError:
            return None
        if parsed.scheme in {"mailto", "tel"}:
            return value if parsed.path and _CONTACT.match(value) else None
        # ``https:/host`` is an address of ``host`` to a browser, but not here.
        if parsed.scheme not in _WEB or not written or value[len(parsed.scheme) :][:3] != "://":
            return None
        host = _host(f"[{written}]" if ":" in written else written)
        return None if host is None or self._is_ours(host, port) else value

    def clean(self, value: Any, *, is_block: bool = False) -> Any:
        """Clean a JSON value from the other instance. Raises :class:`ForeignContentError`.

        ``is_block`` says that it is shown in a page, where the viewer can make one text of a list
        or an object. Elsewhere every string stands alone.
        """
        try:
            cleaned = self._clean(value, "", picture=False, draws_code=False)
            if is_block and _opens_address(cleaned):
                cleaned = self._clean(value, "", picture=False, draws_code=False, opened=True)
            return cleaned
        except RecursionError:
            raise ForeignContentError("The answer is nested too deeply") from None

    def clean_document(self, value: dict[str, Any]) -> dict[str, Any]:
        """Clean a Rich definition. Raises :class:`ForeignContentError`.

        Its ``type`` says what the document is for, not which block it is. Its blocks are those of
        a page, so code among them is shown as it is written.
        """
        try:
            cleaned = {
                kept: self._clean(item, name, picture=False, draws_code=True)
                for name, item in value.items()
                if (kept := self._field_name(name)) is not None
            }
            if _opens_address(cleaned):
                cleaned |= {
                    name: self._clean(
                        value[name], name, picture=False, draws_code=True, opened=True
                    )
                    for name in _SHOWN & value.keys()
                }
            return cleaned
        except RecursionError:
            raise ForeignContentError("The answer is nested too deeply") from None

    def _clean(
        self, value: Any, field: str, *, picture: bool, draws_code: bool, opened: bool = False
    ) -> Any:
        if isinstance(value, str):
            cleaned = self._string(value, field, picture=picture)
            if not opened or cleaned is None or not self._completes_address(cleaned):
                return cleaned
            return None if field in _LINK_FIELDS else _END + cleaned
        if isinstance(value, list):
            return [
                self._clean(item, field, picture=picture, draws_code=draws_code, opened=opened)
                for item in value
            ]
        if not isinstance(value, dict):
            return value
        named = (_word(value.get("type")), _word(value.get("kind")))
        kind = next((name for name in named if name), None)
        if "raw_html" in named or (kind == "video" and "video" in value):
            return self._replacement(value)
        picture = field in _PICTURES or kind in _PICTURE_BLOCKS or (picture and kind is None)
        # The viewer shows code as it is written. Only a real block is code: a row of a table
        # that says so is not.
        code = draws_code and kind == "code" and field in {"blocks", "children"}
        draws_code = kind in _CONTAINERS or (draws_code and kind is None)
        inner = field if field in _COLOR_FIELDS else None
        return {
            kept: (
                item
                if code and name in {"code", "content"} and isinstance(item, str)
                else self._clean(
                    item, inner or name, picture=picture, draws_code=draws_code, opened=opened
                )
            )
            for name, item in value.items()
            if (kept := self._field_name(name, opened=opened)) is not None
        }

    def _field_name(self, name: str, *, opened: bool = False) -> str | None:
        """Return what a field is called here, or None when it is left out.

        The rules look at the name that arrived. One that only cleaning makes a plain word, such
        as ``[type](x:y)``, would have passed them under another name.
        """
        cleaned = name if _NAME.fullmatch(name) else self.text(name)
        if cleaned.startswith("__") or (cleaned != name and _NAME.fullmatch(cleaned)):
            return None
        return _END + cleaned if opened and self._completes_address(cleaned) else cleaned

    def _replacement(self, block: dict[str, Any]) -> dict[str, Any]:
        """Return what is shown instead of a block that this page must not show.

        A player loads from its provider as soon as it is there, so it becomes a link. HTML of
        a block would be part of this page.
        """
        title = block.get("title")
        title = self.text(title) if isinstance(title, str) and title.strip() else "Video"
        source = block.get("video")
        parsed = parse_video_source(source) if isinstance(source, str) else None
        if block.get("type") != "raw_html" and parsed is not None:
            start = block.get("start")
            start = start if isinstance(start, int) and not isinstance(start, bool) else None
            return {"type": "link", "title": title, "href": parsed.watch_url(start)}
        return {"type": "markdown", "content": "*This part is not shown here.*"}

    def _string(self, value: str, field: str, *, picture: bool) -> str | None:
        if field in _PICTURE_FIELDS or (picture and field in {"url", "href"}):
            if _DATA_PICTURE.fullmatch(value):
                return value
            # Everything with one of these could be completed to an address by a browser.
            return None if re.search(r"[/:\\.?#%]", value) else self.text(value)
        if field in _COLOR_FIELDS and _COLOR.fullmatch(value) is None:
            return None
        # The name of a data column stays; everything else must be an address.
        if field in _LINK_FIELDS and _NAME.fullmatch(value) is None:
            return self._shown_link(value)
        return self.text(value)

    def _shown_link(self, value: str) -> str | None:
        """Return a link that is harmless as an address and also as a text, or None.

        A table shows its column ``url`` as Markdown, like every other one.
        """
        link = self.link(value)
        if link is None or self.text(link) == link:
            return link
        # The same address, without the characters that Markdown reads.
        start = _LINK_START.match(link)
        end = start.end() if start else 0
        plain = quote(link[end:], safe=_LINK_PLAIN, errors="replace").replace("~", "%7E")
        link = link[:end] + plain
        return link if self.text(link) == link else None


def _word(value: Any) -> str | None:
    """Read the kind of a block as the viewer does, for whom a list of one word is that word."""
    while isinstance(value, list) and len(value) == 1:
        value = value[0]
    return value if isinstance(value, str) else None


def _has_start(value: str) -> bool:
    """Whether ``_START`` finds something. This is much faster, and most texts have none."""
    small = value.lower()
    return "www." in small or "http://" in small or "https://" in small


def _written(host: str) -> str:
    """Return a pattern for a host in a text that :func:`_as_host` returned."""
    if host[0] == "[" or host.replace(".", "").isdigit():
        # A number has many ways to be written.
        return _HOST_BEGINS + r"[0-9\[]"
    labels = [
        f"(?:{re.escape(label)}|{re.escape(idna.ulabel(label))})" if "xn--" in label else label
        for label in host.split(".")
    ]
    # The viewer puts the scheme before a name with ``www``, wherever it stands.
    return ("" if labels[0] == "www" else _HOST_BEGINS) + r"\.".join(labels)


def _as_host(value: str) -> str:
    """Write a text as a browser writes a host: decoded, in small letters, with plain dots."""
    text = unquote(value)
    if text.isascii():
        return text.lower()
    # Each character of a part only once, because a text can have more than the cache. Parts,
    # because other threads wait while one of them is read.
    parts = [text[at : at + 50_000] for at in range(0, len(text), 50_000)]
    read = (
        part.translate({ord(each): _host_character(each) for each in set(part)}) for part in parts
    )
    return unicodedata.normalize("NFC", "".join(read))


@lru_cache(maxsize=4096)
def _host_character(character: str) -> str:
    if character in "\u200c\u200d":
        return ""  # Not every browser counts them.
    try:
        return idna.uts46_remap(character, std3_rules=False)
    except idna.IDNAError:
        return character


def _as_markdown(value: str) -> Iterator[str]:
    """Return what Markdown and HTML can make of the characters of a text.

    A closing tag ends an address, or joins what is around it.
    """
    for text in dict.fromkeys((value, _CLOSING_TAG.sub("", value))):
        text = _ESCAPE.sub(lambda match: match[1], text)
        yield _ENTITY.sub(lambda match: _entity(match[0]), text)


def _opens_address(value: Any) -> bool:
    """Whether a string in it ends inside the host of an address, which the next can complete."""
    if isinstance(value, dict):
        return any(_opens_address(name) or _opens_address(item) for name, item in value.items())
    if isinstance(value, list):
        return any(map(_opens_address, value))
    if not isinstance(value, str):
        return False
    for text in map(str.lower, (value, *_as_markdown(value))):
        found = _CONTINUED.match(text[::-1])
        start = len(text) - (found.end() if found else 0)
        before = text[:start].rstrip("/\\")
        if "www." in text[start:] or (
            before != text[:start] and before.endswith(("http:", "https:"))
        ):
            return True
    return False


@lru_cache(maxsize=4096)
def _entity(written: str) -> str:
    """Return what an entity stands for, without what a browser leaves out of an address."""
    return re.sub(r"[\t\r\n\ufeff]", "", html.unescape(written))


def _host(value: str) -> str | None:
    """Return the host that a browser connects to, or None when that is not certain."""
    host = value.lower().rstrip(".")
    # Letters of other scripts, IPv4 addresses written in another way, and IPv6 ones.
    if not host.isascii() or "xn--" in host or host.rpartition(".")[2][:1] in "[0123456789":
        try:
            return canonicalize_host(host)
        except InvalidIdentityError:
            return None
    return host if _PLAIN_HOST.fullmatch(host) else None


def _closing(target: str) -> int | None:
    """Return where the parenthesis that ends a link closes, or None when it does not.

    A backslash before it hides one from Markdown, but a target with one is refused anyway.
    """
    depth = 0
    for match in re.finditer(r"[()\\]", target):
        if match[0] == "\\":
            return None
        depth += 1 if match[0] == "(" else -1
        if depth < 0:
            return match.start()
    return None


def _no_image(match: re.Match[str]) -> str:
    """Make a link of an image. A second mark in front of it must not start another one."""
    start = match.start()
    return _JOINER if start and match.string[start - 1] == "!" else ""


def foreign_definition(payload: dict[str, Any], text: ForeignText) -> dict[str, Any]:
    """Return a Rich definition that this instance's viewer can show, or raise.

    First checked with the models that every local document passes, then cleaned.
    """
    payload = dict(payload)
    manifest = _manifest(payload.pop("media_manifest", None))
    try:
        normalized, _ = normalize_required_rich_payload(payload)
    except RichPayloadValidationError as exc:
        raise ForeignContentError("The document does not follow the format") from exc
    except (ArithmeticError, AttributeError, LookupError, RecursionError, TypeError) as exc:
        # The models expect an author's mistakes, not values that were made to confuse them.
        raise ForeignContentError("The document is malformed") from exc
    cleaned = text.clean_document(normalized)
    if manifest:
        cleaned["media_manifest"] = manifest
    return cleaned


def foreign_data(data: dict[str, Any], text: ForeignText) -> dict[str, Any]:
    """Clean evaluated live data, which the viewer merges into the blocks of the definition."""
    data = dict(data)
    manifest = _manifest(data.pop("media_manifest", None))
    blocks = data.pop("blocks", None)
    cleaned: dict[str, Any] = text.clean(data)
    cleaned["blocks"] = {
        address: text.clean({**block, "fields": _only_values(block.get("fields"))}, is_block=True)
        for address, block in (blocks.items() if isinstance(blocks, dict) else ())
        if isinstance(block, dict)
    }
    cleaned["media_manifest"] = manifest
    return cleaned


def _only_values(fields: Any) -> dict[str, Any]:
    """Data fills a block in. It must not turn it into another kind of block."""
    if not isinstance(fields, dict):
        return {}
    return {name: value for name, value in fields.items() if name not in {"type", "kind"}}


def _manifest(value: Any) -> dict[str, Any]:
    """Keep what the viewer needs to know about the pictures and files of a document."""
    if not isinstance(value, dict):
        return {}
    manifest = {}
    for key, entry in value.items():
        if _NAME.fullmatch(key) is None or not isinstance(entry, dict):
            continue
        kept: dict[str, Any] = {
            name: entry[name]
            for name in ("mime_type", "filename", "artifact_ref")
            if isinstance(entry.get(name), str) and len(entry[name]) <= 300
        }
        for name in ("width", "height", "size_bytes", "dominant_hue"):
            number = entry.get(name)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                kept[name] = number
        manifest[key] = kept
    return manifest


def picture_type(head: bytes) -> str | None:
    """Return the type of a picture that a browser may show, from its first bytes."""
    kind = asset_type(head)
    return kind if kind in _RASTER else None


def sound_type(head: bytes) -> str | None:
    """Return the type of a recording that a browser may play, from its first bytes."""
    if head.startswith(b"ID3") or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE6 == 0xE2):
        return "audio/mpeg"
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return "audio/wav"
    if head.startswith(b"OggS"):
        return "audio/ogg"
    if head.startswith(b"fLaC"):
        return "audio/flac"
    if head[4:8] == b"ftyp" and head[8:11] in {b"M4A", b"mp4", b"iso"}:
        return "audio/mp4"
    return None


def foreign_svg(content: bytes) -> bytes | None:
    """Return a vector picture without anything that acts or loads, or None if it is none."""
    if len(content) > _MAX_SVG_BYTES or asset_type(content) != "image/svg+xml":
        return None
    return sanitize_svg(content)
