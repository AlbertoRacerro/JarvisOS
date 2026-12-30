"""Strictly read-only JarvisOS repository and private pack code/doc read tool."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

from app.core import packs
from app.modules.agents.hermes.document_counts import DocumentCounts
from app.modules.agents.hermes.ip_boundary import (
    CLOUD_IP_MODE_NO_CLOUD,
    CLOUD_IP_MODE_SANITIZED,
    check_sensitivity_floor,
    is_local_route,
    log_cloud_boundary_event,
    resolve_cloud_ip_mode,
    sanitize_record,
    sanitize_text,
)
from app.modules.ai.agent_contracts import CapabilityGrantRef, StructuredToolCall
from app.modules.coding import relay_monitor
from app.modules.coding.capability_provenance import trace_capability

_ALLOWED_OPS = frozenset({"list", "find", "search", "read", "provenance", "calls"})

_OP_ALLOWED_KEYS = {
    "list": {"op", "scope", "pack_id", "path", "limit"},
    "find": {"op", "scope", "pack_id", "path", "query", "limit"},
    "search": {"op", "scope", "pack_id", "path", "query", "limit"},
    "read": {"op", "scope", "pack_id", "path", "start_line", "max_lines"},
    "provenance": {"op", "query", "limit"},
    "calls": {"op", "scope", "query", "limit"},
}
_KNOWN_KEYS = frozenset().union(*_OP_ALLOWED_KEYS.values())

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


def _repo_root() -> Path:
    return relay_monitor.relay_repo().resolve()


def _is_secret_like(name: str) -> bool:
    lower = name.lower()
    if lower.startswith(".env"):
        return True
    if lower.endswith(".pem") or lower.endswith(".key"):
        return True
    if lower.startswith("id_rsa"):
        return True
    if "secret" in lower:
        return True
    if "credential" in lower:
        return True
    if ".sqlite" in lower:
        return True
    return False


def _is_binary_file(file_path: Path) -> bool:
    try:
        with open(file_path, "rb") as f:
            chunk = f.read(4096)
            return b"\x00" in chunk
    except OSError:
        return True


def _path_has_forbidden_segment(rel_path: Path) -> bool:
    for part in rel_path.parts:
        if part in {".", ""}:
            continue
        if part == ".git" or _is_secret_like(part):
            return True
    return False


def _safe_relative_walk_path(entry: Path, scope_root: Path) -> Path | None:
    try:
        resolved = entry.resolve()
        if not resolved.is_relative_to(scope_root):
            return None
        rel = resolved.relative_to(scope_root)
    except (OSError, RuntimeError, ValueError):
        return None
    if _path_has_forbidden_segment(rel):
        return None
    return rel


def _is_local_route(
    route_class: str | None,
    grant: CapabilityGrantRef | None,
) -> bool:
    return is_local_route(route_class=route_class, grant=grant)


def _resolve_relative_path(
    raw_path: Any,
    scope_root: Path,
) -> tuple[Path | None, str]:
    if raw_path is None or raw_path == "" or raw_path == ".":
        return scope_root, ""
    if not isinstance(raw_path, str):
        return None, ""
    if "\x00" in raw_path or "\\" in raw_path:
        return None, ""
    p = Path(raw_path)
    if p.is_absolute():
        return None, ""
    for part in p.parts:
        if part in {"..", ".", ""}:
            if part == "..":
                return None, ""
            continue
        if part == ".git" or _is_secret_like(part):
            return None, ""
    try:
        resolved = (scope_root / p).resolve()
    except (OSError, RuntimeError):
        return None, ""
    if not resolved.is_relative_to(scope_root):
        return None, ""
    try:
        rel = resolved.relative_to(scope_root)
    except ValueError:
        return None, ""
    if _path_has_forbidden_segment(rel):
        return None, ""
    rel_posix = rel.as_posix()
    if rel_posix == ".":
        rel_posix = ""
    return resolved, rel_posix


def _kept_result(call: StructuredToolCall, args: dict[str, Any]) -> dict[str, Any] | None:
    """An earlier result of this conversation, asked by the file name Hermes gave when it shortened it."""
    from app.core.paths import build_paths
    from app.modules.agents.hermes.kept_results import is_shortened_file, read_shortened

    path, offset = args.get("path"), args.get("offset", 0)
    if args.get("op") != "read" or not isinstance(path, str) or "/cache/" not in path or call.session_ref is None \
            or not is_shortened_file(path.rsplit("/", 1)[-1]):
        return None
    for folder in ("hermes", "hermes-documents"):
        found = read_shortened(build_paths().data_root / folder, call.session_ref.hermes_session_id, path,
                               offset if isinstance(offset, int) else 0)
        if found["status"] == "ok":
            return found
    return None


def _is_on_the_computer(path: Any) -> bool:
    """A path in one of the folders the chat may read, and not in this repository."""
    from app.modules.agents.hermes.document_chat import pc_document_roots, relative_document_path

    root = _repo_root()
    if not isinstance(path, str) or not path.strip():
        return False
    inside = _in_this_repository(path, root)
    if inside != path.strip() or (not inside.startswith("/") and (root / inside.partition("/")[0]).exists()):
        return False
    roots = pc_document_roots()
    return bool(roots) and relative_document_path(path.strip(), roots).partition("/")[0] in roots


def _in_this_repository(path: Any, scope_root: Path) -> Any:
    """The same file written from the home folder, from the root of the disk or with the name of the repository in front."""
    if not isinstance(path, str):
        return path
    text = path.strip().strip("`\"'").replace("~/", f"{Path.home()}/", 1) if path.strip().startswith("~/") else path.strip().strip("`\"'")
    for root in (str(scope_root), str(Path.home() / "src" / "JarvisOS")):
        if text == root or text.startswith(f"{root}/"):
            return text[len(root):].strip("/")
    first, _, rest = text.partition("/")
    if first == "JarvisOS" and not (scope_root / first).exists():
        return rest
    return text


def _all_files(scope_root: Path, start: Path) -> list[str]:
    found, _ = _handle_list(scope_root, start, "", 1_000_000, "public", None, "public")
    return list(found["files"]) if found else []


def _not_here(op: str, scope_root: Path, clean_rel: str, facts: dict[str, Any]) -> dict[str, Any]:
    """A name that is not there is an answer, with the names most like it: nothing to try again blindly."""
    import difflib

    files = _all_files(scope_root, scope_root)
    name = Path(clean_rel).name.casefold()
    close = [path for path in files if Path(path).name.casefold() == name]
    close += difflib.get_close_matches(clean_rel, files, n=6, cutoff=0.6)
    words = [word for word in re.split(r"[^a-z0-9]+", Path(name).stem) if len(word) > 2 or word.isdigit()]
    close += sorted((path for path in files if any(word in path.casefold() for word in words)),
                    key=lambda path: -sum(word in path.casefold() for word in words))[:6]
    return {**facts, "op": op, "path": clean_rel, "found": False, "nearest": list(dict.fromkeys(close))[:8]}


def _trace_calls(scope_root: Path, name: str) -> dict[str, Any]:
    """Who calls a function and what it calls, one step each way, from the graph of the installed code."""
    if not re.fullmatch(r"[A-Za-z_][\w.]{1,160}", name):
        raise ValueError("not a function name")
    project = str(scope_root).strip("/").replace("/", "-")  # the graph names a project after its folder
    try:
        out = subprocess.run(
            [str(Path.home() / ".local/bin/codebase-memory-mcp-sandbox"), "cli", "--quiet", "trace_path", "--project", project,
             "--function-name", name, "--depth", "1", "--include-tests", "true"],
            capture_output=True, text=True, timeout=20, check=False)
        text = (out.stdout if out.returncode == 0 else "").replace(f"{project}.", "").strip()
    except (OSError, subprocess.TimeoutExpired):
        text = ""
    return {"query": name, "calls": text[:12_000]} if text else {"query": name, "error": "Not in the graph: use op=search."}


def _handle_list(
    scope_root: Path,
    target_path: Path,
    clean_rel: str,
    limit: int,
    scope: str,
    pack_id: str | None,
    confidentiality: str,
) -> tuple[dict[str, Any] | None, str]:
    if not target_path.exists():
        return None, "invalid_arguments"

    all_files: list[str] = []
    if target_path.is_file():
        if _is_binary_file(target_path) or _safe_relative_walk_path(target_path, scope_root) is None:
            return None, "invalid_arguments"
        all_files.append(clean_rel)
    else:
        for root, dirs, files in os.walk(target_path, followlinks=False):
            dirs[:] = [
                d for d in dirs
                if d not in _SKIP_DIR_NAMES
                and not d.startswith(".")
                and not _is_secret_like(d)
                and (
                    not (Path(root) / d).is_symlink()
                    or _safe_relative_walk_path(Path(root) / d, scope_root) is not None
                )
            ]
            for file_name in files:
                if file_name == ".git" or _is_secret_like(file_name):
                    continue
                file_full = Path(root) / file_name
                rel = _safe_relative_walk_path(file_full, scope_root)
                if rel is None:
                    continue
                if _is_binary_file(file_full):
                    continue
                all_files.append(rel.as_posix())

    all_files.sort()
    sliced = all_files[:limit]
    return {
        "op": "list",
        "scope": scope,
        "pack_id": pack_id,
        "confidentiality": confidentiality,
        "path": clean_rel,
        "total": len(all_files),
        "count": len(sliced),
        "truncated": len(all_files) > len(sliced),
        "files": sliced,
    }, "ok"


def _handle_search(
    scope_root: Path,
    target_path: Path,
    clean_rel: str,
    query: str,
    limit: int,
    scope: str,
    pack_id: str | None,
    confidentiality: str,
) -> tuple[dict[str, Any] | None, str]:
    if not target_path.exists():
        return None, "invalid_arguments"

    candidate_files: list[tuple[Path, str]] = []
    if target_path.is_file():
        if not _is_binary_file(target_path) and _safe_relative_walk_path(target_path, scope_root) is not None:
            candidate_files.append((target_path, clean_rel))
    else:
        for root, dirs, files in os.walk(target_path, followlinks=False):
            dirs[:] = [
                d for d in dirs
                if d not in _SKIP_DIR_NAMES
                and not d.startswith(".")
                and not _is_secret_like(d)
                and (
                    not (Path(root) / d).is_symlink()
                    or _safe_relative_walk_path(Path(root) / d, scope_root) is not None
                )
            ]
            for file_name in files:
                if file_name == ".git" or _is_secret_like(file_name):
                    continue
                file_full = Path(root) / file_name
                rel = _safe_relative_walk_path(file_full, scope_root)
                if rel is None:
                    continue
                if _is_binary_file(file_full):
                    continue
                candidate_files.append((file_full, rel.as_posix()))

    candidate_files.sort(key=lambda item: item[1])
    query_lower = query.lower()
    words = query_lower.split()
    tests: list[tuple[str, Any]] = [("exact", lambda line: query_lower in line)]
    try:
        pattern = re.compile(query, re.I) if len(query) <= 200 else None
    except re.error:
        pattern = None
    if pattern is not None and re.escape(query) != query:
        tests.append(("pattern", lambda line: pattern.search(line[:2000]) is not None))
    if len(words) > 1:
        tests.append(("every word", lambda line: all(word in line for word in words)))
    kept: list[tuple[str, list[str]]] = []
    for file_path, rel_path in candidate_files:
        try:
            kept.append((rel_path, file_path.read_text(encoding="utf-8", errors="replace").splitlines()))
        except OSError:
            continue
    matches: list[dict[str, Any]] = []
    matched_by, more = "exact", False
    for way, fits in tests:
        matched_by = way
        for rel_path, lines in kept:
            for line_no, line in enumerate(lines, start=1):
                if fits(line.lower()):
                    if len(matches) >= limit:
                        more = True
                        break
                    matches.append({"path": rel_path, "line": line_no, "snippet": line.strip()[:240]})
            if more:
                break
        if matches:
            break

    return {
        "op": "search",
        "scope": scope,
        "pack_id": pack_id,
        "confidentiality": confidentiality,
        "query": query,
        "path": clean_rel,
        "count": len(matches),
        "matched_by": matched_by,
        "more": more,
        "matches": matches,
    }, "ok"


def _slice_text_content(
    raw_text: str,
    clean_rel: str,
    start_line: int,
    max_lines: int,
    scope: str,
    pack_id: str | None,
    confidentiality: str,
) -> tuple[dict[str, Any] | None, str]:
    lines = raw_text.splitlines()
    total_lines = len(lines)

    if total_lines == 0:
        content = ""
        end_line = 0
        truncated = False
    elif start_line > total_lines:
        content = ""
        end_line = total_lines
        truncated = False
    else:
        start_idx = start_line - 1
        end_idx = min(total_lines, start_idx + max_lines)
        selected_lines = lines[start_idx:end_idx]
        end_line = end_idx
        raw_slice = "\n".join(selected_lines)
        truncated = end_idx < total_lines
        content = raw_slice

    return {
        "op": "read",
        "scope": scope,
        "pack_id": pack_id,
        "confidentiality": confidentiality,
        "path": clean_rel,
        "start_line": start_line,
        "end_line": end_line,
        "total_lines": total_lines,
        "truncated": truncated,
        **({"next_start_line": end_line + 1} if truncated else {}),
        "content": content,
    }, "ok"


def _handle_read(
    scope_root: Path,
    target_path: Path,
    clean_rel: str,
    start_line: int,
    max_lines: int,
    scope: str,
    pack_id: str | None,
    confidentiality: str,
) -> tuple[dict[str, Any] | None, str]:
    if not clean_rel or not target_path.is_file():
        return None, "invalid_arguments"
    if _is_secret_like(target_path.name) or _is_binary_file(target_path):
        return None, "invalid_arguments"

    try:
        raw_text = target_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, "invalid_arguments"

    return _slice_text_content(raw_text, clean_rel, start_line, max_lines, scope, pack_id, confidentiality)


def dispatch_repo_read_tool(
    call: StructuredToolCall,
    workspace_id: str,
    default_error: str,
    *,
    grant: CapabilityGrantRef | None = None,
    document_counts: DocumentCounts | None = None,
    route_class: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """The read, and for a local model a few words on any field this operation does not take (it is left out, not refused)."""
    result, error = _dispatch_repo_read(call, workspace_id, default_error, grant=grant, document_counts=document_counts,
                                        route_class=route_class)
    op = call.arguments.get("op")
    if result is not None and _is_local_route(route_class, grant) and op in _OP_ALLOWED_KEYS:
        unused = sorted(str(name)[:40] for name in call.arguments
                        if name not in _OP_ALLOWED_KEYS[op] | {"tool_name", "grant_id", "limit"})
        if unused:
            result = {**result, "not_used": f"{op} does not take {', '.join(unused[:5])}: left out"}
    return result, error


def _dispatch_repo_read(
    call: StructuredToolCall,
    workspace_id: str,
    default_error: str,
    *,
    grant: CapabilityGrantRef | None = None,
    document_counts: DocumentCounts | None = None,
    route_class: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Execute a strictly read-only repository and private pack read operation for Hermes."""
    if call.capability_id != "jarvis.repo_read":
        return None, "capability_denied"

    raw_args = dict(call.arguments)
    raw_args.pop("tool_name", None)
    raw_args.pop("grant_id", None)

    kept = _kept_result(call, raw_args) if _is_local_route(route_class, grant) else None
    if kept is not None:
        return kept, default_error

    if grant is not None and (
        grant.constraints.get("local_documents") is True
        or (raw_args.get("scope") == "local" and grant.constraints.get("pc_access") is True)
        or (grant.constraints.get("pc_access") is True and "scope" not in raw_args and _is_on_the_computer(raw_args.get("path")))
    ):
        from app.modules.agents.hermes.document_chat import pc_document_roots, relative_document_path
        from app.modules.agents.hermes.local_documents import read_documents

        if (grant.issuer != "jarvis_policy" or not grant.scope.jarvis_thread_id
                or not _is_local_route(None, grant) or grant.constraints.get("route_class") == "fake"):
            return None, "capability_denied"
        roots = pc_document_roots()
        if not roots:
            return None, "capability_denied"
        if isinstance(document_path := raw_args.get("path"), str):
            raw_args["path"] = relative_document_path(document_path, roots)
        return read_documents(roots, raw_args, counts=document_counts)

    op = raw_args.get("op")
    if not isinstance(op, str) or op not in _ALLOWED_OPS:
        return None, "invalid_arguments"

    if op == "read" and "limit" in raw_args:
        raw_args.setdefault("max_lines", raw_args["limit"])
    is_local = _is_local_route(route_class, grant)
    unused = sorted(str(name)[:40] for name in raw_args if name not in _OP_ALLOWED_KEYS[op])
    if unused and not is_local:  # a cloud model does not get to try fields
        return None, "invalid_arguments"
    # A field this operation does not take changes nothing here: it is no reason to refuse the reading.
    raw_args = {name: value for name, value in raw_args.items() if name in _OP_ALLOWED_KEYS[op]}

    scope = raw_args.get("scope", "public")
    if not isinstance(scope, str) or scope not in {"public", "pack"}:
        return None, "invalid_arguments"

    pack_id = raw_args.get("pack_id")
    if pack_id is not None and (not isinstance(pack_id, str) or not pack_id.strip() or len(pack_id) > 64):
        return None, "invalid_arguments"

    egress_mode = resolve_cloud_ip_mode() if not is_local else None

    if scope == "pack":
        if not is_local:
            if egress_mode == CLOUD_IP_MODE_NO_CLOUD:
                log_cloud_boundary_event(
                    tool_name="jarvis_repo_read",
                    op=op,
                    egress_mode="no_cloud",
                    withheld_count=1,
                    reason_code="egress_pack_blocked",
                    workspace_id=workspace_id,
                )
                return None, "egress_pack_blocked"

        loaded_packs = packs.load_packs()
        if not loaded_packs:
            return {
                "op": op,
                "scope": "pack",
                "pack_id": None,
                "confidentiality": "private_pack",
                "error_code": "pack_not_configured",
                "error": "No pack configured",
            }, default_error

        if pack_id is not None:
            matching = [p for p in loaded_packs if p.id == pack_id]
            if not matching:
                return {
                    "op": op,
                    "scope": "pack",
                    "pack_id": pack_id,
                    "confidentiality": "private_pack",
                    "error_code": "pack_not_found",
                    "error": f"Pack {pack_id!r} not found",
                }, default_error
            selected_pack = matching[0]
        else:
            if len(loaded_packs) == 1:
                selected_pack = loaded_packs[0]
                pack_id = selected_pack.id
            else:
                return {
                    "op": op,
                    "scope": "pack",
                    "pack_id": None,
                    "confidentiality": "private_pack",
                    "error_code": "ambiguous_pack_id",
                    "error": "Multiple packs loaded; pack_id is required",
                }, default_error

        scope_root = selected_pack.root.resolve()
        confidentiality = "private_pack"
    else:
        pack_id = None
        scope_root = _repo_root()
        confidentiality = "public"

    raw_path = _in_this_repository(raw_args.get("path"), scope_root)
    target_path, clean_rel = _resolve_relative_path(raw_path, scope_root)
    if target_path is None:
        return None, "invalid_arguments"
    if is_local and op in {"list", "find", "search", "read"} and not (
            target_path.is_file() if op == "read" else target_path.exists()):
        facts = {"scope": scope, "pack_id": pack_id, "confidentiality": confidentiality}
        if op == "read" and target_path.is_dir():
            op = "list"  # asked to read a folder: what is in it
        else:
            return _not_here(op, scope_root, clean_rel, facts), default_error
    if op == "find" and target_path.is_file():
        op = "search"  # looked for inside a file: its lines, not its name
    if op == "find":
        query = raw_args.get("query")
        words = re.split(r"[\s*]+", query.casefold().strip()) if isinstance(query, str) else [""]
        base = f"{clean_rel}/" if clean_rel else ""
        names = [path for path in _all_files(scope_root, target_path) if all(word in path[len(base):].casefold() for word in words)]
        asked = raw_args.get("limit")
        most = max(1, min(asked, 1000)) if isinstance(asked, int) else 100
        found = {"op": "find", "scope": scope, "pack_id": pack_id, "confidentiality": confidentiality, "path": clean_rel,
                 "total": len(names), "count": min(len(names), most), "truncated": len(names) > most, "files": names[:most]}
        if is_local or scope == "public":
            return found, default_error
        return None, "egress_pack_blocked"

    if op == "list":
        limit = raw_args.get("limit", 100)
        if isinstance(limit, bool) or not isinstance(limit, int):
            return None, "invalid_arguments"
        limit = max(1, limit)
        res, err = _handle_list(scope_root, target_path, clean_rel, min(limit, 1000), scope, pack_id, confidentiality)
        if res is not None and not is_local and scope == "pack":
            files = res.get("files", [])
            kept_files = []
            withheld_count = 0
            if egress_mode == CLOUD_IP_MODE_SANITIZED:
                for f in files:
                    redacted = sanitize_text(f)
                    if check_sensitivity_floor(redacted) in {"S2", "S3", "S4"}:
                        withheld_count += 1
                    else:
                        kept_files.append(redacted)
                res["files"] = kept_files
                res["path"] = sanitize_text(clean_rel)
                res["pack_id"] = sanitize_text(pack_id or "")
                res["count"] = len(kept_files)
                res["withheld_count"] = withheld_count
                res["sanitized"] = True
                res["egress_mode"] = "sanitized"
                if withheld_count > 0:
                    log_cloud_boundary_event(
                        tool_name="jarvis_repo_read",
                        op="list",
                        egress_mode="sanitized",
                        withheld_count=withheld_count,
                        reason_code="egress_sanitization_required",
                        workspace_id=workspace_id,
                    )
        if res is not None and not is_local and scope == "pack" and egress_mode == CLOUD_IP_MODE_SANITIZED:
            allowed, safe_res, _ = sanitize_record(res, egress_mode)
            if not allowed:
                log_cloud_boundary_event(
                    tool_name="jarvis_repo_read", op=op, egress_mode=egress_mode,
                    withheld_count=1, reason_code="egress_sanitization_required",
                    workspace_id=workspace_id,
                )
                return None, "egress_sanitization_required"
            res = safe_res
        return (res, default_error) if res is not None else (None, err)

    if op == "search":
        query = raw_args.get("query")
        if not isinstance(query, str) or not (1 <= len(query) <= 200) or "\x00" in query:
            return None, "invalid_arguments"
        limit = raw_args.get("limit", 20)
        if isinstance(limit, bool) or not isinstance(limit, int):
            return None, "invalid_arguments"
        limit = max(1, limit)
        res, err = _handle_search(scope_root, target_path, clean_rel, query, min(limit, 1000), scope, pack_id, confidentiality)
        if res is not None and not is_local and scope == "pack":
            matches = res.get("matches", [])
            kept_matches = []
            withheld_count = 0
            if egress_mode == CLOUD_IP_MODE_SANITIZED:
                for match in matches:
                    snippet = match.get("snippet", "")
                    source_path, _ = _resolve_relative_path(match.get("path"), scope_root)
                    if source_path is None or not source_path.is_file():
                        withheld_count += 1
                        continue
                    try:
                        source_text = source_path.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        withheld_count += 1
                        continue
                    redacted = sanitize_text(snippet)
                    redacted_source = sanitize_text(source_text)
                    if (check_sensitivity_floor(source_text) != "S4"
                            and check_sensitivity_floor(redacted_source) in {"S0", "S1", None}
                            and check_sensitivity_floor(redacted) in {"S0", "S1", None}):
                        m = dict(match)
                        m["snippet"] = redacted
                        m["path"] = sanitize_text(str(m.get("path", "")))
                        m["sanitized"] = True
                        kept_matches.append(m)
                    else:
                        withheld_count += 1
                res["matches"] = kept_matches
                res["path"] = sanitize_text(clean_rel)
                res["pack_id"] = sanitize_text(pack_id or "")
                res["count"] = len(kept_matches)
                res["withheld_count"] = withheld_count
                res["sanitized"] = True
                res["egress_mode"] = "sanitized"
                if withheld_count > 0:
                    log_cloud_boundary_event(
                        tool_name="jarvis_repo_read",
                        op="search",
                        egress_mode="sanitized",
                        withheld_count=withheld_count,
                        reason_code="egress_sanitization_required",
                        workspace_id=workspace_id,
                    )
        if res is not None and not is_local and scope == "pack" and egress_mode == CLOUD_IP_MODE_SANITIZED:
            allowed, safe_res, _ = sanitize_record(res, egress_mode)
            if not allowed:
                log_cloud_boundary_event(
                    tool_name="jarvis_repo_read", op=op, egress_mode=egress_mode,
                    withheld_count=1, reason_code="egress_sanitization_required",
                    workspace_id=workspace_id,
                )
                return None, "egress_sanitization_required"
            res = safe_res
        return (res, default_error) if res is not None else (None, err)

    if op == "read":
        if raw_path is None or not isinstance(raw_path, str) or not raw_path.strip():
            return None, "invalid_arguments"
        start_line = raw_args.get("start_line", 1)
        if isinstance(start_line, bool) or not isinstance(start_line, int) or start_line < 1:
            return None, "invalid_arguments"
        max_lines = raw_args.get("max_lines", 1_000_000_000)  # the whole file unless the model asks for lines
        if isinstance(max_lines, bool) or not isinstance(max_lines, int):
            return None, "invalid_arguments"
        max_lines = max(1, max_lines)

        if not is_local and scope == "pack":
            if not clean_rel or not target_path.is_file():
                return None, "invalid_arguments"
            if _is_secret_like(target_path.name) or _is_binary_file(target_path):
                return None, "invalid_arguments"
            try:
                raw_text = target_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return None, "invalid_arguments"

            if egress_mode == CLOUD_IP_MODE_SANITIZED:
                if check_sensitivity_floor(raw_text) == "S4":
                    log_cloud_boundary_event(
                        tool_name="jarvis_repo_read",
                        op="read",
                        egress_mode="sanitized",
                        withheld_count=1,
                        reason_code="egress_sanitization_required",
                        workspace_id=workspace_id,
                    )
                    return None, "egress_sanitization_required"
                redacted_text = sanitize_text(raw_text)
                post_floor = check_sensitivity_floor(redacted_text)
                if post_floor in {"S2", "S3", "S4"}:
                    log_cloud_boundary_event(
                        tool_name="jarvis_repo_read",
                        op="read",
                        egress_mode="sanitized",
                        withheld_count=1,
                        reason_code="egress_sanitization_required",
                        workspace_id=workspace_id,
                    )
                    return None, "egress_sanitization_required"

                res, err = _slice_text_content(
                    redacted_text, clean_rel, start_line, max_lines, scope, pack_id, confidentiality
                )
                if res is not None:
                    res["sanitized"] = True
                    res["path"] = sanitize_text(clean_rel)
                    res["pack_id"] = sanitize_text(pack_id or "")
                    res["egress_mode"] = "sanitized"
                    res["withheld_count"] = 0
                if res is not None:
                    allowed, safe_res, _ = sanitize_record(res, egress_mode)
                    if not allowed:
                        log_cloud_boundary_event(
                            tool_name="jarvis_repo_read", op=op, egress_mode=egress_mode,
                            withheld_count=1, reason_code="egress_sanitization_required",
                            workspace_id=workspace_id,
                        )
                        return None, "egress_sanitization_required"
                    res = safe_res
                return (res, default_error) if res is not None else (None, err)

        res, err = _handle_read(scope_root, target_path, clean_rel, start_line, max_lines, scope, pack_id, confidentiality)
        return (res, default_error) if res is not None else (None, err)

    if op in {"provenance", "calls"}:
        raw_query = raw_args.get("query")
        if not isinstance(raw_query, str):
            return None, "invalid_arguments"
        limit = raw_args.get("limit", 10)
        if isinstance(limit, bool) or not isinstance(limit, int):
            return None, "invalid_arguments"
        limit = max(1, limit)
        try:
            if op == "calls":
                trace = _trace_calls(scope_root, raw_query.strip().removesuffix("()"))
            else:
                trace = trace_capability(scope_root, raw_query, limit=min(limit, 1000))
        except ValueError:
            return None, "invalid_arguments"
        res_prov: dict[str, Any] = {
            "op": op,
            "scope": "public",
            "confidentiality": confidentiality,
            **trace,
        }
        if not is_local and egress_mode is not None:
            allowed, safe_res, reason_code = sanitize_record(res_prov, egress_mode)
            if not allowed:
                log_cloud_boundary_event(
                    tool_name="jarvis_repo_read",
                    op=op,
                    egress_mode=egress_mode,
                    withheld_count=1,
                    reason_code=reason_code or "egress_sanitization_required",
                    workspace_id=workspace_id,
                )
                return None, reason_code or "egress_sanitization_required"
            res_prov = safe_res
            if egress_mode == CLOUD_IP_MODE_SANITIZED:
                res_prov["egress_mode"] = "sanitized"
                res_prov["sanitized"] = True
        return res_prov, default_error

    return None, "invalid_arguments"
