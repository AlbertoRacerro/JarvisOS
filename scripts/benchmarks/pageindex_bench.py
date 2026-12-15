#!/usr/bin/env python3
"""PageIndex arm of the PDF retrieval comparison (spec 488), plus the comparison report.

The `pageindex` library is installed separately (never vendored, never in requirements) and imported lazily. It is
reached only through a loopback OpenAI-compatible endpoint with a dummy key; the script refuses any other setup.

    pageindex_bench.py run --questions q.json --pdf-dir pdfs/ --model NAME --out result.json
    pageindex_bench.py report bench_pages.json bench_structured.json pageindex_result.json

Missing measurements stay null; a failed question is a miss with its error, never excluded.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import statistics
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

DUMMY_KEY = "sk-local-dummy"
PROMPT_VERSION = "tree-navigation-v1"
RETRIEVAL_PATH = "tree_prompt"  # the library's own retrieval was not verified to run locally; see PROMPT below
MAX_SELECTIONS = 3
PROMPT = (
    "You locate where a question is answered inside PDF documents. Each document below is a section tree: "
    "node_id, title, start_index and end_index (1-based inclusive pages) and a summary.\n"
    "Pick up to 3 page ranges, best first, each inside one document.\n"
    'Answer with JSON only: {"selections": [{"file": "<document file name>", "start": <page>, "end": <page>, '
    '"title": "<section title>"}]}\n\n'
    "QUESTION: {question}\n\nDOCUMENTS:\n{trees}\n"
)


class GuardError(RuntimeError):
    pass


def loopback_host(url: str) -> str:
    """Return the host of an http(s) loopback URL, else raise GuardError."""
    parsed = urlparse(url)
    host = parsed.hostname
    if parsed.scheme not in {"http", "https"} or not host:
        raise GuardError("OPENAI_BASE_URL must be an http(s) URL")
    if host != "localhost":
        try:
            if not ipaddress.ip_address(host).is_loopback:
                raise GuardError(f"OPENAI_BASE_URL host {host!r} is not loopback")
        except ValueError as exc:
            raise GuardError(f"OPENAI_BASE_URL host {host!r} is not loopback") from exc
    return host


def check_environment(env: dict[str, str]) -> str:
    """Refuse non-loopback endpoints and other provider keys; return the endpoint host."""
    for name in ("ANTHROPIC_API_KEY", "OPENROUTER_API_KEY"):
        if env.get(name):
            raise GuardError(f"{name} is set; refusing to run next to a cloud provider key")
    if env.get("OPENAI_API_KEY", DUMMY_KEY) != DUMMY_KEY:
        raise GuardError("OPENAI_API_KEY is set to a real-looking value; only the dummy key is allowed")
    base = env.get("OPENAI_BASE_URL")
    if not base:
        raise GuardError("OPENAI_BASE_URL is required and must point at the local model endpoint")
    return loopback_host(base)


def prepare_environment(env: dict[str, str] | None = None) -> str:
    """Guard `env` (default os.environ), pin the dummy key and LiteLLM's local cost map; return the host."""
    target = os.environ if env is None else env
    host = check_environment(dict(target))
    target["OPENAI_API_KEY"] = DUMMY_KEY
    target["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    # pageindex downloads LiteLLM's published model map unless the local map was set by the caller (not by its marker)
    target.pop("_PAGEINDEX_LOCAL_MODEL_MAP", None)
    target.pop("LITELLM_MODEL_COST_MAP_URL", None)
    return host


# ---------------------------------------------------------------- scoring

def _page_of(expected: str) -> tuple[str, int] | None:
    match = re.fullmatch(r"(.+)#p(\d+)", expected)
    return (match.group(1), int(match.group(2))) if match else None


def selection_matches(expected: str, selection: dict[str, Any]) -> bool:
    """Same rule as the bench: file#pN is a hit when N is inside the range, a file name when the file is selected,
    anything else when it equals the selected section title (or `<file> — <title>`)."""
    file = selection.get("file", "")
    page = _page_of(expected)
    if page is not None:
        return page[0] == file and selection["start"] <= page[1] <= selection["end"]
    title = selection.get("title") or ""
    return expected in {file, title, f"{file} — {title}"}


def score_question(question: dict[str, Any], selections: list[dict[str, Any]]) -> dict[str, Any]:
    expected = question["expected_ids"]
    accepted = question.get("accepted_ids", [])
    rank = next(
        (position for position, selection in enumerate(selections, 1)
         if any(selection_matches(item, selection) for item in (*expected, *accepted))),
        None,
    )
    first = selections[0] if selections else None
    return {
        "first_matching_rank": rank,
        "hit": rank is not None,
        "range_width": first["end"] - first["start"] + 1 if first else None,
    }


def _clean_selections(raw: object) -> list[dict[str, Any]]:
    selections = []
    for item in raw if isinstance(raw, list) else []:
        try:
            start, end = int(item["start"]), int(item["end"])
            file = str(item["file"])
        except (KeyError, TypeError, ValueError):
            continue
        if 1 <= start <= end:
            selections.append({"file": file, "start": start, "end": end, "title": str(item.get("title") or "")})
    return selections[:MAX_SELECTIONS]


# ---------------------------------------------------------------- run

IndexFn = Callable[[Path], tuple[dict[str, Any], dict[str, int | None]]]
SelectFn = Callable[[str, dict[str, Any]], tuple[list[dict[str, Any]], dict[str, int | None]]]


def run_questions(
    questions: list[dict[str, Any]], pdf_dir: Path, *, index_fn: IndexFn, select_fn: SelectFn,
    model: str, library_version: str | None, endpoint_host: str,
) -> dict[str, Any]:
    """Index every PDF, then answer every question. All model work goes through `index_fn` and `select_fn`."""
    trees: dict[str, Any] = {}
    index_calls: int | None = None
    index_tokens: int | None = None
    started = time.perf_counter()
    for pdf in sorted(pdf_dir.rglob("*.pdf")):
        if pdf.is_symlink():
            raise ValueError("PDF symlinks are not allowed")
        tree, usage = index_fn(pdf)
        trees[pdf.relative_to(pdf_dir).as_posix()] = tree
        index_calls = _add(index_calls, usage.get("calls"))
        index_tokens = _add(index_tokens, usage.get("tokens"))
    index_build_seconds = time.perf_counter() - started
    results = []
    for question in questions:
        entry: dict[str, Any] = {"id": question.get("id"), "query": question.get("query")}
        began = time.perf_counter()
        try:
            selections, usage = select_fn(question["query"], trees)
            selections = _clean_selections(selections)
            entry.update(score_question(question, selections))
            entry.update(selections=selections, calls=usage.get("calls"), tokens=usage.get("tokens"), error=None)
        except Exception as exc:  # a failed question is a miss with its error
            entry.update(first_matching_rank=None, hit=False, range_width=None, selections=[],
                         calls=None, tokens=None, error=f"{type(exc).__name__}: {exc}")
        entry["wall_seconds"] = time.perf_counter() - began
        results.append(entry)
    return {
        "arm": "pageindex", "model": model, "library_version": library_version, "endpoint_host": endpoint_host,
        "retrieval_path": RETRIEVAL_PATH, "prompt_version": PROMPT_VERSION,
        "index_build_seconds": index_build_seconds, "index_calls": index_calls, "index_tokens": index_tokens,
        "questions": results,
    }


def _add(total: int | None, value: int | None) -> int | None:
    if value is None:
        return total
    return value + (total or 0)


# ---------------------------------------------------------------- real library (never imported by tests)

class _UsageMeter:
    """Counts litellm.completion calls and tokens; stays None when nothing was observed."""

    def __init__(self) -> None:
        self.calls = 0
        self.tokens = 0
        self._litellm: Any = None
        self._original: Any = None

    def __enter__(self) -> _UsageMeter:
        import litellm  # type: ignore[import-not-found]

        # indexing calls litellm.acompletion, the selection prompt litellm.completion; both are looked up per call
        self._litellm, self._original = litellm, (litellm.completion, litellm.acompletion)
        completion, acompletion = self._original

        def count(response: Any) -> Any:
            self.calls += 1
            self.tokens += int(getattr(getattr(response, "usage", None), "total_tokens", 0) or 0)
            return response

        def counted(*args: Any, **kwargs: Any) -> Any:
            return count(completion(*args, **kwargs))

        async def acounted(*args: Any, **kwargs: Any) -> Any:
            return count(await acompletion(*args, **kwargs))

        litellm.completion, litellm.acompletion = counted, acounted
        return self

    def __exit__(self, *exc: object) -> None:
        self._litellm.completion, self._litellm.acompletion = self._original

    def usage(self) -> dict[str, int | None]:
        return {"calls": self.calls or None, "tokens": self.tokens or None}


def _real_functions(model: str) -> tuple[IndexFn, SelectFn, str | None]:
    import importlib
    from importlib.metadata import PackageNotFoundError, version

    pageindex = importlib.import_module("pageindex")
    # the library loads a .env found from the working directory at import; refuse anything it added
    check_environment(dict(os.environ))
    try:
        library_version: str | None = version("pageindex")
    except PackageNotFoundError:
        library_version = getattr(pageindex, "__version__", None)
    build = getattr(pageindex, "page_index", None)
    if build is None:
        raise RuntimeError("the installed pageindex library has no page_index() entry point")

    def index_fn(pdf: Path) -> tuple[dict[str, Any], dict[str, int | None]]:
        with _UsageMeter() as meter:
            result = build(str(pdf), model=f"openai/{model}")
        tree = result.get("structure", result) if isinstance(result, dict) else result
        return {"structure": tree}, meter.usage()

    def select_fn(question: str, trees: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, int | None]]:
        listing = "\n".join(f"### {file}\n{json.dumps(tree['structure'], ensure_ascii=False)}"
                            for file, tree in trees.items())
        with _UsageMeter() as meter:
            import litellm  # type: ignore[import-not-found]

            reply = litellm.completion(
                model=f"openai/{model}", temperature=0,
                messages=[{"role": "user", "content": PROMPT.replace("{question}", question)
                           .replace("{trees}", listing)}],
            )
        text = reply.choices[0].message.content or ""
        found = re.search(r"\{.*\}", text, re.DOTALL)
        data = json.loads(found.group(0)) if found else {}
        return data.get("selections", []), meter.usage()

    return index_fn, select_fn, library_version


# ---------------------------------------------------------------- report

def _load_arm(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        data = {"questions": data}
    data.setdefault("arm", path.stem)
    return data


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def summarize_arm(arm: dict[str, Any]) -> dict[str, Any]:
    questions = arm.get("questions", [])
    errors = len([q for q in questions if q.get("error")]) + len(arm.get("errors", []))
    total = len(questions) + len(arm.get("errors", []))
    ranks = [q.get("first_matching_rank") for q in questions]
    def top(n: int) -> float | None:
        return sum(r is not None and r <= n for r in ranks) / total if total else None
    answered = len(questions) - len([q for q in questions if q.get("error")])
    walls = [q["wall_seconds"] for q in questions if q.get("wall_seconds") is not None]
    widths = [q["range_width"] for q in questions if q.get("range_width") is not None]
    tokens = [q["tokens"] for q in questions if q.get("tokens") is not None]
    return {
        "arm": arm["arm"], "questions": total, "top1": top(1), "top3": top(3), "answered": answered,
        "errors": errors, "median_wall_seconds": _median(walls),
        "index_build_seconds": arm.get("index_build_seconds"),
        "index_tokens": arm.get("index_tokens"),
        "median_question_tokens": _median(tokens), "median_range_width": _median(widths),
        "model": arm.get("model"), "library_version": arm.get("library_version"),
        "retrieval_path": arm.get("retrieval_path"),
    }


def build_report(paths: list[Path]) -> list[dict[str, Any]]:
    return [summarize_arm(_load_arm(path)) for path in paths]


def format_report(rows: list[dict[str, Any]]) -> str:
    def cell(value: Any) -> str:
        if value is None:
            return "missing"
        return f"{value:.2f}" if isinstance(value, float) else str(value)

    columns = ("arm", "questions", "top1", "top3", "answered", "errors", "median_wall_seconds",
               "index_build_seconds", "index_tokens", "median_question_tokens", "median_range_width")
    lines = ["\t".join(columns)]
    lines += ["\t".join(cell(row[column]) for column in columns) for row in rows]
    for row in rows:
        if row["model"] or row["retrieval_path"]:
            lines.append(f"# {row['arm']}: model={cell(row['model'])} library={cell(row['library_version'])} "
                         f"path={cell(row['retrieval_path'])}")
    return "\n".join(lines)


# ---------------------------------------------------------------- cli

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--questions", type=Path, required=True)
    run.add_argument("--pdf-dir", type=Path, required=True)
    run.add_argument("--model", required=True)
    run.add_argument("--out", type=Path, required=True)
    report = sub.add_parser("report")
    report.add_argument("results", type=Path, nargs="+")
    args = parser.parse_args(argv)
    if args.command == "report":
        print(format_report(build_report(args.results)))
        return 0
    try:
        host = prepare_environment()
        index_fn, select_fn, library_version = _real_functions(args.model)
    except GuardError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    payload = json.loads(args.questions.read_text(encoding="utf-8"))
    questions = payload["questions"] if isinstance(payload, dict) else payload
    result = run_questions(questions, args.pdf_dir, index_fn=index_fn, select_fn=select_fn, model=args.model,
                           library_version=library_version, endpoint_host=host)
    args.out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(format_report([summarize_arm(result)]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
