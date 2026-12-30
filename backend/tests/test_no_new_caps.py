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
LIMIT_WORD = re.compile(r"(?i)(?:^|_)(?:max|limit|cap|budget|ceiling|top_?[kn]|keep)(?:_|$)")
SIZE_KEYWORD = re.compile(r"(?i)^(?:limit|top_?[kn])$|(?:^|_)(?:max|limit|cap|budget|ceiling)_|_(?:max|limit|cap|budget|ceiling)$")
# Not a size: physical and numerical bounds, how many threads work together, and the seconds after which a dead connection is given up.
OTHER_BOUND = frozenset("""timeout seconds s ms temp temperature press pressure veloc velocity flow stress strain courant co pa k m mm ratio frac fraction
 factor error err tol tolerance residual residuals workers threads iter iters iterations""".split())
# Codes and dates that people read in short form.
SHORT_FORM = frozenset("sha digest hash hexdigest uuid hex oid headrefoid nonce iso isoformat date id stamp timestamp ts at mergedat version".split())
SQL_LIMIT = re.compile(r"\bLIMIT\s+\d+", re.IGNORECASE)
SQL = re.compile(r"\bSELECT\b", re.IGNORECASE)
JS_CUT = re.compile(r"\.(?:slice|substring|substr)\(\s*\d+\s*,\s*(?:\d+|[A-Z][A-Z_]{2,})\s*\)|\.(?:slice|substr)\(\s*-\d{1,}\s*\)")
JS_LIMIT = re.compile(r"\b(?:const|let)\s+(?:MAX|LIMIT)_?[A-Z_]*\s*=\s*[\d_]+|\b(?:const|let)\s+[A-Z_]+_(?:MAX|LIMIT|CAP)[A-Z_]*\s*=\s*[\d_]+")
SMALLEST_LENGTH = 10  # `len(parts) > 3` asks for a shape; above this it is a size


def _number(node: ast.AST | None) -> int | None:
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return _number(node.operand)
    if isinstance(node, ast.BinOp):
        parts = [n for n in (_number(node.left), _number(node.right)) if n is not None]
        return max(parts) if parts else None
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    if isinstance(node, ast.Name) and (node.id.isupper() or LIMIT_WORD.search(node.id)):
        return 1000  # a named size
    return None


def _name(node: ast.AST | None) -> str:
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""


def _is_limit(name: str | None, value: ast.AST | None, words: re.Pattern[str] = LIMIT_WORD) -> bool:
    literal = value is not None and not isinstance(value, ast.Name)
    return bool(name and literal and words.search(name) and not _other_bound(name) and (_number(value) or 0) > 1)


def _other_bound(name: str) -> bool:
    return not re.fullmatch(r"(?i)top_?k", name) and any(part in OTHER_BOUND for part in name.lower().split("_"))


def _last_name(node: ast.AST) -> str:
    """What is being cut: `entry["head_sha"]`, `str(pr.head_sha)` and `text.head_sha.strip()` all say head_sha."""
    if isinstance(node, ast.Subscript):
        return node.slice.value if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str) else _last_name(node.value)
    if isinstance(node, ast.BoolOp):
        return _last_name(node.values[0])
    if isinstance(node, ast.Call):
        name, first = _name(node.func), node.args[0] if node.args else None
        if name in ("str", "repr") and first is not None:
            return _last_name(first)
        if name == "get" and isinstance(first, ast.Constant):
            return str(first.value)
        return _last_name(node.func.value) if name in ("strip", "lower", "upper", "replace") and isinstance(node.func, ast.Attribute) else name
    return _name(node)


def _short_form(node: ast.AST) -> bool:
    return _last_name(node).lower().rsplit("_", 1)[-1] in SHORT_FORM


def python_caps(source: str) -> list[int]:
    found: list[int] = []
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            if any(_is_limit(_name(t), node.value) for t in node.targets):
                found.append(node.lineno)
        elif isinstance(node, ast.AnnAssign):
            if _is_limit(_name(node.target), node.value):
                found.append(node.lineno)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            positional = [*args.posonlyargs, *args.args]
            pairs = [*zip(reversed(positional), reversed(args.defaults), strict=False), *zip(args.kwonlyargs, args.kw_defaults, strict=True)]
            found += [a.lineno for a, default in pairs if _is_limit(a.arg, default)]
        elif isinstance(node, ast.Call):
            found += [k.value.lineno for k in node.keywords if _is_limit(k.arg, k.value, SIZE_KEYWORD)]
            option = node.args[0].value if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str) else ""
            if _name(node.func) == "add_argument" and LIMIT_WORD.search(option.lstrip("-").replace("-", "_")) and not _other_bound(option.lstrip("-").replace("-", "_")):
                found += [k.value.lineno for k in node.keywords if k.arg == "default" and (_number(k.value) or 0) > 1]
            if (_name(node.func) in ("islice", "shorten") and len(node.args) > 1 and _number(node.args[-1])) or (
                    _name(node.func) == "shorten" and any(k.arg == "width" for k in node.keywords)):
                found.append(node.lineno)
        elif isinstance(node, ast.Dict):
            found += [v.lineno for k, v in zip(node.keys, node.values, strict=True)
                      if isinstance(k, ast.Constant) and isinstance(k.value, str) and _is_limit(k.value, v, SIZE_KEYWORD)]
        elif isinstance(node, ast.Compare) and len(node.ops) == 1:
            left, right = node.left, node.comparators[0]
            if (isinstance(left, ast.Call) and _name(left.func) == "len" and isinstance(node.ops[0], (ast.Gt, ast.GtE, ast.LtE, ast.Lt))
                    and isinstance(right, ast.Constant) and (_number(right) or 0) >= SMALLEST_LENGTH):
                found.append(node.lineno)
        elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
            cut = node.slice
            ends = cut.upper is not None and (_number(cut.upper) or 0) > 2
            tail = cut.upper is None and isinstance(cut.lower, ast.UnaryOp) and (_number(cut.lower) or 0) > 2
            if (ends or tail) and not _short_form(node.value):
                found.append(node.lineno)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and SQL_LIMIT.search(node.value) and SQL.search(node.value):
            found += [node.lineno] * sum(int(m.group().split()[1]) > 1 for m in SQL_LIMIT.finditer(node.value))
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


def write_baseline() -> int:
    before = Counter(json.loads(BASELINE.read_text(encoding="utf-8")))
    counts = {name: len(lines) for name, lines in scan().items()}
    for name in sorted(name for name, count in counts.items() if count > before[name]):
        print(f"MORE CAPS THAN BEFORE, look at them before committing: {name}: {before[name]} -> {counts[name]}")
    BASELINE.write_text(json.dumps(counts, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return sum(counts.values())


def test_no_new_cap() -> None:
    allowed = Counter(json.loads(BASELINE.read_text(encoding="utf-8")))
    now = scan()
    more = [f"{name}: {len(lines)} caps, {allowed[name]} before; look at lines {', '.join(map(str, sorted(set(lines))))}"
            for name, lines in now.items() if len(lines) > allowed[name]]
    assert not more, ("A new cap (AGENTS.md, first rule). Remove it and deliver everything another way; if it is extremely necessary, "
                      "write the evidence in a `cap:` comment beside it.\n" + "\n".join(more))
    fewer = [name for name, count in allowed.items() if count > len(now.get(name, []))]
    assert not fewer, ("Caps were removed: good. Lower the list, so that no new one takes their place: "
                       "`python backend/tests/test_no_new_caps.py`.\n" + "\n".join(fewer))


def test_the_check_sees_caps_and_nothing_else(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    caps = ["MAX_TEXT_CHARS = 400", "def f(rows, limit=30): pass", "a = rows[0][:160]", "a = rows[-4:]", "a = update_text[:300]",
            "a = shared_rows[0:300]", "a = text[3:120]", "a = rows[:KEEP]", "a = text[:limit - 1]", "a = len(text) > 400",
            'p.add_argument("--limit", default=10)', 'a = {"limit": 30}', "a = islice(rows, 20)", "a = textwrap.shorten(text, width=80)",
            'a = "SELECT x FROM t LIMIT 50"', "self.max_chars = 500", "f(max_length=80)", "MAX_THREAD_MESSAGES = 20",
            "MAX_LITERATURE_BYTES = 500", "a = version.version_label[:500]", "top_k = 5"]
    fine = ["short = head_sha[:8]", "a = stamp[:16]", "MAX_VELOCITY_RATIO = 3", "TIMEOUT_SECONDS = 30", "a = rows[1:]", "a = len(parts) > 3",
            "ThreadPoolExecutor(max_workers=4)", "f(max_iter=50)", "np.clip(v, max=5)", 'a = "SELECT x FROM t LIMIT 1"',
            "# cap: the operating system refuses more", "ARGUMENT_LIMIT_BYTES = 131_072"]
    sample.write_text("\n".join([*caps, *fine]) + "\n", encoding="utf-8")
    assert sorted(set(caps_in(sample))) == list(range(1, len(caps) + 1))
    page = tmp_path / "page.tsx"
    page.write_text("const MAX_ROWS = 6;\nrows.slice(0, 6)\nrows.slice(0, LIMIT)\nrows.slice(1)\nrows.slice(0, index)\n", encoding="utf-8")
    assert caps_in(page) == [1, 2, 3]


if __name__ == "__main__":
    print(write_baseline(), "caps still listed")
