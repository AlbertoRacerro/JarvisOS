"""Formulas on web pages stay readable text in the page reader (offline, small saved snippets)."""
from __future__ import annotations

from app.modules.agents.hermes.browser_page_tool import _extract_dom_text


def _text(body: str) -> str:
    return _extract_dom_text(f"<html><head><title>t</title></head><body>{body}</body></html>")[1]


def test_mathml_fraction_square_and_nested_roots() -> None:
    body = (
        "<p>Factor <math><mrow><mn>1</mn><mo>+</mo><msup><mrow><mo>(</mo><mfrac><mi>&#960;</mi>"
        "<mrow><mn>2</mn><mi>y</mi></mrow></mfrac><mo>)</mo></mrow><mn>2</mn></msup></mrow></math> applies.</p>"
    )
    assert _text(body) == "Factor 1+(\u03c0/(2y))^2 applies."


def test_mathml_nested_fraction_and_roots() -> None:
    body = (
        "<math><mfrac><mrow><mn>1</mn><mo>+</mo><mfrac><mi>a</mi><mi>b</mi></mfrac></mrow>"
        "<msqrt><mrow><msup><mi>x</mi><mn>2</mn></msup><mo>+</mo><msqrt><mi>y</mi></msqrt></mrow></msqrt></mfrac></math>"
    )
    assert _text(body) == "(1+a/b)/sqrt(x^2+sqrt(y))"


def test_mathml_subscripts_sums_and_cube_root() -> None:
    body = (
        "<math><msub><mi>T</mi><mrow><mi>w</mi><mo>,</mo><mi>i</mi></mrow></msub><mo>=</mo>"
        "<munderover><mo>&#8721;</mo><mrow><mi>i</mi><mo>=</mo><mn>1</mn></mrow><mi>n</mi></munderover>"
        "<mroot><mi>x</mi><mn>3</mn></mroot></math>"
    )
    assert _text(body) == "T_(w,i)=\u2211_(i=1)^n x^(1/3)"


def test_katex_uses_tex_annotation_and_drops_the_drawn_copy() -> None:
    body = (
        '<p>Then <span class="katex"><span class="katex-mathml"><math><semantics><mrow><mi>a</mi><mo>=</mo>'
        '<mfrac><mi>b</mi><mi>c</mi></mfrac></mrow><annotation encoding="application/x-tex">a = \\frac{b}{c}</annotation>'
        '</semantics></math></span><span class="katex-html" aria-hidden="true"><span class="base">a=cb</span></span>'
        "</span>, as shown.</p>"
    )
    assert _text(body) == "Then a = \\frac{b}{c}, as shown."


def test_alttext_data_latex_and_mathjax_script() -> None:
    assert _text('<p>x <math alttext="{\\displaystyle E=mc^{2}}"><mi>E</mi></math> y</p>') == "x E=mc^{2} y"
    assert _text('<p>see <span data-latex="\\sqrt{x}"><b>drawn</b></span> now</p>') == "see \\sqrt{x} now"
    body = ('<p>v <span class="MathJax_Preview">preview</span><span class="MathJax">drawn</span>'
            '<script type="math/tex">k = \\frac{1}{2}</script> w</p>')
    assert _text(body) == "v k = \\frac{1}{2} w"


def test_wikipedia_math_shows_the_formula_once() -> None:
    body = (
        '<p>With <span class="mwe-math-element"><span class="mwe-math-mathml-inline"><math alttext="{\\displaystyle x^{2}}">'
        '<mi>x</mi></math></span><img src="https://example.org/api/rest_v1/media/math/render/svg/abc" '
        'class="mwe-math-fallback-image-inline" alt="{\\displaystyle x^{2}}"></span> and '
        '<img class="mwe-math-fallback-image-inline" alt="{\\displaystyle y}"> end.</p>'
    )
    assert _text(body) == "With x^{2} and y end."


def test_plain_images_and_scripts_stay_out() -> None:
    assert _text('<p>a<img alt="logo" src="l.png">b<script>var x = 1;</script></p>') == "ab"
