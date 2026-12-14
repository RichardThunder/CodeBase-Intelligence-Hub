"""Compile docs/handbook/NN-title.md into an offline, self-contained reader.

Run `python -B scripts/build_handbook.py` in the project environment. Components
are intentionally limited to details/summary and the two interactive labs.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from string import Template
from urllib.parse import quote, unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock
from markdown_it.token import Token
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import get_lexer_by_name
from pygments.util import ClassNotFound

ROOT = Path(__file__).resolve().parents[1]
ASSETS = Path(__file__).with_name("handbook")


def asset(name: str) -> str:
    return (ASSETS / name).read_text(encoding="utf-8")


def _component(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """Parse standalone HTML controls, leaving arbitrary HTML and code inert."""
    if state.is_code_block(start):
        return False
    line = state.src[
        state.bMarks[start] + state.tShift[start] : state.eMarks[start]
    ].strip()
    if line == "<!-- rrf -->":
        markup = asset("rrf.html")
    elif line == "<!-- recall -->":
        markup = asset("recall.html")
    elif line in ("<details>", "<details open>", "</details>"):
        markup = line
    elif match := re.fullmatch(
        r"(<details(?: open)?>)?\s*<summary>(.+)</summary>", line
    ):
        markup = (match[1] or "") + "<summary>" + escape(match[2]) + "</summary>"
    else:
        return False
    if not silent:
        state.line = start + 1
        token = state.push("html_block", "", 0)
        token.map = [start, start + 1]
        token.content = markup + "\n"
    return True


def _highlight(code: str, language: str, attrs: str) -> str:
    try:
        lexer = get_lexer_by_name(language)
    except ClassNotFound:
        return ""  # Let MarkdownIt escape unhighlighted code.
    return highlight(code, lexer, HtmlFormatter(nowrap=True))


def _slug(label: str) -> str:
    return re.sub(r"[^\w\s-]", "", label.lower()).strip().replace(" ", "-")


@dataclass
class Chapter:
    path: Path
    number: str
    title: str
    tokens: list[Token]
    sections: dict[str, str] = field(default_factory=dict)

    @property
    def anchor(self) -> str:
        return f"ch-{self.number}"


def _parse(md: MarkdownIt, path: Path) -> Chapter:
    tokens = md.parse(path.read_text(encoding="utf-8-sig"))
    if not tokens or tokens[0].tag != "h1" or tokens[0].map[0] != 0:
        raise ValueError(f"{path.name} must start with '# Title'")
    title = "".join(child.content for child in tokens[1].children)
    chapter = Chapter(path, path.name.split("-")[0], title, tokens[3:])
    chapter.sections[_slug(title)] = chapter.anchor
    used = {"title"}
    depth = 0
    for i, token in enumerate(chapter.tokens):
        if token.type == "html_block":
            depth += token.content.startswith("<details")
            depth -= token.content.startswith("</details>")
            if depth < 0:
                raise ValueError(f"Unexpected </details> in {path.name}")
        if token.type not in ("heading_open", "paragraph_open") or token.hidden:
            continue
        content = chapter.tokens[i + 1]
        if token.tag == "h1":
            raise ValueError(f"Use ## for sections in {path.name}")
        if token.tag == "p":
            # Keep paragraph links stable when earlier paragraphs move.
            digest = hashlib.blake2s(content.content.encode(), digest_size=5)
            suffix = "p-" + digest.hexdigest()
        else:
            suffix = (
                _slug("".join(child.content for child in content.children)) or "section"
            )
        unique, index = suffix, 1
        while unique in used:
            unique = f"{suffix}-{index}"
            index += 1
        used.add(unique)
        anchor = f"{chapter.anchor}-{unique}"
        if token.tag != "p":
            chapter.sections[unique] = anchor
        token.attrSet("id", anchor)
        link = Token("html_inline", "", 0)
        link.content = (
            f'<a class="permalink" href="#{anchor}" aria-label="定位此段落" '
            'title="定位此段落">§</a>'
        )
        content.children.append(link)
    if depth:
        raise ValueError(f"Unclosed <details> in {path.name}")
    return chapter


def _links(chapter: Chapter, chapters: dict[Path, Chapter], root: Path) -> None:
    for token in chapter.tokens:
        for child in token.children or ():
            if child.type == "image":
                raise ValueError(
                    f"External assets are unsupported in {chapter.path.name}"
                )
            if child.type != "link_open":
                continue
            url = urlsplit(child.attrGet("href"))
            if url.scheme in ("https", "http", "mailto"):
                child.attrSet("rel", "noopener noreferrer")
                child.attrSet("target", "_blank")
                continue
            if url.scheme or url.netloc or url.path.startswith("/"):
                raise ValueError(
                    f"Unsupported link in {chapter.path.name}: {url.geturl()}"
                )
            target = (
                (chapter.path.parent / unquote(url.path)).resolve()
                if url.path
                else chapter.path
            )
            relative = target.relative_to(root).as_posix()
            fragment = unquote(url.fragment)
            if target in chapters:
                dest = chapters[target]
                anchor = dest.anchor
                if fragment:
                    key = _slug(fragment)
                    if key not in dest.sections:
                        raise ValueError(
                            f"Missing section in {target.name}: {fragment}"
                        )
                    anchor = dest.sections[key]
                child.attrSet("href", f"#{anchor}")
            else:
                if not target.exists():
                    raise FileNotFoundError(
                        f"Broken link in {chapter.path.name}: {relative}"
                    )
                suffix = f"#{fragment}" if fragment else ""
                child.attrSet("data-source", relative + suffix)
                child.attrSet(
                    "data-local", "../../" + quote(relative) + quote(suffix, safe="#")
                )
                child.attrSet("href", "#source-help")


def build(root: Path = ROOT) -> Path:
    root = root.resolve()
    source = root / "docs" / "handbook"
    md = MarkdownIt("commonmark", {"html": False, "highlight": _highlight})
    md.enable(["table", "strikethrough"])
    md.block.ruler.before("paragraph", "handbook", _component, {"alt": ["paragraph"]})
    files = sorted(source.glob("[0-9][0-9]-*.md"))
    chapters = {path: _parse(md, path) for path in files}
    if not chapters or len({c.number for c in chapters.values()}) != len(chapters):
        raise ValueError("Expected chapters with unique NN- prefixes")
    nav, articles = [], []
    items = list(chapters.values())
    for i, chapter in enumerate(items):
        _links(chapter, chapters, root)
        label = escape(chapter.title)
        nav.append(
            f'<li><a href="#{chapter.anchor}"><span>{chapter.number}</span>{label}</a></li>'
        )
        neighbors = []
        for offset, caption in [(-1, "上一章"), (1, "下一章")]:
            if 0 <= i + offset < len(items):
                other = items[i + offset]
                neighbors.append(
                    f'<a href="#{other.anchor}"><span>{caption} · {other.number}</span>'
                    f"{escape(other.title)}</a>"
                )
            else:
                neighbors.append("<span></span>")
        content = md.renderer.render(chapter.tokens, md.options, {})
        content = content.replace(
            "<table>", '<div class="table-wrap" tabindex="0"><table>'
        )
        content = content.replace("</table>", "</table></div>")
        articles.append(
            f'<article id="{chapter.anchor}" aria-labelledby="{chapter.anchor}-title">'
            f'<header><span class="chapter-no">第 {chapter.number} 章</span>'
            f'<h1 id="{chapter.anchor}-title">{label}</h1></header>'
            f'<div class="prose">{content}</div>'
            f'<nav class="neighbors" aria-label="翻页">{"".join(neighbors)}</nav></article>'
        )
    document = Template(asset("index.html")).substitute(
        style=asset("reader.css"),
        script=asset("reader.js"),
        chapters="\n".join(nav),
        book="\n".join(articles),
        first=items[0].anchor,
        count=len(items),
    )
    output = root / "static" / "handbook" / "index.html"
    output.parent.mkdir(exist_ok=True, parents=True)
    output.write_text(document, encoding="utf-8")
    return output


if __name__ == "__main__":
    print(build())
