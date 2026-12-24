"""HTML pages and email messages.

Web pages are written for browsers, so the parser keeps the readable text and drops everything
else: scripts, styles, navigation, form controls and anything hidden from view. Hidden text is a
known way to slip instructions to a model, so it never reaches a stored passage. Text hidden
through style sheets or class names cannot be seen without running the page and is not detected.
"""

import re
from collections.abc import Iterator
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser

from bs4 import BeautifulSoup
from bs4.element import Comment, NavigableString, PageElement, Tag

from atlas.ingestion.parsers.base import ParseError, Section

_DROP = {
    "script", "style", "noscript", "template", "iframe", "object", "embed", "svg", "canvas",
    "nav", "footer", "aside", "input", "button", "select", "textarea", "option", "datalist",
    "meta", "link", "head", "audio", "video", "map",
}  # fmt: skip
_BLOCK = {
    "p", "li", "blockquote", "pre", "tr", "dt", "dd", "figcaption", "div", "section", "article",
    "main", "header", "ul", "ol", "table", "dl", "form", "details", "summary", "address", "body",
}  # fmt: skip
_END = object()
_HEADINGS = {f"h{i}": i for i in range(1, 7)}
_CELLS = {"td", "th"}
_HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0+(?:\.0+)?(?:px|pt|em|rem|%)?\s*(?:;|$)"
    r"|opacity\s*:\s*0(?:\.0+)?\s*(?:;|$)|(?:left|top|text-indent)\s*:\s*-\d{4,}",
    re.IGNORECASE,
)


def _soup(data: bytes) -> BeautifulSoup:
    try:
        return BeautifulSoup(data, "lxml")  # bytes: the charset is detected from the page
    except (RecursionError, ValueError) as exc:
        raise ParseError("corrupt_file", "The page could not be read.") from exc


def _clean(soup: BeautifulSoup) -> None:
    for c in soup.find_all(string=lambda s: isinstance(s, Comment)):
        c.extract()
    for tag in soup.find_all(_DROP):
        tag.decompose()
    for tag in soup.find_all(True):
        if getattr(tag, "decomposed", False) or tag.attrs is None:
            continue
        style = tag.get("style") or ""
        if (
            tag.has_attr("hidden")
            or tag.get("aria-hidden") == "true"
            or (isinstance(style, str) and _HIDDEN_STYLE.search(style))
        ):
            tag.decompose()


TITLE_BYTES = 64 * 1024


def html_title(data: bytes) -> str | None:
    """The page's <title>, for naming a document made from a web address.

    This runs in the API process, not the parser container, so it reads only the start of the
    page, where a title lives. A hostile page cannot make it do more work than that.
    """
    try:
        t = _soup(data[:TITLE_BYTES]).title
    except ParseError:
        return None
    text = " ".join(t.get_text().split()) if t is not None else ""
    return text[:200] or None


def parse_html(data: bytes) -> list[Section]:
    soup = _soup(data)
    _clean(soup)
    root = soup.body or soup
    stack: list[tuple[int, str]] = []
    sections: list[Section] = []
    paras: list[str] = []
    inline: list[str] = []

    def heading_path() -> str | None:
        return " > ".join(h for _, h in stack) or None

    def flush_para() -> None:
        text = " ".join("".join(inline).split())
        inline.clear()
        text = text.removesuffix("|").strip()
        if text:
            paras.append(text)

    def flush_section() -> None:
        if paras:
            sections.append(Section("\n\n".join(paras), heading_path()))
            paras.clear()

    walk: list[tuple[Iterator[PageElement], Tag | None]] = [(iter(root.contents), None)]
    try:
        while walk:
            it, tag = walk[-1]
            node = next(it, _END)
            if node is _END:
                walk.pop()
                if tag is None:
                    continue
                if tag.name in _HEADINGS:
                    title = " ".join("".join(inline).split())
                    inline.clear()
                    if title:
                        flush_section()
                        level = _HEADINGS[tag.name]
                        while stack and stack[-1][0] >= level:
                            stack.pop()
                        stack.append((level, title))
                elif tag.name in _CELLS:
                    inline.append(" | ")
                elif tag.name in _BLOCK:
                    flush_para()
                continue
            if isinstance(node, NavigableString):
                if type(node) is NavigableString:
                    inline.append(str(node))
                continue
            if isinstance(node, Tag):
                if node.name == "br":
                    inline.append(" ")
                    continue
                if node.name in _BLOCK or node.name in _HEADINGS:
                    flush_para()
                walk.append((iter(node.contents), node))
    except RecursionError as exc:
        raise ParseError("corrupt_file", "The page could not be read.") from exc
    flush_para()
    flush_section()
    return sections


def _email_body(msg: EmailMessage) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        content = part.get_content()
    except (LookupError, UnicodeError):
        payload = part.get_payload(decode=True)
        content = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else ""
    if part.get_content_type() == "text/html":
        body = parse_html(content.encode("utf-8"))
        return "\n\n".join(s.text for s in body)
    return str(content)


def parse_eml(data: bytes) -> list[Section]:
    try:
        msg = BytesParser(policy=policy.default).parsebytes(data)
        assert isinstance(msg, EmailMessage)
        head = [
            f"{label}: {' '.join(str(msg[h]).split())}"
            for h, label in (("From", "From"), ("To", "To"), ("Cc", "Cc"), ("Date", "Date"))
            if msg[h]
        ]
        body = _email_body(msg)
        names = [a.get_filename() or "unnamed" for a in msg.iter_attachments()]
    except (ValueError, LookupError, AssertionError, RecursionError) as exc:
        raise ParseError("corrupt_file", "The email could not be read.") from exc
    parts = ["\n".join(head), body.strip()]
    if names:
        parts.append("Attachments (not read): " + ", ".join(names))
    subject = " ".join(str(msg["Subject"] or "").split()) or None
    return [Section("\n\n".join(p for p in parts if p), subject)]
