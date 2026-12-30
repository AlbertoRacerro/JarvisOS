"""Formulas on web pages as readable text: TeX when the page carries it, else MathML written out in a line.

``MathBuilder`` collects one ``<math>`` element from parser events; ``tex_text`` cleans a TeX string.
Standard library only.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

_INVISIBLE = dict.fromkeys(map(ord, "\u2061\u2062\u2063\u2064\u200b"), None)
_SPACE = re.compile(r"\s+")
_PAIRS = {"(": ")", "[": "]", "{": "}", "|": "|"}
_ACCENTS = {"\u00af": "bar", "\u203e": "bar", "_": "bar", "^": "hat", "\u02c6": "hat", "~": "tilde", "\u02dc": "tilde",
            "\u2192": "vec", "\u20d7": "vec", "\u02d9": "dot", ".": "dot", "\u00a8": "ddot"}
_DISPLAYSTYLE = re.compile(r"^\{\s*\\(?:displaystyle|textstyle)\s+(.*)\}$", re.S)
_STYLE = re.compile(r"^\\(?:displaystyle|textstyle)\s+")


def tex_text(raw: str) -> str:
    """One line of TeX: no wrapping display-style marker, one space between words."""
    text = _SPACE.sub(" ", raw).strip()
    match = _DISPLAYSTYLE.match(text)
    if match:
        text = match.group(1).strip()
    return _STYLE.sub("", text).strip()


def tex_of_article(raw: str) -> str:
    """The formula of a ``<tex-math>`` element, which some publishers wrap in a whole LaTeX document."""
    body = raw.partition(r"\begin{document}")[2].partition(r"\end{document}")[0] or raw
    return tex_text(body.strip().strip("$"))


class _Node:
    def __init__(self, tag: str, attrs: dict[str, str]) -> None:
        self.tag = tag
        self.attrs = attrs
        self.children: list[_Node | str] = []


def _enclosed(text: str) -> bool:
    """True when one pair of brackets wraps the whole text."""
    if len(text) < 2 or text[0] not in "([{" or _PAIRS[text[0]] != text[-1]:
        return False
    depth = 0
    for index, char in enumerate(text):
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth == 0 and index < len(text) - 1:
                return False
    return depth == 0


def _atomic(node: _Node | str, text: str) -> bool:
    """One token, or a group that brackets itself: it needs no parentheses next to / ^ or _."""
    if isinstance(node, str):
        return bool(text) and " " not in text
    if node.tag in {"mi", "mn", "mtext", "msqrt", "mfenced"}:
        return bool(text) and " " not in text
    if node.tag in {"mrow", "mstyle", "mpadded", "semantics"}:
        kids = [c for c in node.children if isinstance(c, _Node) and c.tag != "annotation"]
        if len(kids) == 1:
            return _atomic(kids[0], text)
    return _enclosed(text)


def _text_of(node: _Node | str) -> str:
    if isinstance(node, str):
        return node
    return "".join(_text_of(child) for child in node.children)


def _row(node: _Node) -> str:
    out = ""
    for child in node.children:
        piece = _render(child)
        if out and piece and out[-1].isalpha() and piece[0].isalpha() and (len(piece) > 1 or out[-1:].isalpha() and len(out.split()[-1]) > 1):
            out += " "
        out += piece
    return out


def _kids(node: _Node) -> list[_Node]:
    return [child for child in node.children if isinstance(child, _Node)]


def _args(node: _Node) -> list[str]:
    return [_render(child) for child in _kids(node)]


def _w(node: _Node) -> str:
    """The rendered node, in parentheses unless it is one token or already bracketed."""
    text = _render(node)
    return text if not text or _atomic(node, text) else f"({text})"


def _render(node: _Node | str) -> str:
    if isinstance(node, str):
        return _SPACE.sub(" ", node.translate(_INVISIBLE)).strip()
    tag = node.tag
    if tag in {"annotation", "annotation-xml", "mphantom"}:
        return ""
    if tag in {"mi", "mn", "mo", "ms"}:
        return _SPACE.sub(" ", _text_of(node).translate(_INVISIBLE)).strip()
    if tag == "mtext":
        return _SPACE.sub(" ", _text_of(node).translate(_INVISIBLE))
    if tag == "mspace":
        return " "
    if tag == "semantics":
        first = next((c for c in node.children if isinstance(c, _Node) and c.tag != "annotation"), None)
        return _render(first) if first is not None else ""
    kids = _kids(node)
    if tag == "mfrac":
        return f"{_w(kids[0])}/{_w(kids[1])}" if len(kids) >= 2 else _row(node)
    if tag == "msqrt":
        return f"sqrt({_row(node)})"
    if tag == "mroot":
        return f"{_w(kids[0])}^(1/{_render(kids[1])})" if len(kids) >= 2 else _row(node)
    if tag in {"msub", "msup", "msubsup", "munder", "mover", "munderover"}:
        if len(kids) < 2:
            return _row(node)
        base = _w(kids[0]) if tag in {"msub", "msup", "msubsup"} else _render(kids[0])
        low = tag in {"msub", "munder"}
        if tag == "mover" and _render(kids[1]) in _ACCENTS:
            return f"{_ACCENTS[_render(kids[1])]}({_render(kids[0])})"
        if tag in {"msub", "msup", "munder", "mover"}:
            return f"{base}{'_' if low else '^'}{_w(kids[1])}"
        return f"{base}_{_w(kids[1])}^{_w(kids[2])}" if len(kids) >= 3 else _row(node)
    if tag == "mfenced":
        opener = node.attrs.get("open", "(")
        closer = node.attrs.get("close", ")")
        separators = node.attrs.get("separators", ",") or ","
        return opener + separators[0].join(_args(node)) + closer
    if tag == "mtable":
        rows = ["; ".join(_args(row)) if isinstance(row, _Node) and row.tag in {"mtr", "mlabeledtr"} else _render(row)
                for row in node.children if isinstance(row, _Node)]
        return "[" + "; ".join(rows) + "]"
    if tag in {"mtr", "mlabeledtr"}:
        return ", ".join(_args(node))
    return _row(node)


class MathBuilder:
    """Fed the parser events from ``<math>`` to its closing tag; ``result()`` is the readable formula."""

    def __init__(self, attrs: dict[str, str]) -> None:
        self.root = _Node("math", attrs)
        self.stack: list[_Node] = [self.root]
        self.tex = ""
        self._annotation: list[str] | None = None
        self.depth = 1

    def start(self, tag: str, attrs: dict[str, str]) -> None:
        if tag == "math":
            self.depth += 1
        node = _Node(tag, attrs)
        self.stack[-1].children.append(node)
        self.stack.append(node)
        if tag == "annotation" and "tex" in attrs.get("encoding", "").lower():
            self._annotation = []

    def data(self, text: str) -> None:
        if self._annotation is not None:
            self._annotation.append(text)
        self.stack[-1].children.append(text)

    def end(self, tag: str) -> bool:
        """True when the outermost ``<math>`` is closed."""
        if tag == "math":
            self.depth -= 1
            if self.depth == 0:
                return True
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                if tag == "annotation" and self._annotation is not None:
                    self.tex = tex_text("".join(self._annotation))
                    self._annotation = None
                del self.stack[index:]
                break
        return False

    def result(self) -> str:
        if self.tex:
            return self.tex
        alt = self.root.attrs.get("alttext", "")
        if alt.strip():
            return tex_text(alt)
        return _SPACE.sub(" ", _render(self.root)).strip()


class _MathReader(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.math: MathBuilder | None = None
        self.done = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        name = plain_tag(tag)
        if self.math is not None:
            self.math.start(name, values)
        elif name == "math":
            self.math = MathBuilder(values)

    def handle_data(self, data: str) -> None:
        if self.math is not None:
            self.math.data(data)

    def handle_endtag(self, tag: str) -> None:
        if self.math is not None and self.math.end(plain_tag(tag)):
            self.done, self.math = self.math.result(), None


def plain_tag(tag: str) -> str:
    """``mml:mfrac``, as articles in XML write it, is ``mfrac``."""
    prefix, colon, name = tag.lower().partition(":")
    return name if colon and prefix in {"mml", "m"} else tag.lower()


def mathml_text(source: str) -> str:
    """A formula kept as MathML in an attribute, where MathJax leaves the original of what it draws."""
    reader = _MathReader()
    reader.feed(source)
    return reader.done
