"""AGENTS.md, first rule: no caps. This test refuses a new one.

It counts, file by file, the places where code sets a fixed size limit or shortens text or lists to a fixed length, and compares them
with `no_new_caps_baseline.json`, the list of those still to remove. A count may only go down. A cap that is really
necessary carries the evidence in a `cap:` comment on its line or just above it, and is then not counted.
"""
from __future__ import annotations

import ast
import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINE = Path(__file__).with_name("no_new_caps_baseline.json")
LIMIT_WORD = re.compile(r"(?i)(?:^|_)(?:max|limit|cap|budget|ceiling|top_?[kn])(?:_|$)")
# Not a size: physical and numerical bounds, and the seconds after which a dead connection is given up.
OTHER_BOUND = re.compile(r"(?i)timeout|seconds|_s$|_ms$|temp|press|veloc|flow|stress|strain|courant|_co$|_pa$|_k$|_m$|_mm$|ratio|frac|factor|error|toler|residual")
DIGEST = re.compile(r"(?i)sha|digest|hash|uuid|hex|oid|nonce|iso|date|_id\b|\bid\b|\.id")
JS_CUT = re.compile(r"\.(?:slice|substring|substr)\(\s*0\s*,\s*\d{2,}\s*\)")
JS_LIMIT = re.compile(r"\b(?:const|let)\s+(?:MAX|LIMIT)_?[A-Z_]*\s*=\s*[\d_]+|\b(?:const|let)\s+[A-Z_]+_(?:MAX|LIMIT|CAP)[A-Z_]*\s*=\s*[\d_]+")


def _number(node: ast.AST | None) -> int | None:
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return _number(node.operand)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mult, ast.Pow, ast.LShift)):
        return 1000 if _number(node.left) is not None and _number(node.right) is not None else None
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    return None


def _is_limit(name: str | None, value: ast.AST | None) -> bool:
    return bool(name and LIMIT_WORD.search(name) and not OTHER_BOUND.search(name) and (_number(value) or 0) > 1)


def python_caps(source: str) -> list[int]:
    found: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Assign):
            if any(_is_limit(getattr(t, "id", None), node.value) for t in node.targets):
                found.append(node.lineno)
        elif isinstance(node, ast.AnnAssign):
            if _is_limit(getattr(node.target, "id", None), node.value):
                found.append(node.lineno)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            positional = [*args.posonlyargs, *args.args]
            pairs = [*zip(reversed(positional), reversed(args.defaults), strict=False), *zip(args.kwonlyargs, args.kw_defaults, strict=True)]
            found += [a.lineno for a, default in pairs if _is_limit(a.arg, default)]
        elif isinstance(node, ast.keyword):
            if _is_limit(node.arg, node.value):
                found.append(node.value.lineno)
        elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
            cut = node.slice
            head = cut.lower is None and (_number(cut.upper) or 0) > 2
            tail = cut.upper is None and isinstance(cut.lower, ast.UnaryOp) and (_number(cut.lower) or 0) > 2
            if (head or tail) and not DIGEST.search(ast.unparse(node.value)):
                found.append(node.lineno)
    return found


def script_caps(source: str) -> list[int]:
    return [n for n, line in enumerate(source.splitlines(), 1) if JS_CUT.search(line) or JS_LIMIT.search(line)]


def caps_in(path: Path) -> list[int]:
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()

    def justified(number: int) -> bool:
        if "cap:" in lines[number - 1]:
            return True
        above = number - 2
        while above >= 0 and lines[above].lstrip().startswith(("#", "//")):
            if "cap:" in lines[above]:
                return True
            above -= 1
        return False

    return [n for n in (python_caps(source) if path.suffix == ".py" else script_caps(source)) if not justified(n)]


def scan() -> dict[str, list[int]]:
    files = [*(ROOT / "scripts").glob("*.py"), *(ROOT / "backend/app").rglob("*.py"),
             *(p for ext in ("ts", "tsx") for p in (ROOT / "frontend/src").rglob(f"*.{ext}") if "generated" not in p.parts)]
    return {str(p.relative_to(ROOT)): found for p in sorted(files) if (found := caps_in(p))}


def test_no_new_cap() -> None:
    allowed = Counter(json.loads(BASELINE.read_text(encoding="utf-8")))
    more = [f"{name}: {len(lines)} caps, {allowed[name]} before; look at lines {', '.join(map(str, sorted(set(lines))))}"
            for name, lines in scan().items() if len(lines) > allowed[name]]
    assert not more, ("A new cap (AGENTS.md, first rule). Remove it and deliver everything another way; if it is extremely necessary, "
                      "write the evidence in a `cap:` comment beside it.\n" + "\n".join(more))


def test_the_check_sees_caps_and_nothing_else(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(
        "MAX_TEXT_CHARS = 400\n"
        "def f(rows, limit=30):\n"
        "    title = rows[0][:160]\n"
        "    return rows[-4:]\n"
        "short = head_sha[:8]\n"
        "MAX_VELOCITY_RATIO = 3\n"
        "TIMEOUT_SECONDS = 30\n"
        "# cap: the operating system refuses more\n"
        "ARGUMENT_LIMIT_BYTES = 131_072\n"
        "rest = rows[1:]\n", encoding="utf-8")
    assert sorted(caps_in(sample)) == [1, 2, 3, 4]
    page = tmp_path / "page.tsx"
    page.write_text("const MAX_ROWS = 6;\nrows.slice(0, 20)\nrows.slice(1)\n", encoding="utf-8")
    assert caps_in(page) == [1, 2]
