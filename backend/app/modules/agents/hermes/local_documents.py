"""Read-only local chat documents. Only operator-defined aliases cross the broker."""
from __future__ import annotations

import io
import json
import os
import re
import stat
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from app.modules.agents.hermes.document_counts import DocumentCounts
from app.modules.agents.hermes.ip_boundary import _KNOWN_SECRET_RE
from app.modules.ai.sensitivity import _SECRET_PATTERNS
from app.modules.ai.thread_attachments import MAX_FILE_BYTES, _plain_text, extract_file

_OFFICE = {".docx", ".xlsx", ".pdf"}
_SUFFIXES = _OFFICE | set("""
    .md .markdown .txt .rst .tex .csv .tsv .json .jsonl .ndjson .yaml .yml .toml .xml .html .htm .ipynb
    .py .pyi .js .jsx .ts .tsx .mjs .css .c .cpp .cc .h .hpp .rs .go .java .cs .m .r .sh .ps1 .sql
""".split())
_EXCLUDED = {
    "node_modules", "venv", "__pycache__", "appdata", "windows", "programdata", "program files",
    "program files (x86)", "system volume information", "system32", "private", "cookies", "keychains",
    "login data", "web data", "ntuser.dat", "usrclass.dat", "credentials", "secrets", "ssh", "gnupg",
    "aws", "kube", "browser_sandbox",
}
_SENSITIVE_NAME = re.compile(
    r"password|passwd|secret|credential|credenzial|token|api[-_ ]?key|private[-_ ]?key|id_rsa|id_ed25519|"
    r"keyring|keystore|keepass|ntuser\.dat|usrclass\.dat|login\s+data|cookies\.sqlite|(?:^|\.)env(?:\.|$)|~\d", re.I,
)
_LABEL = r"(?:password|passwd|secret|token|api[-_ ]?key|access[-_ ]?key|private[-_ ]?key|authorization|cookie)"
_STRUCTURED_LABEL = re.compile(
    rf"""(?:^|[|\t<]) *["']?[a-z0-9_.:-]{{0,40}}{_LABEL}[a-z0-9_.-]{{0,40}}["']? *(?:$|[|\t>])|"""
    rf"""{_LABEL}[a-z0-9_.-]{{0,64}}["']? *[:=] *(?:[|>{{\[]|#|["']{{3}}|$)""", re.I | re.M,
)
_SENSITIVE_TEXT = re.compile(
    rf"""{_LABEL}[a-z0-9_.-]{{0,64}}["']?\s*[:=]|"""
    r"://[^/\s:]+:[^/\s]+@|\bAKIA[A-Z0-9]{16}\b", re.I,
)


def _allowed(name: str) -> bool:
    return bool(name and name[0] not in ".$" and name[-1] not in ". " and name.isprintable()
                and not any(c in name for c in "/\\:") and name.casefold() not in _EXCLUDED
                and not _SENSITIVE_NAME.search(name) and not _KNOWN_SECRET_RE.search(name)
                and not _SENSITIVE_TEXT.search(name) and not any(p.search(name) for p in _SECRET_PATTERNS))


@contextmanager
def _directory(root: Path, parts: list[str]) -> Iterator[int]:
    """Anchor every lookup, including the configured root itself, without following a swapped symlink."""
    if (not root.is_absolute() or len(root.parts) < 3 or root.parts[1] in {"dev", "proc", "sys", "run", "etc", "boot"}
            or any(not _allowed(p) for p in (*root.parts[1:], *parts))):
        raise ValueError
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    fd = os.open("/", flags)
    try:
        for part in (*root.parts[1:], *parts):
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _text(directory: int, name: str, budget: int) -> tuple[str, bool, int, str]:
    suffix = Path(name).suffix.lower()
    if suffix not in _SUFFIXES or not _allowed(name):
        raise ValueError
    if not stat.S_ISREG(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode):
        raise ValueError
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > budget:
            raise ValueError
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(budget + 1)
    finally:
        os.close(fd)
    if len(raw) > budget:
        raise ValueError
    if suffix in _OFFICE:
        doc = extract_file("document" + suffix, raw)
        text, clipped = doc.text, doc.truncated
    else:
        text, clipped = _plain_text(raw), False
    if "\x00" in text or "PRIVATE KEY-----" in text.upper():
        raise ValueError
    # Screen complete records before slicing. A query, offset or long line must never expose a credential's tail.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # A header or block label can describe values on other lines. Do not return any part of that document.
    if suffix in {".csv", ".tsv", ".xlsx", ".yaml", ".yml", ".toml", ".xml", ".html", ".htm", ".docx", ".pdf"}:
        if re.search(_LABEL, text, re.I):
            raise ValueError
    if _STRUCTURED_LABEL.search(text):
        raise ValueError
    # Measure before redacting complete lines so a hidden description does not erase its row.
    # No field values leave the counter. Refused documents never enter comparison state.
    original = text
    for pattern in (_SENSITIVE_TEXT, _KNOWN_SECRET_RE, *_SECRET_PATTERNS):
        if pattern.search(text):
            if any("\n" in hit[0] for hit in pattern.finditer(text)):
                raise ValueError
            lines = text.split("\n")
            for i, line in enumerate(lines):
                if pattern.search(line):
                    if line.rstrip().endswith((":", "=")):
                        raise ValueError
                    lines[i] = "[redacted]"
            text = "\n".join(lines)
    return text, clipped, len(raw), original


def _number(args: dict[str, Any], key: str, default: int, high: int, low: int = 1) -> int:
    value = args.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise ValueError
    return value


def _read(root: Path, parts: list[str], args: dict[str, Any], path: str, counts: DocumentCounts | None) -> dict[str, Any]:
    if not parts:
        raise ValueError
    start = _number(args, "start_line", 1, MAX_FILE_BYTES)
    count = _number(args, "max_lines", 100, 300)
    offset = _number(args, "offset", 0, MAX_FILE_BYTES, 0)
    with _directory(root, parts[:-1]) as fd:
        text, clipped, _, original = _text(fd, parts[-1], MAX_FILE_BYTES)
    if offset > len(text):
        raise ValueError
    if offset:
        start = text.count("\n", 0, offset) + 1
    else:
        for _ in range(start - 1):
            offset = text.index("\n", offset) + 1
    content = "".join(text[offset:offset + 16_000].splitlines(keepends=True)[:count])
    while len(json.dumps(content)) > 48_000:
        content = content[:len(content) // 2]
    end = offset + len(content)
    evidence = counts.measure(path, original, _allowed) if counts and not clipped else {}
    return {**evidence, "start_line": start, "end_line": start + len(content.splitlines()) - 1,
            "content": content, "next_offset": end if end < len(text) else None,
            "truncated": end < len(text) or clipped, "extraction_truncated": clipped}


def _scan(roots: dict[str, Path], path: str, query: str, limit: int, search: bool,
          *, deadline: float | None = None) -> dict[str, Any]:
    pending = deque([path] if path else roots)
    result: dict[str, Any] = {"matches": []} if search else {"directories": [], "files": []}
    bytes_left, entries_left, output_left = MAX_FILE_BYTES, 5000, 48_000
    deadline = deadline or time.monotonic() + 5
    partial = False

    def add(group: str, item: str | dict[str, Any]) -> bool:
        nonlocal output_left, limit
        output_left -= len(json.dumps(item)) + 1
        if limit <= 0 or output_left < 0:
            return False
        result[group].append(item)
        limit -= 1
        return True

    def find(fd: int, name: str, ref: str) -> bool:
        nonlocal bytes_left, partial
        text, clipped, size, _ = _text(fd, name, bytes_left)
        partial |= clipped
        bytes_left -= size
        for number, line in enumerate(io.StringIO(text), 1):
            pos = line.casefold().find(query)
            if pos >= 0:
                hit = {"path": ref, "line": number, "snippet": line[max(0, pos - 80):pos + 240].rstrip()}
                if not add("matches", hit):
                    return False
        return True

    if search and "/" in path and Path(path).suffix.lower() in _SUFFIXES:
        alias, *parts = path.split("/")
        with _directory(roots[alias], parts[:-1]) as fd:
            complete = find(fd, parts[-1], path)
        return dict(result, truncated=partial or not complete)
    while pending:
        if time.monotonic() >= deadline:
            return dict(result, truncated=True)
        source = pending.popleft()
        alias, *parts = source.split("/")
        try:
            with _directory(roots[alias], parts) as fd, os.scandir(fd) as entries:
                for entry in entries:
                    if entries_left <= 0 or time.monotonic() >= deadline:
                        return dict(result, truncated=True)
                    entries_left -= 1
                    ref = f"{source}/{entry.name}"
                    if not _allowed(entry.name) or len(ref) > 1024:
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if query:
                            pending.append(ref)
                        elif not add("directories", ref):
                            return dict(result, truncated=True)
                    elif (entry.is_file(follow_symlinks=False) and Path(entry.name).suffix.lower() in _SUFFIXES
                          and entry.stat(follow_symlinks=False).st_nlink == 1):
                        if search:
                            try:
                                if not find(fd, entry.name, ref):
                                    return dict(result, truncated=True)
                            except (OSError, ValueError):
                                partial = True
                        elif query in entry.name.casefold() and not add("files", ref):
                            return dict(result, truncated=True)
        except (OSError, ValueError):
            if source == path:
                raise
            partial = True
    return dict(result, truncated=partial)


def read_documents(roots: dict[str, Path], args: dict[str, Any], *,
                   counts: DocumentCounts | None = None) -> tuple[dict[str, Any] | None, str]:
    """The broker checks the local-only grant. Never echo user input on failure."""
    try:
        op = args["op"]
        path = args.get("path", "")
        if not roots or not isinstance(path, str) or path.startswith("/") or len(path) > 1024 or args.get("scope", "local") != "local":
            raise ValueError
        path = path.removesuffix("/")
        alias, *parts = path.split("/")
        if path and (alias not in roots or any(not _allowed(p) for p in parts)):
            raise ValueError
        if op == "search" and "limit" not in args and "max_lines" in args:
            args = dict(args)
            args["limit"] = args.pop("max_lines")
        extra = set(args) - {"op", "scope", "path"}
        if op == "read" and extra <= {"start_line", "max_lines", "offset"}:
            result = _read(roots[alias], parts, args, path, counts)
        elif op == "find" and extra <= {"query", "limit"}:
            query = args.get("query", "")
            if not isinstance(query, str) or not query.strip() or len(query) > 200:
                raise ValueError
            limit = _number(args, "limit", 30, 100)
            from app.modules.agents.hermes.pc_index import find_files

            result = find_files(roots, query, path_prefix=path, limit=limit)
        elif op in ("list", "search") and extra <= {"query", "limit"}:
            query = args.get("query", "")
            if not isinstance(query, str) or len(query) > 200 or (op == "search" and not query.strip()):
                raise ValueError
            limit = _number(args, "limit", 30, 200)
            if not path and not query:
                result = {"directories": list(roots)[:limit], "files": [], "truncated": len(roots) > limit}
            else:
                result = _scan(roots, path, query.casefold(), limit, op == "search")
        else:
            raise ValueError
        return dict(result, path=path, op=op, scope="local", confidentiality="local_only"), "ok"
    except (OSError, KeyError, ValueError):
        return None, "invalid_arguments"


def resolve_safe_local_path(
    raw_path: str,
    roots: dict[str, Path],
    *,
    allow_missing_leaf: bool = False,
) -> tuple[str, Path] | None:
    """Resolve an alias or OS path strictly inside ``roots`` with denylist & symlink protection."""
    from app.modules.agents.hermes.document_chat import relative_document_path

    if not roots or not isinstance(raw_path, str):
        return None
    cleaned = raw_path.strip().strip("`\"'<>")
    if not cleaned or "\0" in cleaned or len(cleaned) > 1024:
        return None
    rel = relative_document_path(cleaned, roots).removesuffix("/")
    if not rel or rel.startswith("/") or "\\" in rel:
        return None
    alias, *parts = rel.split("/")
    root = roots.get(alias)
    if root is None or not root.is_absolute() or root.is_symlink():
        return None
    if len(root.parts) < 3 or root.parts[1] in {"dev", "proc", "sys", "run", "etc", "boot"}:
        return None
    if any(not _allowed(part) for part in (*root.parts[1:], *parts)):
        return None
    current = root
    for index, part in enumerate(parts):
        current = current / part
        is_leaf = index == len(parts) - 1
        if current.is_symlink():
            return None
        if not current.exists():
            if allow_missing_leaf and is_leaf:
                break
            return None
        if not is_leaf and not current.is_dir():
            return None
    try:
        resolved_root = root.resolve(strict=True)
        resolved_target = (current.parent.resolve(strict=True) / current.name) if allow_missing_leaf and not current.exists() else current.resolve(strict=True)
        resolved_target.relative_to(resolved_root)
    except (OSError, ValueError):
        return None
    return rel, resolved_target


def project_tree(roots: dict[str, Path], branches: list[str]) -> dict[str, Any]:
    """Small, live first level. Expand further only with the normal reader."""
    tree: dict[str, Any] = {}
    deadline = time.monotonic() + 2
    for alias in branches[:8]:
        if time.monotonic() >= deadline:
            break
        try:
            result = _scan(roots, alias, "", 16, False, deadline=deadline)
        except (OSError, ValueError):
            tree[alias] = {"unavailable": True}
            continue
        tree[alias] = {
            "directories": [item.split("/", 1)[1] for item in result["directories"] if len(item) <= 120],
            "files": [item.split("/", 1)[1] for item in result["files"] if len(item) <= 120],
            "partial": result["truncated"] or any(len(item) > 120 for item in result["directories"] + result["files"]),
        }
    return {"branches": tree, "partial": len(tree) != len(branches)}
