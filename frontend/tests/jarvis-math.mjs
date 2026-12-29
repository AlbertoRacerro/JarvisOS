// BUBU-3 (latex): formulas in Jarvis replies render through KaTeX. Parser rules + safety assertions.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const read = (path) => readFileSync(join(root, path), "utf8");
const { findMath, katexLoaded, loadKatex, matchMathBlock, renderMathHtml, unescapeDollars } = await import("../src/components/ai/mathText.ts");

const spans = (text) => { const out = []; let from = 0; for (let m = findMath(text, from); m; m = findMath(text, from)) { out.push(m); from = m.end; } return out; };
const srcs = (text) => spans(text).map((m) => m.src);

// ---- inline: $...$ and \(...\) ----------------------------------------------------------------------------
{
  assert.deepEqual(srcs("The rate is $r = k C^2$ here."), ["r = k C^2"]);
  assert.deepEqual(spans("a $x$ b")[0], { start: 2, end: 5, src: "x", display: false });
  assert.deepEqual(srcs("\\(E = mc^2\\) and $a$ and $b$"), ["E = mc^2", "a", "b"]);
  assert.equal(spans("\\(x\\)")[0].display, false);
  assert.equal(spans("so $$x^2$$ inline")[0].display, true);
  assert.equal(spans("so \\[x^2\\] inline")[0].display, true);
  assert.deepEqual(srcs("$\\frac{a}{b}$"), ["\\frac{a}{b}"]);
}

// ---- currency and other lone dollars are NOT math -----------------------------------------------------------
{
  for (const text of ["It costs $5 and $10.", "Between $5-$10 per kg", "pay $5, then $ 10", "a lone $ sign", "$ x $", "price: $5"]) {
    assert.deepEqual(spans(text), [], text);
  }
  assert.deepEqual(srcs("costs $5 and $x$ ok"), ["x"], "a formula never contains a bare dollar");
  assert.deepEqual(spans("empty $$ pair and \\(\\)"), []);
}

// ---- escapes and code ---------------------------------------------------------------------------------------
{
  assert.deepEqual(spans("a \\$x\\$ b"), []);
  assert.equal(unescapeDollars("a \\$x\\$ b"), "a $x$ b");
  assert.deepEqual(srcs("inside \\$ and $a\\$b$"), ["a\\$b"], "\\$ inside math stays LaTeX");
  assert.deepEqual(spans("use `$x$` literally"), []);
  assert.deepEqual(srcs("`$a$` but $b$"), ["b"]);
  assert.deepEqual(spans("`a \\(x\\) b`"), []);
}

// ---- block math -----------------------------------------------------------------------------------------------
{
  assert.deepEqual(matchMathBlock(["$$", "x^2 + y^2", "= z^2", "$$", "after"], 0), { src: "x^2 + y^2\n= z^2", next: 4 });
  assert.deepEqual(matchMathBlock(["  $$ E = mc^2 $$  "], 0), { src: "E = mc^2", next: 1 });
  assert.deepEqual(matchMathBlock(["$$x = 1$$."], 0), { src: "x = 1", next: 1 }, "trailing punctuation allowed");
  assert.deepEqual(matchMathBlock(["\\[", "\\int_0^1 f", "\\]"], 0), { src: "\\int_0^1 f", next: 3 });
  assert.deepEqual(matchMathBlock(["\\[ a = b \\]"], 0), { src: "a = b", next: 1 });
  assert.deepEqual(matchMathBlock(["$$", "x = 1 $$"], 0), { src: "x = 1", next: 2 });
  assert.equal(matchMathBlock(["$$x$$ and more text"], 0), null, "inline path handles it");
  assert.equal(matchMathBlock(["$$", "never closed", "", "next paragraph"], 0), null, "blank line aborts, nothing swallowed");
  assert.equal(matchMathBlock(["$$", "never closed"], 0), null);
  assert.equal(matchMathBlock(["$$ $$"], 0), null);
  assert.equal(matchMathBlock(["plain line"], 0), null);
}

// ---- rendering: KaTeX output, safe options, error fallback -------------------------------------------------------
{
  assert.equal(katexLoaded(), false, "KaTeX is not loaded until the first formula asks for it");
  assert.equal(renderMathHtml("x^2", false), null, "before loading, the caller shows the source");
  await Promise.all([loadKatex(), loadKatex()]);
  assert.equal(katexLoaded(), true);
  const html = renderMathHtml("x^2", false);
  assert.ok(html && html.includes('class="katex"') && !html.includes("katex-display"));
  assert.ok(renderMathHtml("x^2", true).includes("katex-display"));
  const seen = [];
  const fakeOk = (src, options) => { seen.push(options); return "<span>ok</span>"; };
  assert.equal(renderMathHtml("a", true, fakeOk), "<span>ok</span>");
  assert.deepEqual(seen[0], { throwOnError: false, trust: false, displayMode: true, strict: "ignore", maxSize: 20, maxExpand: 200 });
  assert.equal(renderMathHtml("a", false, () => { throw new Error("boom"); }), null, "exceptions fall back to null (caller shows the source)");
  // invalid LaTeX must never throw or inject a link
  assert.ok(typeof renderMathHtml("\\frac{", false) === "string");
  const link = renderMathHtml("\\href{javascript:alert(1)}{x}", false);
  assert.ok(!/<a[\s>]/i.test(link) && !/javascript:/i.test(link.replace(/<annotation[^>]*>.*?<\/annotation>/g, "")), "trust:false blocks \\href");
  assert.ok(!/<script/i.test(renderMathHtml("\\text{<script>alert(1)</script>}", false)), "raw tags in a formula are escaped");
}

// ---- links and tables of an answer ----------------------------------------------------------------------------
{
  const { matchTable, WEB_LINK, webLink } = await import("../src/components/ai/linksAndTables.ts");
  assert.deepEqual(webLink("Model card", "https://huggingface.co/a/b"), { href: "https://huggingface.co/a/b", shown: "Model card" });
  assert.equal(webLink("click", "https://evil.example/?d=secret").shown, "https://evil.example/?d=secret", "data in an address is seen");
  for (const label of ["https://bank.example", "bank.example", "Go to https://bank.example", "https://bank.example:443/x", "github.com/openfoam"])
    assert.equal(webLink(label, "https://evil.example/").shown, `${label} (evil.example)`, "a label cannot pass for another site");
  assert.equal(webLink("www.site.example", "https://site.example/a").shown, "www.site.example");
  assert.equal(webLink("x", "https://me:pw@site.example/").href, null);
  const found = (text) => { const m = WEB_LINK.exec(text); return m && [m[1], m[2] ?? m[0]]; };
  assert.deepEqual(found("see [Reynolds](https://en.wikipedia.org/wiki/Reynolds_(number)) now"), ["Reynolds", "https://en.wikipedia.org/wiki/Reynolds_(number)"]);
  assert.deepEqual(found("at https://site.example/page."), [undefined, "https://site.example/page"]);
  assert.deepEqual(found("(at https://en.wikipedia.org/wiki/Reynolds_(number))"), [undefined, "https://en.wikipedia.org/wiki/Reynolds_(number)"]);
  for (const text of ["[x](javascript:alert(1))", "[x](http://site.example)", "[x](data:text/html,1)"]) assert.equal(found(text), null, text);
  assert.deepEqual(matchTable(["| A | B |", "|---|:-:|", "| 1 | a \\| b |", "after"], 0), { head: ["A", "B"], rows: [["1", "a | b"]], next: 3 });
  assert.deepEqual(matchTable(["| $|u|$ | `a|b` | c |", "|--|--|--|", "| $5 | $6 | |"], 0), { head: ["$|u|$", "`a|b`", "c"], rows: [["$5", "$6", ""]], next: 3 });
  assert.equal(matchTable(["| not | a table |", "text"], 0), null);
}

// ---- source assertions ------------------------------------------------------------------------------------------
{
  const view = read("src/components/ai/JarvisMessageText.tsx");
  const math = read("src/components/ai/mathText.ts");
  const bubu = read("src/components/bubu/useBubuIntegration.tsx");
  assert.match(math, /trust: false/);
  assert.doesNotMatch(math, /trust: true|trust:true/);
  assert.match(math, /throwOnError: false/);
  assert.equal((view.match(/dangerouslySetInnerHTML/g) ?? []).length, 1, "only the KaTeX output is injected");
  assert.match(view, /dangerouslySetInnerHTML=\{\{ __html: html \}\}/);
  assert.match(view, /html === null\) return <code>\{src\}<\/code>/);
  assert.match(view, /import\("katex\/dist\/katex\.min\.css"\)/, "KaTeX CSS is lazy");
  assert.match(math, /import\("katex"\)/, "KaTeX JS is lazy");
  assert.doesNotMatch(view + math, /^import [^\n]*["']katex/m, "no static KaTeX import keeps it out of the main chunk");
  assert.doesNotMatch(view + math, /https?:\/\/[^"'\s]*katex/i, "fonts/CSS are bundled, no CDN");
  assert.match(bubu, /<JarvisMessageText marks text=\{readablePointText\(text, targetName\)\} \/>/);
  // Spec 231: target-name marks are opt-in, split out before Markdown/LaTeX and rendered as React text only.
  assert.match(view, /parse\(marks \? text : stripMarks\(text\)\)/, "other callers never render marks");
  assert.match(view, /className="jarvis-message-text__target">\{match\[1\]\}<\/strong>/);
  assert.match(view, /className="jarvis-message-text__note">\{match\[2\]\}<\/span>/);
  assert.match(view, /<code>\{stripMarks\(block\.lines\.join/, "code blocks show no marks");
  const pkg = JSON.parse(read("package.json"));
  assert.match(pkg.dependencies.katex, /^0\.16\.\d+$/, "katex is pinned exactly");
}

console.log("jarvis-math: ok");
