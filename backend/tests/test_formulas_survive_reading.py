"""Formulas that pages and articles carry in other ways than a plain ``<math>`` element."""

from __future__ import annotations

import html
from pathlib import Path

import pytest

from app.modules.agents.hermes import browser_page_tool, paper_pdf_tool

_ROOT = "<math><mfrac><mi>a</mi><msqrt><mi>y</mi></msqrt></mfrac></math>"


def _text(page: str) -> str:
    return browser_page_tool._extract_dom_text(page)[1]


def test_a_formula_drawn_by_mathjax_is_read_from_the_original_beside_it() -> None:
    drawn = f'<span class="mjx-chtml MathJax_CHTML" data-mathml="{html.escape(_ROOT)}"><span class="mjx-math">ay</span></span>'
    assert _text(f"<p>as in Eq. 9: {drawn} (9)</p>") == "as in Eq. 9: a/sqrt(y) (9)"


def test_the_tex_of_the_same_formula_takes_its_place() -> None:
    drawn = f'<span class="MathJax" data-mathml="{html.escape(_ROOT)}"><span>ay</span></span>'
    assert _text(f'<p>so {drawn}<script type="math/tex">\\frac{{a}}{{\\sqrt{{y}}}}</script> holds</p>') == "so \\frac{a}{\\sqrt{y}} holds"


def test_an_article_in_xml_keeps_roots_fractions_and_powers() -> None:
    mathml = _ROOT.replace("</", "</mml:").replace("<m", "<mml:m").replace("</mml:mml:", "</mml:")
    assert _text("<p>friction <mml:math><mml:msup><mml:mi>w</mml:mi><mml:mn>2</mml:mn></mml:msup></mml:math></p>") == "friction w^2"
    tex = "\\documentclass{minimal}\\usepackage{amsmath}\\begin{document}$$\\sqrt{y}$$\\end{document}"
    assert _text(f"<p>given {mathml}<tex-math>{tex}</tex-math>.</p>") == "given \\sqrt{y}."


@pytest.fixture
def downloads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []

    def download(url: str, target: Path, **_kwargs) -> tuple[bool, str | None, str]:
        asked.append(url)
        if "/html/" not in url:
            return False, "not_found", url
        target.write_text(f"<html><title>A paper</title><p>value {_ROOT}</p></html>", encoding="utf-8")
        return True, None, url

    monkeypatch.setattr(paper_pdf_tool, "download_pdf", download)
    return asked


@pytest.mark.parametrize("address", ["https://arxiv.org/pdf/2205.14135", "https://www.arxiv.org/pdf/2205.14135v2.pdf"])
def test_an_arxiv_pdf_is_read_from_its_web_version(downloads: list[str], tmp_path: Path, address: str) -> None:
    assert browser_page_tool._arxiv_article(address, str(tmp_path), lambda _host: []) == ("A paper", "value a/sqrt(y)")
    assert downloads == [f"https://arxiv.org/html/{address.rsplit('/', 1)[1].removesuffix('.pdf')}"]
    assert browser_page_tool._arxiv_article("https://arxiv.org/abs/2205.14135", str(tmp_path), lambda _host: []) is None
