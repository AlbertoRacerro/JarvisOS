"""Second-reader comparison: a fresh context rewrites the function from the source, this script compares the two.

    python -m app.modules.engineering_library.review compare <entry id> <rewrite.py> <function> --who <reader> [--tolerance 1e-6]

The rewrite receives the same keyword arguments (registry symbols, SI) and returns the value of the entry's first output.
The two are compared at 60 points over the validity range of the entry (the example values scaled within the ranges, wide
where the entry states none). The result is appended to ``entries/_checks/<id>.json`` as an ``independent_rewrite_compared``
check; ``official`` needs it (see registry.level_problems). Nothing is recorded when the comparison does not pass.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import random
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import registry

POINTS = 60
TOLERANCE = 1e-6
MAX_TOLERANCE = 1e-3  # for a source that prints rounded constants (4.36 for 48/11); recorded with the check


def sample(entry: dict[str, Any], count: int = POINTS, seed: int = 11) -> list[dict[str, float]]:
    rng = random.Random(seed)
    base = entry["examples"][0]["inputs"]
    rows = []
    for _ in range(count):
        row = {}
        for item in entry["inputs"]:
            symbol = item["symbol"]
            if symbol == "heating":
                row[symbol] = float(rng.choice((0, 1)))
                continue
            center = float(base.get(symbol, item.get("default", 1.0)))
            low, high = center * 0.3, center * 3.0
            for rng_item in entry.get("ranges", []):
                if rng_item["on"] == symbol:
                    low = max(low, rng_item.get("min", low)) if "min" in rng_item else low
                    high = min(high, rng_item.get("max", high)) if "max" in rng_item else high
                    if low >= high:
                        low, high = rng_item.get("min", low), rng_item.get("max", high)
            row[symbol] = math.exp(rng.uniform(math.log(max(low, 1e-12)), math.log(max(high, low * 1.0001, 1e-11))))
        rows.append(row)
    return rows


def compare(entry: dict[str, Any], rewrite: Any) -> dict[str, Any]:
    original = registry.get_function(entry)
    target = entry["gives"][0]["name"]
    worst, used = 0.0, 0
    for row in sample(entry, POINTS * 10):  # more rows than needed: those the function refuses (see its messages) are skipped
        if used >= POINTS:
            break
        try:
            a, b = original(**row), rewrite(**row)
        except (ValueError, ZeroDivisionError, OverflowError, TypeError):
            continue
        a = a[target] if isinstance(a, dict) else a
        b = b[target] if isinstance(b, dict) else b
        if isinstance(a, complex) or isinstance(b, complex) or not (math.isfinite(a) and math.isfinite(b)):
            continue
        worst = max(worst, abs(a - b) / max(abs(a), 1e-300))
        used += 1
    return {"points": used, "max_rel_diff": worst}


def record(entry_id: str, who: str, how: str, result: dict[str, Any], tolerance: float = TOLERANCE) -> Path:
    path = registry.CHECKS_DIR / f"{entry_id}.json"
    checks = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
    checks.append({"kind": "independent_rewrite_compared", "who": who, "when": datetime.now(UTC).strftime("%Y-%m-%d"),
                   "how": how, "points": result["points"], "max_rel_diff": result["max_rel_diff"], "tolerance": tolerance})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(checks, indent=1) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["compare"])
    parser.add_argument("entry_id")
    parser.add_argument("rewrite_file")
    parser.add_argument("function")
    parser.add_argument("--who", required=True, help="the reader (fresh context) who wrote the rewrite")
    parser.add_argument("--tolerance", type=float, default=TOLERANCE,
                        help=f"relative tolerance (default {TOLERANCE:g}, at most {MAX_TOLERANCE:g}); recorded with the check")
    parser.add_argument("--how", default="rewritten from the source and the quantity name only, without seeing the first version")
    args = parser.parse_args(argv)
    if not 0 < args.tolerance <= MAX_TOLERANCE:
        print(f"tolerance must be in (0, {MAX_TOLERANCE:g}]", file=sys.stderr)
        return 2
    entry = registry.load().entries[args.entry_id]
    if args.who == entry["author"]:
        print("the rewrite cannot be by the author of the entry", file=sys.stderr)
        return 2
    spec = importlib.util.spec_from_file_location("rewrite", args.rewrite_file)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result = compare(entry, getattr(module, args.function))
    ok = result["points"] >= registry.MIN_COMPARE_POINTS and result["max_rel_diff"] <= args.tolerance
    print(json.dumps({"entry": args.entry_id, **result, "tolerance": args.tolerance, "passed": ok}))
    if ok:
        print("recorded in", record(args.entry_id, args.who, args.how, result, args.tolerance))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
