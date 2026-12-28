"""Fast incremental SQLite FTS5 index over allowed local PC roots.

Strictly enforces the local-documents deterministic denylist (no credentials,
browser stores, system folders, or symlinks) while indexing both text/code
documents and binary engineering/CAD files (STL, FCStd, STEP, PDF, etc.) by
filename and relative path so ``jarvis_repo_read(op="find")`` resolves cross-PC
queries in milliseconds.
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from app.core.database import open_sqlite_connection
from app.core.paths import build_paths
from app.modules.agents.hermes.local_documents import _allowed

_INDEX_LOCK = threading.Lock()
_REFRESH_TTL_SECONDS = 600.0
_MAX_SCAN_ENTRIES = 60_000
_MAX_SCAN_DEPTH = 10

_INDEXABLE_EXTENSIONS = frozenset({
    # Documents & notes
    ".md", ".markdown", ".txt", ".rst", ".tex", ".pdf", ".docx", ".xlsx", ".pptx", ".odt", ".ods",
    ".csv", ".tsv", ".json", ".jsonl", ".ndjson", ".yaml", ".yml", ".toml", ".xml", ".html", ".htm", ".ipynb",
    # Code & scripts
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".css", ".c", ".cpp", ".cc", ".h", ".hpp",
    ".rs", ".go", ".java", ".cs", ".m", ".r", ".sh", ".ps1", ".sql",
    # CAD, 3D printing, CFD, FEM & engineering files
    ".stl", ".fcstd", ".step", ".stp", ".iges", ".igs", ".obj", ".3mf", ".dxf", ".dwg", ".brep",
    ".dwxmz", ".dwxml", ".foam", ".msh", ".vtk", ".vtu", ".inp", ".frd", ".geo", ".mesh",
    # Images & diagrams
    ".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif",
})

_SKIP_DIRS = frozenset({
    "node_modules", "venv", ".venv", "__pycache__", "appdata", "windows", "programdata",
    "program files", "program files (x86)", "system volume information", "system32",
    "private", "cookies", "keychains", "site-packages", "dist", "build", "target",
    "cache", "caches", "tmp", "temp", "$recycle.bin", "onedrivetemp",
    "intel", "nvidia", "amd", "perflogs", "recovery", "msocache",
})


def _index_db_path() -> Path:
    override = os.getenv("JARVISOS_PC_INDEX_DB", "").strip()
    if override:
        return Path(override).expanduser()
    return build_paths().data_root / "pc_file_index.db"


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    with open_sqlite_connection(_index_db_path()) as conn:
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pc_index_meta (
                alias TEXT PRIMARY KEY,
                root_path TEXT NOT NULL,
                refreshed_at REAL NOT NULL,
                entry_count INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pc_files (
                alias_path TEXT PRIMARY KEY,
                alias TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                filename TEXT NOT NULL,
                ext TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                mtime REAL NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS pc_files_fts USING fts5(
                alias_path UNINDEXED,
                alias,
                rel_path,
                filename,
                ext,
                tokenize="unicode61 tokenchars '_-'"
            )
            """
        )
        yield conn


def _should_skip_dir(name: str) -> bool:
    if not _allowed(name):
        return True
    return name.casefold() in _SKIP_DIRS


_Row = tuple[str, str, str, str, str, int, float]
_FINISH_SECONDS = 240.0
_finishing: set[str] = set()


def _scan_root(alias: str, root: Path, *, deadline: float, max_entries: int) -> tuple[list[_Row], int, bool]:
    """The files under one folder, how many entries were seen, and whether the scan reached the end."""
    entries = 0
    batch: list[_Row] = []
    queue: deque[tuple[Path, str, int]] = deque([(root, "", 0)])
    while queue and time.monotonic() < deadline and entries < max_entries:
        current_dir, rel_dir, depth = queue.popleft()
        if depth > _MAX_SCAN_DEPTH:
            continue
        try:
            with os.scandir(current_dir) as it:
                for entry in it:
                    entries += 1
                    if entries >= max_entries or time.monotonic() >= deadline:
                        break
                    name = entry.name
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if not _should_skip_dir(name):
                            child_rel = f"{rel_dir}/{name}" if rel_dir else name
                            queue.append((Path(entry.path), child_rel, depth + 1))
                    elif entry.is_file(follow_symlinks=False):
                        if not _allowed(name):
                            continue
                        ext = Path(name).suffix.lower()
                        if ext not in _INDEXABLE_EXTENSIONS:
                            continue
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if st.st_nlink != 1:
                            continue
                        rel_path = f"{rel_dir}/{name}" if rel_dir else name
                        alias_path = f"{alias}/{rel_path}"
                        if len(alias_path) > 1024:
                            continue
                        batch.append((alias_path, alias, rel_path, name, ext, int(st.st_size), float(st.st_mtime)))
        except OSError:
            continue
    complete = not queue and entries < max_entries and time.monotonic() < deadline
    return batch, entries, complete


def _write_root(conn: sqlite3.Connection, alias: str, root: Path, batch: list[_Row], *, complete: bool, now: float) -> None:
    """Replace the folder's rows; a scan cut short only adds, so files already known stay findable."""
    if complete:
        conn.execute("DELETE FROM pc_files WHERE alias = ?", (alias,))
        conn.execute("DELETE FROM pc_files_fts WHERE alias = ?", (alias,))
    elif batch:
        conn.executemany("DELETE FROM pc_files_fts WHERE alias_path = ?", [(row[0],) for row in batch])
    if batch:
        conn.executemany(
            "INSERT OR REPLACE INTO pc_files (alias_path, alias, rel_path, filename, ext, size_bytes, mtime) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            batch,
        )
        conn.executemany(
            "INSERT INTO pc_files_fts (alias_path, alias, rel_path, filename, ext) VALUES (?, ?, ?, ?, ?)",
            [(row[0], row[1], row[2], row[3], row[4]) for row in batch],
        )
    conn.execute(
        "INSERT OR REPLACE INTO pc_index_meta (alias, root_path, refreshed_at, entry_count) "
        "VALUES (?, ?, ?, ?)",
        (alias, str(root), now, len(batch)),
    )


def _finish_in_background(alias: str, root: Path) -> None:
    """A folder too large for the few seconds of a question is read to the end aside, once at a time."""
    with _INDEX_LOCK:
        if alias in _finishing:
            return
        _finishing.add(alias)

    def finish() -> None:
        try:
            batch, _seen, complete = _scan_root(alias, root, deadline=time.monotonic() + _FINISH_SECONDS, max_entries=2_000_000)
            with _INDEX_LOCK, _connect() as conn:
                _write_root(conn, alias, root, batch, complete=complete, now=time.time())
                conn.commit()
        except (OSError, sqlite3.Error):
            pass
        finally:
            with _INDEX_LOCK:
                _finishing.discard(alias)

    threading.Thread(target=finish, name=f"pc-index-{alias}", daemon=True).start()


def refresh_index(
    roots: dict[str, Path],
    *,
    force: bool = False,
    max_seconds: float = 3.5,
    max_entries: int = _MAX_SCAN_ENTRIES,
) -> dict[str, Any]:
    """Incrementally refresh stale roots in the local SQLite FTS5 file index."""
    if not roots:
        return {"refreshed": 0, "total_indexed": 0}
    now = time.time()
    deadline = time.monotonic() + max(0.2, max_seconds)
    refreshed = 0
    unfinished: list[tuple[str, Path]] = []
    with _INDEX_LOCK, _connect() as conn:
        existing_meta = {
            str(row["alias"]): (str(row["root_path"]), float(row["refreshed_at"]))
            for row in conn.execute("SELECT alias, root_path, refreshed_at FROM pc_index_meta")
        }
        # Remove roots that are no longer configured.
        stale_aliases = [alias for alias in existing_meta if alias not in roots]
        for alias in stale_aliases:
            conn.execute("DELETE FROM pc_files WHERE alias = ?", (alias,))
            conn.execute("DELETE FROM pc_files_fts WHERE alias = ?", (alias,))
            conn.execute("DELETE FROM pc_index_meta WHERE alias = ?", (alias,))

        # Prefer explicit project roots before broad home roots so project files always index first.
        ordered_roots = sorted(
            roots.items(),
            key=lambda pair: (pair[0] in {"WinUser", "LinuxHome"}, pair[0].casefold()),
        )
        entries_seen = 0
        for alias, root in ordered_roots:
            if time.monotonic() >= deadline or entries_seen >= max_entries:
                break
            meta = existing_meta.get(alias)
            if not force and meta is not None and meta[0] == str(root) and (now - meta[1]) < _REFRESH_TTL_SECONDS:
                continue
            if not root.exists() or not root.is_dir() or root.is_symlink():
                continue
            batch, seen, complete = _scan_root(alias, root, deadline=deadline, max_entries=max_entries - entries_seen)
            entries_seen += seen
            _write_root(conn, alias, root, batch, complete=complete, now=now)
            if not complete:
                unfinished.append((alias, root))
            refreshed += 1
        conn.commit()
        total = int(conn.execute("SELECT COUNT(*) FROM pc_files").fetchone()[0])
    for alias, root in unfinished:
        _finish_in_background(alias, root)
    return {"refreshed": refreshed, "total_indexed": total, "unfinished": len(unfinished)}


def _fts_query(query: str) -> str:
    tokens = [tok for tok in query.replace("/", " ").replace("\\", " ").replace(".", " ").split() if tok]
    cleaned: list[str] = []
    for tok in tokens[:8]:
        safe = "".join(ch for ch in tok if ch.isalnum() or ch in {"_", "-"})
        if safe:
            cleaned.append(f'"{safe}"*')
    return " AND ".join(cleaned)


def find_files(
    roots: dict[str, Path],
    query: str,
    *,
    path_prefix: str = "",
    limit: int = 30,
    refresh_if_needed: bool = True,
) -> dict[str, Any]:
    """Find files across all allowed local roots using the SQLite FTS5 index."""
    cleaned_query = " ".join((query or "").split()).strip()
    if not roots or not cleaned_query:
        return {"files": [], "matches": [], "truncated": False, "indexed_total": 0}
    if refresh_if_needed:
        refresh_index(roots, force=False, max_seconds=3.0)
    capped = max(1, min(100, limit))
    prefix = path_prefix.strip().removesuffix("/")
    fts = _fts_query(cleaned_query)
    like_terms = [f"%{tok.casefold()}%" for tok in cleaned_query.split()[:6] if tok]
    with _INDEX_LOCK, _connect() as conn:
        total_indexed = int(conn.execute("SELECT COUNT(*) FROM pc_files").fetchone()[0])
        rows: list[sqlite3.Row] = []
        if fts:
            try:
                if prefix:
                    rows = conn.execute(
                        """
                        SELECT f.alias_path, f.alias, f.rel_path, f.filename, f.ext, f.size_bytes, f.mtime
                        FROM pc_files_fts m
                        JOIN pc_files f ON f.alias_path = m.alias_path
                        WHERE pc_files_fts MATCH ?
                          AND (f.alias_path = ? OR f.alias_path LIKE ?)
                        ORDER BY bm25(pc_files_fts), f.mtime DESC
                        LIMIT ?
                        """,
                        (fts, prefix, f"{prefix}/%", capped + 1),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT f.alias_path, f.alias, f.rel_path, f.filename, f.ext, f.size_bytes, f.mtime
                        FROM pc_files_fts m
                        JOIN pc_files f ON f.alias_path = m.alias_path
                        WHERE pc_files_fts MATCH ?
                        ORDER BY bm25(pc_files_fts), f.mtime DESC
                        LIMIT ?
                        """,
                        (fts, capped + 1),
                    ).fetchall()
            except sqlite3.OperationalError:
                rows = []
        if not rows and like_terms:
            where = " AND ".join(["LOWER(alias_path) LIKE ?"] * len(like_terms))
            params: list[Any] = list(like_terms)
            if prefix:
                where += " AND (alias_path = ? OR alias_path LIKE ?)"
                params.extend([prefix, f"{prefix}/%"])
            params.append(capped + 1)
            rows = conn.execute(
                f"SELECT alias_path, alias, rel_path, filename, ext, size_bytes, mtime "
                f"FROM pc_files WHERE {where} ORDER BY mtime DESC LIMIT ?",
                params,
            ).fetchall()

    verified: list[dict[str, Any]] = []
    truncated = len(rows) > capped
    for row in rows[:capped]:
        alias = str(row["alias"])
        rel_path = str(row["rel_path"])
        root = roots.get(alias)
        if root is None:
            continue
        candidate = root / rel_path
        if not candidate.exists() or candidate.is_symlink() or not candidate.is_file():
            continue
        verified.append({
            "path": str(row["alias_path"]),
            "ext": str(row["ext"]),
            "size_bytes": int(row["size_bytes"]),
        })
    return {
        "files": [item["path"] for item in verified],
        "matches": verified,
        "truncated": truncated,
        "indexed_total": total_indexed,
    }
