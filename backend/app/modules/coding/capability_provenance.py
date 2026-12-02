"""Deterministic read-only capability provenance tracer (Spec 403)."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

_SKIP_DIR_NAMES = frozenset({
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "dist",
    "build",
    ".turbo",
    ".next",
})

_MAX_FILE_BYTES = 512 * 1024
_PR_REF_RE = re.compile(r"#(\d+)")
_COMMIT_PR_RE = re.compile(r"\(#(\d+)\)")
_SPEC_TRAILING_NUM_RE = re.compile(r"-\d+$")

_UI_SCAN_ROOTS: tuple[tuple[str, str], ...] = (
    ("frontend/src/app", "navigation_or_target"),
    ("frontend/src/pages", "page"),
    ("frontend/src/components", "component"),
)

_UI_EXTENSIONS = frozenset({".ts", ".tsx", ".js", ".jsx", ".mjs", ".css"})
_BACKEND_EXTENSIONS = frozenset({".py", ".toml"})


def validate_query(query: str) -> str:
    """Validate and normalize a capability provenance query."""
    if not isinstance(query, str):
        raise ValueError("query must be a string")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in query):
        raise ValueError("query must not contain control characters")
    stripped = query.strip()
    if not stripped:
        raise ValueError("query must not be empty")
    if len(stripped) > 200:
        raise ValueError("query must be at most 200 characters")
    return stripped


def clamp_limit(limit: int) -> int:
    """Clamp limit to [1, 30]."""
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValueError("limit must be an integer")
    return max(1, min(30, limit))


def _strip_markdown_links(text: str) -> str:
    return re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text).strip()


def _find_spec_file(repo_root: Path, spec_id: str) -> str | None:
    specs_dir = repo_root / "docs" / "specs"
    if not specs_dir.is_dir():
        return None
    prefix = f"{spec_id}-"
    exact = f"{spec_id}.md"
    for entry in sorted(specs_dir.iterdir()):
        if not entry.is_file() or entry.suffix != ".md":
            continue
        if entry.name == exact or entry.name.startswith(prefix):
            return entry.relative_to(repo_root).as_posix()
    return None


def _parse_status_rows(repo_root: Path) -> list[dict[str, Any]]:
    status_path = repo_root / "docs" / "specs" / "STATUS.md"
    if not status_path.is_file():
        return []
    try:
        lines = status_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []

    rows: list[dict[str, Any]] = []
    in_registry = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("## "):
            in_registry = stripped == "## Registry"
            continue
        if not in_registry or not stripped.startswith("|"):
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if len(cells) < 6:
            continue
        spec_id = cells[0]
        if not spec_id or spec_id in {"Spec", "---"} or set(spec_id) <= {"-"}:
            continue
        status = cells[1]
        pr_cell = cells[2]
        title = _strip_markdown_links(cells[3])
        deps_cell = cells[4]
        description = _strip_markdown_links(cells[5])
        prs = [int(m) for m in _PR_REF_RE.findall(pr_cell)]
        dependencies = [
            dep.strip()
            for dep in deps_cell.split(",")
            if dep.strip() and dep.strip() not in {"—", "-", "none"}
        ]
        rows.append({
            "spec_id": spec_id,
            "status": status,
            "prs": prs,
            "title": title,
            "dependencies": dependencies,
            "description": description,
            "spec_path": _find_spec_file(repo_root, spec_id),
        })
    return rows


def _match_specs(repo_root: Path, query: str, limit: int) -> list[dict[str, Any]]:
    q_lower = query.lower()
    matched: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for row in _parse_status_rows(repo_root):
        haystack = " ".join([
            row["spec_id"],
            row["title"],
            " ".join(f"#{p}" for p in row["prs"]),
            row["description"],
        ]).lower()
        if row["spec_id"].lower() == q_lower or q_lower in haystack:
            matched.append(row)
            seen_ids.add(row["spec_id"].lower())
            if len(matched) >= limit:
                return matched

    specs_dir = repo_root / "docs" / "specs"
    if specs_dir.is_dir() and len(matched) < limit:
        for entry in sorted(specs_dir.iterdir()):
            if not entry.is_file() or entry.suffix != ".md":
                continue
            if entry.name in {"STATUS.md", "SPEC_TEMPLATE.md"}:
                continue
            spec_id = entry.stem.split("-", 1)[0]
            if spec_id.lower() in seen_ids:
                continue
            rel = entry.relative_to(repo_root).as_posix()
            try:
                head_text = entry.read_text(encoding="utf-8", errors="replace")[:4096]
            except OSError:
                continue
            if q_lower in entry.name.lower() or q_lower in head_text.lower():
                first_line = head_text.splitlines()[0].lstrip("# ").strip() if head_text else entry.stem
                matched.append({
                    "spec_id": spec_id,
                    "status": "unknown",
                    "prs": [],
                    "title": first_line,
                    "dependencies": [],
                    "description": "",
                    "spec_path": rel,
                })
                seen_ids.add(spec_id.lower())
                if len(matched) >= limit:
                    break
    return matched


def _build_search_terms(query: str, spec_matches: list[dict[str, Any]]) -> list[str]:
    terms: list[str] = []
    q_lower = query.lower()
    terms.append(q_lower)
    if "-" in q_lower and "_" not in q_lower:
        terms.append(q_lower.replace("-", "_"))
    elif "_" in q_lower and "-" not in q_lower:
        terms.append(q_lower.replace("_", "-"))

    for spec in spec_matches:
        spec_id = str(spec.get("spec_id", "")).lower()
        title = str(spec.get("title", "")).strip()
        if not title:
            continue
        if spec_id == q_lower or q_lower in title.lower():
            base = _SPEC_TRAILING_NUM_RE.sub("", title).strip().lower()
            for candidate in (base, base.replace("-", "_"), base.replace("_", "-")):
                if len(candidate) >= 4 and candidate not in terms:
                    terms.append(candidate)
    return terms


def _iter_files(base_dir: Path, extensions: frozenset[str]) -> list[Path]:
    if not base_dir.is_dir():
        return []
    found: list[Path] = []
    for root, dirs, files in os.walk(base_dir):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIR_NAMES and not d.startswith("."))
        for fname in sorted(files):
            if fname.startswith("."):
                continue
            fpath = Path(root) / fname
            if fpath.suffix.lower() in extensions:
                found.append(fpath)
    return found


def _scan_directory_matches(
    repo_root: Path,
    rel_dir: str,
    kind_resolver: Any,
    extensions: frozenset[str],
    terms: list[str],
    limit: int,
) -> list[dict[str, Any]]:
    base_dir = repo_root / rel_dir
    matches: list[dict[str, Any]] = []
    for fpath in _iter_files(base_dir, extensions):
        try:
            if fpath.stat().st_size > _MAX_FILE_BYTES:
                continue
            text = fpath.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel_path = fpath.relative_to(repo_root).as_posix()
        kind = kind_resolver(fpath)
        file_matched = False
        for line_no, line in enumerate(text.splitlines(), start=1):
            lower_line = line.lower()
            if any(term in lower_line for term in terms):
                matches.append({
                    "path": rel_path,
                    "line": line_no,
                    "excerpt": line.strip()[:200],
                    "kind": kind,
                })
                file_matched = True
                break
        if not file_matched and any(term in rel_path.lower() for term in terms):
            matches.append({
                "path": rel_path,
                "line": 1,
                "excerpt": rel_path,
                "kind": kind,
            })
        if len(matches) >= limit:
            break
    return matches


def _scan_ui_matches(repo_root: Path, terms: list[str], limit: int) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for rel_dir, kind in _UI_SCAN_ROOTS:
        remaining = limit - len(results)
        if remaining <= 0:
            break
        results.extend(
            _scan_directory_matches(
                repo_root,
                rel_dir,
                lambda _p, k=kind: k,
                _UI_EXTENSIONS,
                terms,
                remaining,
            )
        )
    return results[:limit]


def _backend_kind(fpath: Path) -> str:
    if fpath.name == "module.toml":
        return "module_manifest"
    if "route" in fpath.name:
        return "route"
    return "backend_module"


def _scan_backend_matches(repo_root: Path, terms: list[str], limit: int) -> list[dict[str, Any]]:
    return _scan_directory_matches(
        repo_root,
        "backend/app/modules",
        _backend_kind,
        _BACKEND_EXTENSIONS,
        terms,
        limit,
    )


def _run_git(repo_root: Path, args: list[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["git", *args],
            cwd=repo_root,
            capture_output=True,
            text=True,
            shell=False,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _parse_git_log_output(stdout: str) -> list[dict[str, Any]]:
    commits: list[dict[str, Any]] = []
    for line in stdout.splitlines():
        parts = line.split("\x1f")
        if len(parts) < 4:
            continue
        sha, short_sha, date, subject = parts[0], parts[1], parts[2], parts[3]
        pr_numbers = [int(m) for m in _COMMIT_PR_RE.findall(subject)]
        commits.append({
            "sha": sha,
            "short_sha": short_sha,
            "date": date,
            "subject": subject,
            "pr_numbers": pr_numbers,
        })
    return commits


def _trace_git_history(
    repo_root: Path,
    query: str,
    matched_paths: list[str],
    limit: int,
) -> tuple[str, list[dict[str, Any]], dict[str, Any] | None]:
    probe = _run_git(repo_root, ["rev-parse", "--is-inside-work-tree"])
    if probe is None or probe.returncode != 0 or probe.stdout.strip() != "true":
        return "unavailable", [], None

    fmt = "%H%x1f%h%x1f%aI%x1f%s"
    commits: list[dict[str, Any]] = []

    if matched_paths:
        res = _run_git(
            repo_root,
            ["log", f"-n{limit}", "--date=iso-strict", f"--format={fmt}", "--", *matched_paths[:20]],
        )
        if res is not None and res.returncode == 0:
            commits = _parse_git_log_output(res.stdout)

    if not commits:
        res = _run_git(
            repo_root,
            ["log", f"-n{limit}", "--date=iso-strict", f"--format={fmt}", f"--grep={query}", "-i"],
        )
        if res is not None and res.returncode == 0:
            commits = _parse_git_log_output(res.stdout)

    last_change = commits[0] if commits else None
    return "available", commits, last_change


def _compute_verdict(
    spec_matches: list[dict[str, Any]],
    backend_matches: list[dict[str, Any]],
    ui_matches: list[dict[str, Any]],
) -> str:
    has_spec = bool(spec_matches)
    has_backend = bool(backend_matches)
    has_ui = bool(ui_matches)

    if (has_backend or has_spec) and has_ui:
        return "present_and_registered"
    if has_backend and not has_ui:
        return "present_in_code_not_ui_registered"
    if has_ui and not has_backend and not has_spec:
        return "ui_only"
    if has_spec and not has_backend and not has_ui:
        return "spec_only_not_implemented"
    return "not_found"


def _build_summary(
    query: str,
    verdict: str,
    spec_matches: list[dict[str, Any]],
    backend_matches: list[dict[str, Any]],
    ui_matches: list[dict[str, Any]],
    last_change: dict[str, Any] | None,
) -> str:
    if verdict == "present_and_registered":
        base = (
            f"Capability '{query}' is implemented and registered in UI "
            f"({len(spec_matches)} spec(s), {len(backend_matches)} backend match(es), "
            f"{len(ui_matches)} UI match(es))."
        )
    elif verdict == "present_in_code_not_ui_registered":
        base = (
            f"Capability '{query}' is present in backend code without UI registration "
            f"({len(spec_matches)} spec(s), {len(backend_matches)} backend match(es))."
        )
    elif verdict == "ui_only":
        base = (
            f"Capability '{query}' appears only in UI files "
            f"({len(ui_matches)} UI match(es), no matching spec or backend module)."
        )
    elif verdict == "spec_only_not_implemented":
        base = (
            f"Capability '{query}' is documented in specs/STATUS only "
            f"({len(spec_matches)} spec(s), no matching backend or UI code)."
        )
    else:
        return f"No spec, backend module, or UI registration matched '{query}'."

    if last_change:
        prs = last_change.get("pr_numbers") or []
        pr_suffix = f" (PR {', '.join(f'#{p}' for p in prs)})" if prs else ""
        return f"{base} Last change: {last_change['short_sha']}{pr_suffix} — {last_change['subject']}"
    return base


def trace_capability(repo_root: Path, query: str, *, limit: int = 10) -> dict[str, Any]:
    """Trace a capability across specs/STATUS, backend modules, UI registration, and git history."""
    clean_query = validate_query(query)
    clamped_limit = clamp_limit(limit)
    resolved_root = Path(repo_root).resolve()

    spec_matches = _match_specs(resolved_root, clean_query, clamped_limit)
    terms = _build_search_terms(clean_query, spec_matches)
    ui_matches = _scan_ui_matches(resolved_root, terms, clamped_limit)
    backend_matches = _scan_backend_matches(resolved_root, terms, clamped_limit)

    matched_paths: list[str] = []
    for item in [*spec_matches, *backend_matches, *ui_matches]:
        path = item.get("spec_path") if "spec_path" in item else item.get("path")
        if isinstance(path, str) and path and path not in matched_paths:
            matched_paths.append(path)

    git_status, commits, last_change = _trace_git_history(
        resolved_root, clean_query, matched_paths, clamped_limit
    )
    verdict = _compute_verdict(spec_matches, backend_matches, ui_matches)
    summary = _build_summary(
        clean_query, verdict, spec_matches, backend_matches, ui_matches, last_change
    )

    return {
        "query": clean_query,
        "limit": clamped_limit,
        "verdict": verdict,
        "summary": summary,
        "specs": spec_matches,
        "ui_matches": ui_matches,
        "backend_matches": backend_matches,
        "git_status": git_status,
        "commits": commits,
        "last_change": last_change,
    }
