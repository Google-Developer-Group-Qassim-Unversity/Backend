"""A project's Markdown, turned into HTML that is safe to put on a page.

The text comes from members and from their GitHub READMEs, so nothing in it is
trusted. HTML in the Markdown is shown as text, never run, and what the renderer
produces then goes through an allowlist (``nh3``): no images, scripts, styles or
frames, and only http(s) and mailto links. The clients get the finished HTML and
must not render the Markdown themselves.
"""

import re

import nh3
from markdown_it import MarkdownIt
from markdown_it.token import Token

MAX_CONTENT = 50_000
EXCERPT_LENGTH = 200

_markdown = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable(["table", "strikethrough"])

_TAGS = {
    "p", "br", "hr", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote", "pre", "code",
    "strong", "em", "s", "a", "table", "thead", "tbody", "tr", "th", "td",
}  # fmt: skip
_ATTRIBUTES = {tag: {"dir"} for tag in ("p", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "blockquote", "table")} | {
    "a": {"href", "title"},
    "code": {"class"},
    "ol": {"dir", "start"},
}
_LANGUAGE = re.compile(r"language-[\w+#.-]{1,30}")

# In an imported README: HTML tags and comments, badges and pictures.
_HTML = re.compile(r"<!--.*?-->|</?[a-zA-Z][a-zA-Z0-9-]*(?:\s[^<>]*)?/?>", re.S)
_LINKED_IMAGE = re.compile(r"\[!\[[^\]]*\](?:\([^)]*\)|\[[^\]]*\])\](?:\([^)]*\)|\[[^\]]*\])")
_IMAGE = re.compile(r"!\[[^\]]*\](?:\([^)]*\)|\[[^\]]*\])")
_CODE = re.compile(r"(^(?P<fence>`{3,}|~{3,}).*?^(?P=fence)[ \t]*$|`[^`\n]+`)", re.S | re.M)


def _prepare(tokens: list[Token]) -> None:
    for token in tokens:
        if token.type in ("heading_open", "heading_close"):
            # The page's own title is the h1.
            token.tag = f"h{min(int(token.tag[1]) + 1, 6)}"
        if token.nesting == 1 and "dir" in _ATTRIBUTES.get(token.tag, ()):
            # Arabic and English blocks each read their own way.
            token.attrSet("dir", "auto")
        if token.children:
            token.children = [child for child in token.children if child.type != "image"]


def _attribute(tag: str, name: str, value: str) -> str | None:
    if tag == "code" and name == "class":
        return value if _LANGUAGE.fullmatch(value) else None
    return value


def to_html(markdown: str) -> str:
    tokens = _markdown.parse(markdown)
    _prepare(tokens)
    html = _markdown.renderer.render(tokens, _markdown.options, {})
    clean = nh3.clean(
        html,
        tags=_TAGS,
        attributes=_ATTRIBUTES,
        attribute_filter=_attribute,
        url_schemes={"http", "https", "mailto"},
        link_rel="nofollow noopener ugc",
    )
    return clean.replace("<pre>", '<pre dir="ltr">')


def to_excerpt(markdown: str) -> str:
    """The first words of the text itself, skipping headings, code and tables."""
    words: list[str] = []
    depth = 0
    for token in _markdown.parse(markdown):
        if token.type in ("heading_open", "table_open"):
            depth += 1
        elif token.type in ("heading_close", "table_close"):
            depth -= 1
        elif token.type == "inline" and not depth:
            for child in token.children or []:
                if child.type in ("text", "code_inline"):
                    words.append(child.content)
                elif child.type in ("softbreak", "hardbreak"):
                    words.append(" ")
            words.append(" ")
        if sum(map(len, words)) > EXCERPT_LENGTH * 2:
            break
    text = " ".join("".join(words).split())
    if len(text) <= EXCERPT_LENGTH:
        return text
    return text[:EXCERPT_LENGTH].rsplit(" ", 1)[0].rstrip(" ,.،؛:") + "..."


def clean_readme(readme: str) -> str:
    """A README as text the owner can go on editing here: its HTML tags and pictures go, its code stays as it is."""
    parts = _CODE.split(readme.replace("\r\n", "\n"))
    out: list[str] = []
    # The split yields (text, code, fence) repeating.
    for index in range(0, len(parts), 3):
        text = parts[index]
        for pattern in (_LINKED_IMAGE, _IMAGE, _HTML):
            text = pattern.sub("", text)
        out.append(text)
        if index + 1 < len(parts):
            out.append(parts[index + 1])
    return re.sub(r"\n[ \t]*(?:\n[ \t]*){2,}", "\n\n", "".join(out)).strip()[:MAX_CONTENT]
