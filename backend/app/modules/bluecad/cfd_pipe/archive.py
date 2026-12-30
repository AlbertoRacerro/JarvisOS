"""Verified external archival for completed CFD runs (spec 521).

When ``JARVISOS_CFD_ARCHIVE_ROOT`` is configured, completed CFD runs are streamed directly
to an immutable, self-describing stdlib-compressed ``tarfile`` revision on a mounted external
volume distinct from both ``data_root`` and ``JARVISOS_HOST_DISK_PATH``. Local heavy payloads
(including ``processor[0-9]*`` and root-level ``field_g_w_m2.npy``) are isolated via a
durable quarantine mapping and unlinked only after:

1. full disk read-back SHA-256 verification (with best-effort ``POSIX_FADV_DONTNEED``),
2. immutable publish (``os.link`` or ``renameat2(RENAME_NOREPLACE)``) + parent ``fsync``,
3. durable commit of ``archive_status="cleaning"`` and the verified removal list in
   ``archive.json``.

``archive.json`` is the single durable commit point for archival state. No runtime or
environment flag bypasses mount, volume-identity, symlink, or integrity checks, and host
mount paths are redacted from manifests, API responses, logs, and errors.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import fcntl
import hashlib
import io
import json
import os
import re
import stat
import sys
import tarfile
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.core.paths import build_paths, cfd_archive_root

ARCHIVE_MOUNT_UNAVAILABLE = "archive_mount_unavailable"
ARCHIVE_SCHEMA_VERSION = 1
DEFAULT_ARCHIVE_CODEC = "gzip"
_CODEC_EXTENSIONS = {"gzip": ".tar.gz", "bz2": ".tar.bz2", "xz": ".tar.xz"}
_CODEC_WRITE_MODES = {"gzip": "w|gz", "bz2": "w|bz2", "xz": "w|xz"}
_CODEC_READ_MODES = {"gzip": "r|gz", "bz2": "r|bz2", "xz": "r|xz"}
MARKER_FILENAME = ".jarvisos_cfd_archive_marker.json"
ROOT_LOCK_FILENAME = ".archive_root.lock"
RUN_LOCK_FILENAME = ".archive.lock"
ARCHIVE_JSON_NAME = "archive.json"
RUN_JSON_NAME = "run.json"
FROZEN_RECORD_ARCNAME = "meta/frozen_solver_record.json"
MANIFEST_ARCNAME = "meta/manifest.json"
PAYLOAD_CASE_PREFIX = "payload/case/"
PAYLOAD_ROOT_PREFIX = "payload/root/"
STREAM_CHUNK_BYTES = 1024 * 1024
_REPO_ROOT = Path(__file__).resolve().parents[5]
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_MOUNTINFO_ESCAPE_RE = re.compile(r"\\([0-7]{3})")
_PATH_TEXT_RE = re.compile(
    r"(?:[A-Za-z]:[\\/][^\s'\"]+|\\\\[^\s'\"]+|"
    r"(?<![A-Za-z0-9._-])/(?:[^\s'\"/]+/)+[^\s'\"]*|"
    r"(?<![A-Za-z0-9._-])/[A-Za-z0-9._-]+(?![A-Za-z0-9._/-]))"
)
_PSEUDO_FS_TYPES = frozenset({
    "tmpfs",
    "ramfs",
    "devtmpfs",
    "shm",
    "rootfs",
    "proc",
    "sysfs",
    "cgroup",
    "cgroup2",
    "debugfs",
    "tracefs",
    "securityfs",
    "autofs",
    "devpts",
    "mqueue",
    "hugetlbfs",
    "pstore",
})
_VOLUME_IDENTITY_KEYS = (
    "marker_uuid",
    "f_fsid",
    "mountpoint_sha256",
    "mount_source_sha256",
    "fs_type",
)
_AT_SYMLINK_NOFOLLOW = 0x100
_RENAME_NOREPLACE = 1

ARCHIVE_STATUSES = frozenset({
    "disabled",
    "pending",
    "archiving",
    "verified",
    "cleaning",
    "failed",
    "interrupted",
    "restored",
})
TERMINAL_ARCHIVE_STATUSES = frozenset({"disabled", "verified", "failed", "interrupted", "restored"})

# Retained locally so listings, summaries, reports, results.json, shear summaries, and
# offline threshold reruns keep working when the external archive mount is absent.
RETAINED_LOCAL_ROOT_FILES = frozenset({
    "run.json",
    "archive.json",
    "setup.json",
    "contract.json",
    "geometry_spec.json",
    "events.jsonl",
    "results.json",
    "shear_summary.json",
    RUN_LOCK_FILENAME,
})
RETAINED_LOCAL_ROOT_DIRS = frozenset({"shear_summaries"})

# Mutable archive lifecycle keys stripped from archived frozen solver records and from
# derived child runs (e.g., rerun_light_history_threshold).
MUTABLE_ARCHIVE_FIELDS = frozenset({
    "archive_status",
    "archive_enabled",
    "archive_revision",
    "archive_revisions",
    "archive_error",
    "archive_error_code",
    "archive_updated_at",
    "archive_verified_at",
    "archive_volume_id",
    "archive_bytes",
    "archive_source_bytes",
    "archive_source_allocated_bytes",
    "archive_compression_ratio",
    "archive_freed_local_bytes",
    "archive_freed_local_allocated_bytes",
    "archive_local_apparent_bytes",
    "archive_local_allocated_bytes",
    "archive_omissions",
    "archive_orphan_warnings",
    "archive_last_valid_export_revision",
    "archive_restored_at",
    "archive_cleanup_status",
    "parent_field_archive_ref",
    "archive",
})


class ArchiveError(RuntimeError):
    """Fail-closed archival error carrying a stable code, HTTP status, and redacted message."""

    def __init__(self, code: str, message: str, status: int = 409) -> None:
        safe = redact_text(message)
        super().__init__(safe)
        self.code = code
        self.message = safe
        self.status = status


class ArchiveMountUnavailableError(ArchiveError):
    """Raised when the configured archive mount is absent, swapped, or fails identity checks."""

    def __init__(self, message: str = "Configured CFD archive mount is unavailable or failed volume identity checks.") -> None:
        super().__init__(ARCHIVE_MOUNT_UNAVAILABLE, message, status=503)


@dataclass(frozen=True)
class MountInfo:
    mount_id: int
    parent_id: int
    major_minor: str
    root: str
    mountpoint: str
    fs_type: str
    mount_source: str


@dataclass(frozen=True)
class OpenedArchiveRoot:
    root_path: Path
    root_fd: int
    st_dev: int
    mount_info: MountInfo
    volume_identity: dict[str, Any]

    def close(self) -> None:
        with contextlib.suppress(OSError):
            os.close(self.root_fd)

    def __enter__(self) -> OpenedArchiveRoot:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return _sha256_bytes(text.encode("utf-8"))


def redact_text(value: str, *, extra_paths: Sequence[Path | str] = ()) -> str:
    """Replace host filesystem paths (including configured roots) with redacted placeholders."""
    text = str(value)
    replacements: list[tuple[str, str]] = []
    for item in extra_paths:
        raw = str(item).strip()
        if raw:
            replacements.append((raw, "<path>"))
    for env_key, label in (
        ("JARVISOS_CFD_ARCHIVE_ROOT", "<archive_root>"),
        ("JARVISOS_DATA_ROOT", "<data_root>"),
        ("JARVISOS_HOST_DISK_PATH", "<host_disk>"),
    ):
        raw = os.environ.get(env_key, "").strip()
        if raw:
            replacements.append((raw, label))
    for needle, label in sorted(replacements, key=lambda pair: len(pair[0]), reverse=True):
        text = text.replace(needle, label)
    text = _PATH_TEXT_RE.sub("<path>", text)
    return text.replace("\r", " ").replace("\n", " ").strip()


def strip_mutable_archive_fields(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return a copy of ``record`` without any mutable archive transition keys."""
    return {k: v for k, v in record.items() if k not in MUTABLE_ARCHIVE_FIELDS}


def _unescape_mountinfo(raw: str) -> str:
    return _MOUNTINFO_ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 8)), raw)


def parse_mountinfo(text: str) -> list[MountInfo]:
    """Parse Linux ``/proc/self/mountinfo`` lines."""
    entries: list[MountInfo] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        left, sep, right = line.partition(" - ")
        if not sep:
            continue
        left_parts = left.split()
        right_parts = right.split()
        if len(left_parts) < 5 or len(right_parts) < 2:
            continue
        try:
            mount_id = int(left_parts[0])
            parent_id = int(left_parts[1])
        except ValueError:
            continue
        entries.append(
            MountInfo(
                mount_id=mount_id,
                parent_id=parent_id,
                major_minor=left_parts[2],
                root=_unescape_mountinfo(left_parts[3]),
                mountpoint=_unescape_mountinfo(left_parts[4]),
                fs_type=_unescape_mountinfo(right_parts[0]),
                mount_source=_unescape_mountinfo(right_parts[1]),
            )
        )
    return entries


def read_mountinfo(mountinfo_path: Path = Path("/proc/self/mountinfo")) -> list[MountInfo]:
    try:
        return parse_mountinfo(mountinfo_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ArchiveMountUnavailableError(f"Unable to read mount table: {exc}") from exc


def find_mount_for_path(path: Path, entries: Sequence[MountInfo]) -> MountInfo | None:
    """Return the deepest mountpoint containing ``path``."""
    target = os.path.normpath(str(path))
    best: MountInfo | None = None
    best_len = -1
    for entry in entries:
        mp = os.path.normpath(entry.mountpoint)
        if mp == "/" or target == mp or target.startswith(mp.rstrip("/") + "/"):
            if len(mp) > best_len:
                best = entry
                best_len = len(mp)
    return best


def _has_symlink_component(path: Path) -> bool:
    """Return True if ``path`` or any of its parent components is a symlink."""
    if not path.is_absolute():
        return True
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            return False
        except OSError:
            return True
        if stat.S_ISLNK(st.st_mode):
            return True
    return False


def is_inside_git_checkout(path: Path) -> bool:
    """Detect any git checkout ancestor via either ``.git`` directory or ``.git`` worktree file."""
    current = Path(os.path.normpath(str(path)))
    while True:
        git_marker = current / ".git"
        try:
            os.lstat(git_marker)
            return True
        except FileNotFoundError:
            pass
        except OSError:
            return True
        parent = current.parent
        if parent == current:
            return False
        current = parent


def _same_backing_fs(a: MountInfo, b: MountInfo, dev_a: int, dev_b: int) -> bool:
    if dev_a == dev_b:
        return True
    if a.major_minor == b.major_minor:
        return True
    if a.fs_type not in _PSEUDO_FS_TYPES and b.fs_type not in _PSEUDO_FS_TYPES:
        if a.fs_type == b.fs_type and a.mount_source == b.mount_source:
            return True
    return False


def _validate_relative_path(raw: str) -> str:
    """Validate a POSIX relative path inside an archive or run dir; reject traversal/abs/NUL."""
    if not isinstance(raw, str) or not raw or "\x00" in raw or "\\" in raw:
        raise ArchiveError("archive_unsafe_path", "Archive member path is invalid or contains unsafe characters.")
    if raw.startswith("/") or raw.endswith("/"):
        raise ArchiveError("archive_unsafe_path", "Archive member path must be a relative file path.")
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ArchiveError("archive_unsafe_path", "Archive member path contains invalid traversal segments.")
    return "/".join(parts)


def _validate_segment(segment: str, label: str = "segment") -> str:
    if not isinstance(segment, str) or not _SAFE_SEGMENT_RE.fullmatch(segment) or segment in {".", ".."}:
        raise ArchiveError("archive_unsafe_path", f"Archive {label} is invalid.")
    return segment


def _fsync_fd(fd: int) -> None:
    os.fsync(fd)


def _fadvise_dontneed(fd: int) -> None:
    if hasattr(os, "posix_fadvise") and hasattr(os, "POSIX_FADV_DONTNEED"):
        with contextlib.suppress(OSError):
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)


def _open_dir_nofollow(path: Path) -> int:
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


def _open_subdir_nofollow(parent_fd: int, rel_dir: str, *, create: bool = False) -> int:
    """Walk ``rel_dir`` step by step from ``parent_fd`` without following symlinks."""
    if not rel_dir or rel_dir == ".":
        return os.dup(parent_fd)
    if "\x00" in rel_dir or "\\" in rel_dir or rel_dir.startswith("/"):
        raise ArchiveError("archive_unsafe_path", "Archive directory path is unsafe.")
    parts = [p for p in rel_dir.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise ArchiveError("archive_unsafe_path", "Archive directory path contains traversal.")
    current_fd = os.dup(parent_fd)
    try:
        for part in parts:
            if create:
                try:
                    os.mkdir(part, mode=0o755, dir_fd=current_fd)
                    _fsync_fd(current_fd)
                except FileExistsError:
                    pass
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current_fd)
            os.close(current_fd)
            current_fd = next_fd
        return current_fd
    except Exception:
        with contextlib.suppress(OSError):
            os.close(current_fd)
        raise


def _remove_empty_dirs_nofollow(root_fd: int, rel_dirs: Iterable[str]) -> None:
    """Best-effort bottom-up removal of verified-empty directories anchored at ``root_fd``."""
    ordered = sorted(set(rel_dirs), key=lambda p: p.count("/"), reverse=True)
    for rel in ordered:
        if not rel or rel == ".":
            continue
        parent_rel, _, name = rel.rpartition("/")
        try:
            parent_fd = _open_subdir_nofollow(root_fd, parent_rel, create=False)
        except OSError:
            continue
        try:
            st = os.lstat(name, dir_fd=parent_fd)
            if stat.S_ISDIR(st.st_mode):
                os.rmdir(name, dir_fd=parent_fd)
                _fsync_fd(parent_fd)
        except OSError:
            pass
        finally:
            os.close(parent_fd)


def _mkdir_parents_nofollow_fsync(path: Path) -> int:
    """Safely create ``path`` (and missing ancestors) without symlinks, fsyncing new parents."""
    if not path.is_absolute() or ".." in path.parts or "\x00" in str(path):
        raise ArchiveError("archive_unsafe_path", "Staging directory path is unsafe.")
    if _has_symlink_component(path):
        raise ArchiveError("archive_unsafe_path", "Staging directory path must not traverse symlinks.")
    norm = Path(os.path.normpath(str(path)))
    missing: list[str] = []
    cur = norm
    while True:
        try:
            st = os.lstat(cur)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                raise ArchiveError("archive_unsafe_path", "Staging ancestor is not a regular directory.")
            break
        except FileNotFoundError as exc:
            if cur == cur.parent:
                raise ArchiveError("archive_unsafe_path", "Staging directory root does not exist.") from exc
            missing.append(cur.name)
            cur = cur.parent
    anc_fd = _open_dir_nofollow(cur)
    if not missing:
        return anc_fd
    try:
        return _open_subdir_nofollow(anc_fd, "/".join(reversed(missing)), create=True)
    finally:
        os.close(anc_fd)


def _rename_noreplace(
    src_dir_fd: int,
    src_name: str,
    dst_dir_fd: int,
    dst_name: str,
    *,
    expected_src_id: tuple[int, int] | None = None,
) -> None:
    """Publish or move without overwriting an existing destination.

    Tries ``os.link`` + ``fsync`` + ``unlink`` first (POSIX atomic no-overwrite), falling back
    to Linux ``renameat2(RENAME_NOREPLACE)`` if hardlinks are unsupported by the filesystem.
    When ``expected_src_id`` is provided, refuses to link or unlink a replaced source file.
    """
    if expected_src_id is not None:
        src_st = os.lstat(src_name, dir_fd=src_dir_fd)
        if (
            not stat.S_ISREG(src_st.st_mode)
            or src_st.st_nlink != 1
            or (int(src_st.st_dev), int(src_st.st_ino)) != expected_src_id
        ):
            raise ArchiveError("archive_source_replaced", "Source file was replaced before move/publish.")
    try:
        os.link(src_name, dst_name, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
    except OSError as exc:
        if exc.errno == errno.EEXIST:
            raise
        if exc.errno not in {errno.EOPNOTSUPP, errno.ENOSYS, errno.EPERM, errno.EINVAL}:
            raise
        if not sys.platform.startswith("linux"):
            raise
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        fn = getattr(libc, "renameat2", None)
        if fn is None:
            raise
        res = fn(
            ctypes.c_int(src_dir_fd),
            ctypes.c_char_p(os.fsencode(src_name)),
            ctypes.c_int(dst_dir_fd),
            ctypes.c_char_p(os.fsencode(dst_name)),
            ctypes.c_uint(_RENAME_NOREPLACE),
        )
        if res != 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err), dst_name) from exc
        _fsync_fd(dst_dir_fd)
        if dst_dir_fd != src_dir_fd:
            _fsync_fd(src_dir_fd)
        return
    _fsync_fd(dst_dir_fd)
    if expected_src_id is not None:
        after_st = os.lstat(src_name, dir_fd=src_dir_fd)
        if not stat.S_ISREG(after_st.st_mode) or (int(after_st.st_dev), int(after_st.st_ino)) != expected_src_id:
            raise ArchiveError("archive_source_replaced", "Source file was replaced during publish; refusing unlink.")
    os.unlink(src_name, dir_fd=src_dir_fd)
    _fsync_fd(src_dir_fd)
    if dst_dir_fd != src_dir_fd:
        _fsync_fd(dst_dir_fd)


def atomic_write_json(path: Path, value: Mapping[str, Any]) -> None:
    """Atomically write JSON with a unique temp name, temp file fsync, replace, and parent fsync."""
    payload = json.dumps(value, sort_keys=True, allow_nan=False).encode("utf-8")
    parent_fd = _open_dir_nofollow(path.parent)
    tmp_name = f".{path.name}.{os.getpid()}.{uuid4().hex}.tmp"
    tmp_fd = -1
    replaced = False
    try:
        tmp_fd = os.open(
            tmp_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o644,
            dir_fd=parent_fd,
        )
        view = memoryview(payload)
        written = 0
        while written < len(view):
            n = os.write(tmp_fd, view[written:])
            if n <= 0:
                raise OSError(errno.EIO, "Short write while persisting JSON file")
            written += n
        _fsync_fd(tmp_fd)
        os.close(tmp_fd)
        tmp_fd = -1
        os.replace(tmp_name, path.name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        replaced = True
        _fsync_fd(parent_fd)
    finally:
        if tmp_fd >= 0:
            with contextlib.suppress(OSError):
                os.close(tmp_fd)
        if not replaced:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name, dir_fd=parent_fd)
        os.close(parent_fd)


def _read_json_file(path: Path) -> dict[str, Any] | None:
    try:
        parent_fd = _open_dir_nofollow(path.parent)
    except OSError:
        return None
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent_fd)
    except FileNotFoundError:
        os.close(parent_fd)
        return None
    except OSError:
        os.close(parent_fd)
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            raw = json.loads(stream.read().decode("utf-8"))
        return raw if isinstance(raw, dict) else None
    except (OSError, ValueError):
        return None
    finally:
        if fd >= 0:
            with contextlib.suppress(OSError):
                os.close(fd)
        os.close(parent_fd)


def read_archive_record(run_dir: Path) -> dict[str, Any] | None:
    """Read durable ``archive.json`` for ``run_dir`` without following symlinks."""
    return _read_json_file(run_dir / ARCHIVE_JSON_NAME)


def write_archive_record(run_dir: Path, record: Mapping[str, Any]) -> dict[str, Any]:
    """Durably persist ``archive.json`` (the single commit point for archival state)."""
    data = {**record, "updated_at": _now()}
    atomic_write_json(run_dir / ARCHIVE_JSON_NAME, data)
    return data


def _configured_archive_root(archive_root: Path | None = None) -> Path | None:
    if archive_root is not None:
        return archive_root
    return cfd_archive_root()


def is_archive_configured(archive_root: Path | None = None) -> bool:
    return _configured_archive_root(archive_root) is not None


def _read_or_init_marker(root_fd: int, *, allow_init: bool) -> str:
    """Read pinned volume marker UUID via ``root_fd``; initialize only on a clean root when allowed."""
    try:
        fd = os.open(MARKER_FILENAME, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=root_fd)
    except FileNotFoundError as exc:
        if not allow_init:
            raise ArchiveMountUnavailableError("Archive volume marker file is missing.") from exc
        # Refuse auto-initializing a marker over an archive directory that already contains runs.
        with os.scandir(root_fd) as entries:
            for entry in entries:
                if entry.name == "runs":
                    raise ArchiveMountUnavailableError(
                        "Archive volume marker file is missing on a non-empty archive root."
                    ) from exc
        marker_uuid = str(uuid4())
        payload = json.dumps(
            {"schema": 1, "marker_uuid": marker_uuid, "created_at": _now()},
            sort_keys=True,
        ).encode("utf-8")
        try:
            wfd = os.open(
                MARKER_FILENAME,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o644,
                dir_fd=root_fd,
            )
        except OSError as create_exc:
            raise ArchiveMountUnavailableError("Unable to initialize archive volume marker.") from create_exc
        try:
            view = memoryview(payload)
            written = 0
            while written < len(view):
                n = os.write(wfd, view[written:])
                if n <= 0:
                    raise OSError(errno.EIO, "Short write initializing archive marker")
                written += n
            _fsync_fd(wfd)
        finally:
            os.close(wfd)
        _fsync_fd(root_fd)
        return marker_uuid
    except OSError as exc:
        raise ArchiveMountUnavailableError("Archive volume marker cannot be safely read.") from exc

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise ArchiveMountUnavailableError("Archive volume marker must be a regular unlinked file.")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            raw = json.loads(stream.read().decode("utf-8"))
    except (OSError, ValueError) as exc:
        if fd >= 0:
            with contextlib.suppress(OSError):
                os.close(fd)
        raise ArchiveMountUnavailableError("Archive volume marker is corrupted or unreadable.") from exc
    marker_uuid = raw.get("marker_uuid") if isinstance(raw, dict) else None
    if not isinstance(marker_uuid, str) or not marker_uuid:
        raise ArchiveMountUnavailableError("Archive volume marker is missing its UUID.")
    return marker_uuid


def _verify_volume_identity(actual: Mapping[str, Any], expected: Mapping[str, Any]) -> None:
    for key in _VOLUME_IDENTITY_KEYS:
        if key not in expected or expected.get(key) is None:
            raise ArchiveMountUnavailableError(
                f"Archive volume identity is missing required field '{key}'; refusing operation."
            )
        if actual.get(key) != expected.get(key):
            raise ArchiveMountUnavailableError(
                f"Archive volume identity mismatch on field '{key}'; refusing operation."
            )


def open_archive_root(
    archive_root: Path | None = None,
    *,
    data_root: Path | None = None,
    allow_init: bool = False,
    expected_volume_identity: Mapping[str, Any] | None = None,
) -> OpenedArchiveRoot:
    """Validate mount safety and volume identity, returning a ``dir_fd``-anchored handle."""
    configured = _configured_archive_root(archive_root)
    if configured is None:
        raise ArchiveMountUnavailableError("CFD archive root is not configured.")
    raw_str = str(configured)
    if "\x00" in raw_str:
        raise ArchiveMountUnavailableError("Archive root path contains a NUL byte.")
    root_path = Path(configured)
    if not root_path.is_absolute():
        raise ArchiveMountUnavailableError("Archive root path must be absolute.")
    if ".." in root_path.parts:
        raise ArchiveMountUnavailableError("Archive root path must not contain '..' segments.")
    if _has_symlink_component(root_path):
        raise ArchiveMountUnavailableError("Archive root path must not traverse symlinks.")

    norm_archive = Path(os.path.normpath(str(root_path)))
    norm_repo = Path(os.path.normpath(str(_REPO_ROOT)))
    if norm_archive == norm_repo or norm_archive.is_relative_to(norm_repo) or norm_repo.is_relative_to(norm_archive):
        raise ArchiveMountUnavailableError("Archive root must lie outside the repository.")
    if is_inside_git_checkout(norm_archive):
        raise ArchiveMountUnavailableError("Archive root must lie outside any git checkout or worktree.")

    resolved_data_root = data_root if data_root is not None else build_paths().data_root
    if not resolved_data_root.is_absolute():
        resolved_data_root = Path(os.path.abspath(str(resolved_data_root)))
    norm_data = Path(os.path.normpath(str(resolved_data_root)))
    if norm_archive == norm_data or norm_archive.is_relative_to(norm_data) or norm_data.is_relative_to(norm_archive):
        raise ArchiveMountUnavailableError("Archive root must lie outside data_root.")

    try:
        root_fd = _open_dir_nofollow(norm_archive)
    except OSError as exc:
        raise ArchiveMountUnavailableError(f"Archive mount directory is unavailable: {exc.strerror or type(exc).__name__}") from exc

    try:
        archive_stat = os.fstat(root_fd)
        if not stat.S_ISDIR(archive_stat.st_mode):
            raise ArchiveMountUnavailableError("Archive root is not a directory.")
        try:
            data_stat = os.stat(norm_data)
        except OSError as exc:
            raise ArchiveMountUnavailableError("Unable to inspect data_root filesystem.") from exc
        if archive_stat.st_dev == data_stat.st_dev:
            raise ArchiveMountUnavailableError("Archive root must reside on a distinct device from data_root.")

        entries = read_mountinfo()
        archive_mi = find_mount_for_path(norm_archive, entries)
        data_mi = find_mount_for_path(norm_data, entries)
        if archive_mi is None:
            raise ArchiveMountUnavailableError("Archive root has no matching mountinfo entry.")
        if archive_mi.fs_type.lower() in _PSEUDO_FS_TYPES:
            raise ArchiveMountUnavailableError(
                f"Archive root cannot reside on volatile or pseudo filesystem '{archive_mi.fs_type}'."
            )
        if os.path.normpath(archive_mi.mountpoint) == "/":
            raise ArchiveMountUnavailableError(
                "Archive root cannot fall back to the root filesystem mount."
            )
        if data_mi is None:
            raise ArchiveMountUnavailableError("data_root has no matching mountinfo entry.")
        if _same_backing_fs(archive_mi, data_mi, archive_stat.st_dev, data_stat.st_dev):
            raise ArchiveMountUnavailableError("Archive root shares a backing filesystem with data_root.")

        host_disk_raw = os.environ.get("JARVISOS_HOST_DISK_PATH", "").strip()
        if host_disk_raw:
            host_disk_path = Path(host_disk_raw)
            try:
                host_stat = os.stat(host_disk_path)
            except OSError as exc:
                raise ArchiveMountUnavailableError("JARVISOS_HOST_DISK_PATH cannot be inspected to verify distinct mount.") from exc
            host_mi = find_mount_for_path(host_disk_path, entries)
            if archive_stat.st_dev == host_stat.st_dev:
                raise ArchiveMountUnavailableError(
                    "Archive root must reside on a distinct device from JARVISOS_HOST_DISK_PATH."
                )
            if host_mi is None:
                raise ArchiveMountUnavailableError("JARVISOS_HOST_DISK_PATH has no matching mountinfo entry.")
            if _same_backing_fs(archive_mi, host_mi, archive_stat.st_dev, host_stat.st_dev):
                raise ArchiveMountUnavailableError(
                    "Archive root shares a backing filesystem with JARVISOS_HOST_DISK_PATH."
                )

        vfs = os.fstatvfs(root_fd)
        effective_allow_init = allow_init and expected_volume_identity is None
        marker_uuid = _read_or_init_marker(root_fd, allow_init=effective_allow_init)
        volume_identity = {
            "marker_uuid": marker_uuid,
            "f_fsid": int(getattr(vfs, "f_fsid", 0)),
            "mountpoint_sha256": _sha256_text(os.path.normpath(archive_mi.mountpoint)),
            "mount_source_sha256": _sha256_text(archive_mi.mount_source),
            "fs_type": archive_mi.fs_type,
        }
        if expected_volume_identity is not None:
            _verify_volume_identity(volume_identity, expected_volume_identity)
        return OpenedArchiveRoot(
            root_path=norm_archive,
            root_fd=root_fd,
            st_dev=archive_stat.st_dev,
            mount_info=archive_mi,
            volume_identity=volume_identity,
        )
    except Exception:
        with contextlib.suppress(OSError):
            os.close(root_fd)
        raise


@contextlib.contextmanager
def _run_flock(run_dir: Path) -> Iterator[None]:
    """Cross-process advisory exclusive lock on ``run_dir/.archive.lock``."""
    parent_fd = _open_dir_nofollow(run_dir)
    fd = -1
    try:
        fd = os.open(RUN_LOCK_FILENAME, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o644, dir_fd=parent_fd)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ArchiveError("archive_unsafe_lockfile", "Run archive lockfile is not a regular file.")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        if fd >= 0:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
            with contextlib.suppress(OSError):
                os.close(fd)
        os.close(parent_fd)


@contextlib.contextmanager
def _root_flock(opened: OpenedArchiveRoot) -> Iterator[None]:
    """Cross-process advisory exclusive lock on the archive root."""
    fd = -1
    try:
        fd = os.open(ROOT_LOCK_FILENAME, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o644, dir_fd=opened.root_fd)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ArchiveError("archive_unsafe_lockfile", "Archive root lockfile is not a regular file.")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        if fd >= 0:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
            with contextlib.suppress(OSError):
                os.close(fd)


def _archive_namespace_for_run(run_dir: Path, run_id: str, namespace: str | None = None) -> str:
    if namespace:
        parts = [_validate_segment(part, "namespace segment") for part in namespace.split("/") if part]
        if not parts:
            raise ArchiveError("archive_unsafe_path", "Archive namespace must not be empty.")
        return "/".join(parts)
    parts = run_dir.parts
    if "design_cfd_runs" in parts:
        idx = parts.index("design_cfd_runs")
        if idx >= 1 and idx + 2 < len(parts):
            ws_id = _validate_segment(parts[idx - 1], "workspace_id")
            comp_id = _validate_segment(parts[idx + 1], "component_id")
            rid = _validate_segment(run_id, "run_id")
            return f"runs/{ws_id}/{comp_id}/{rid}"
    return f"runs/direct/{_validate_segment(run_id, 'run_id')}"


def _sha256_fd(fd: int) -> tuple[str, int, int]:
    """Compute SHA-256, apparent size, and allocated bytes by reading from offset 0."""
    os.lseek(fd, 0, os.SEEK_SET)
    digest = hashlib.sha256()
    total = 0
    while chunk := os.read(fd, STREAM_CHUNK_BYTES):
        digest.update(chunk)
        total += len(chunk)
    st = os.fstat(fd)
    return digest.hexdigest(), total, int(getattr(st, "st_blocks", 0)) * 512


def _is_retained_root_file(rel_path: str) -> bool:
    if rel_path in RETAINED_LOCAL_ROOT_FILES:
        return True
    first = rel_path.split("/", 1)[0]
    if first in RETAINED_LOCAL_ROOT_DIRS:
        return True
    return False


def _is_internal_archive_scratch(name: str) -> bool:
    return (
        name.startswith(".quarantine.")
        or name.startswith(".restore_staging.")
        or name.startswith(".repost_work.")
        or (name.startswith(".") and name.endswith(".tmp"))
        or name == RUN_LOCK_FILENAME
    )


def _walk_dir_nofollow(
    base_fd: int,
    rel_prefix: str,
    *,
    category: str,
    skip_predicate: Callable[[str], bool] | None = None,
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    """Walk directory tree anchored at ``base_fd`` with ``O_NOFOLLOW``, rejecting unsafe files.

    Returns ``(file_entries, subdirs, omissions)``.
    """
    files: list[dict[str, Any]] = []
    subdirs: list[str] = []
    omissions: list[dict[str, Any]] = []

    def _visit(dir_fd: int, current_rel: str) -> None:
        with os.scandir(dir_fd) as it:
            names = sorted(entry.name for entry in it)
        for name in names:
            rel = f"{current_rel}/{name}" if current_rel else name
            if skip_predicate is not None and skip_predicate(rel):
                continue
            st = os.lstat(name, dir_fd=dir_fd)
            mode = st.st_mode
            if stat.S_ISLNK(mode):
                raise ArchiveError("archive_unsafe_member", f"Symlink refused in run payload: {redact_text(rel)}")
            if stat.S_ISDIR(mode):
                subdirs.append(rel)
                child_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
                try:
                    _visit(child_fd, rel)
                finally:
                    os.close(child_fd)
                continue
            if not stat.S_ISREG(mode):
                raise ArchiveError("archive_unsafe_member", f"Non-regular file refused in run payload: {redact_text(rel)}")
            if st.st_nlink != 1:
                raise ArchiveError("archive_unsafe_member", f"Hardlinked file refused in run payload: {redact_text(rel)}")
            file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
            try:
                fst = os.fstat(file_fd)
                if not stat.S_ISREG(fst.st_mode) or fst.st_nlink != 1:
                    raise ArchiveError("archive_unsafe_member", f"File changed type or link count during scan: {redact_text(rel)}")
                sha, size, alloc = _sha256_fd(file_fd)
                files.append({
                    "rel_path": rel,
                    "category": category,
                    "st_dev": int(fst.st_dev),
                    "st_ino": int(fst.st_ino),
                    "st_size": int(size),
                    "st_blocks": int(getattr(fst, "st_blocks", 0)),
                    "allocated_bytes": int(alloc),
                    "st_mtime_ns": int(fst.st_mtime_ns),
                    "st_ctime_ns": int(fst.st_ctime_ns),
                    "mode": stat.S_IMODE(fst.st_mode),
                    "sha256": sha,
                })
            finally:
                os.close(file_fd)

    _visit(base_fd, rel_prefix)
    return files, subdirs, omissions


def measure_tree_usage(root: Path) -> dict[str, int]:
    """Measure apparent bytes (``st_size``) and allocated blocks (``st_blocks * 512``) without following symlinks."""
    if not root.exists():
        return {"apparent_bytes": 0, "allocated_bytes": 0, "file_count": 0}
    apparent = 0
    allocated = 0
    count = 0
    seen_inodes: set[tuple[int, int]] = set()
    try:
        root_fd = _open_dir_nofollow(root)
    except OSError:
        return {"apparent_bytes": 0, "allocated_bytes": 0, "file_count": 0}

    def _visit(dir_fd: int) -> None:
        nonlocal apparent, allocated, count
        with os.scandir(dir_fd) as it:
            names = [entry.name for entry in it]
        for name in names:
            try:
                st = os.lstat(name, dir_fd=dir_fd)
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode):
                continue
            if stat.S_ISDIR(st.st_mode):
                try:
                    sub_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
                except OSError:
                    continue
                try:
                    _visit(sub_fd)
                finally:
                    os.close(sub_fd)
            elif stat.S_ISREG(st.st_mode):
                apparent += int(st.st_size)
                count += 1
                key = (int(st.st_dev), int(st.st_ino))
                if key not in seen_inodes:
                    seen_inodes.add(key)
                    allocated += int(getattr(st, "st_blocks", 0)) * 512

    try:
        _visit(root_fd)
    finally:
        os.close(root_fd)
    return {"apparent_bytes": apparent, "allocated_bytes": allocated, "file_count": count}


def snapshot_run_payloads(run_dir: Path, *, case_subdir: str = "case") -> dict[str, Any]:
    """Snapshot all run payloads (excluding live ``run.json``, ``archive.json``, and scratch files)."""
    case_subdir = _validate_segment(case_subdir, "case_subdir")
    if case_subdir in (RUN_JSON_NAME, ARCHIVE_JSON_NAME, RUN_LOCK_FILENAME):
        raise ArchiveError("archive_unsafe_path", "case_subdir must not reference reserved metadata files.")
    run_dir_fd = _open_dir_nofollow(run_dir)
    files: list[dict[str, Any]] = []
    case_dirs: list[str] = []
    omissions: list[dict[str, Any]] = []
    try:
        with os.scandir(run_dir_fd) as it:
            root_names = sorted(entry.name for entry in it)
        for name in root_names:
            if name in (RUN_JSON_NAME, ARCHIVE_JSON_NAME):
                try:
                    st = os.lstat(name, dir_fd=run_dir_fd)
                    sz = int(st.st_size) if stat.S_ISREG(st.st_mode) else 0
                except OSError:
                    sz = 0
                if name == RUN_JSON_NAME:
                    omissions.append({
                        "path": RUN_JSON_NAME,
                        "bytes": sz,
                        "reason": "mutable live lifecycle record excluded from snapshot change detection",
                        "recompute": (
                            f"Use {FROZEN_RECORD_ARCNAME} inside the archive for the frozen solver record; "
                            "live run.json stays local and is reconciled from archive.json."
                        ),
                    })
                else:
                    omissions.append({
                        "path": ARCHIVE_JSON_NAME,
                        "bytes": sz,
                        "reason": "mutable archival commit-point metadata excluded from self-archival",
                        "recompute": "Rebuild index from archive revisions and meta/manifest.json on the archive mount.",
                    })
                continue
            # Explicit case_subdir (e.g. repostprocess .repost_work.<hex>) MUST be included even
            # when its name matches an internal scratch prefix; all other scratch entries are excluded.
            if name != case_subdir and _is_internal_archive_scratch(name):
                try:
                    st = os.lstat(name, dir_fd=run_dir_fd)
                    sz = int(st.st_size) if stat.S_ISREG(st.st_mode) else 0
                except OSError:
                    sz = 0
                omissions.append({
                    "path": name,
                    "bytes": sz,
                    "reason": "internal archival lock or staging artifact",
                    "recompute": "Recreated automatically when acquiring archival locks or staging.",
                })
                continue

            st = os.lstat(name, dir_fd=run_dir_fd)
            if stat.S_ISLNK(st.st_mode):
                raise ArchiveError("archive_unsafe_member", f"Symlink refused in run directory: {redact_text(name)}")
            if name == case_subdir:
                if not stat.S_ISDIR(st.st_mode):
                    raise ArchiveError("archive_unsafe_member", "Run case path is not a regular directory.")
                case_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=run_dir_fd)
                try:
                    c_files, c_dirs, c_omits = _walk_dir_nofollow(case_fd, "", category="case")
                    files.extend(c_files)
                    case_dirs.extend(c_dirs)
                    omissions.extend(c_omits)
                finally:
                    os.close(case_fd)
            elif stat.S_ISDIR(st.st_mode):
                sub_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=run_dir_fd)
                try:
                    r_files, _r_dirs, r_omits = _walk_dir_nofollow(sub_fd, name, category="root")
                    files.extend(r_files)
                    omissions.extend(r_omits)
                finally:
                    os.close(sub_fd)
            elif stat.S_ISREG(st.st_mode):
                if st.st_nlink != 1:
                    raise ArchiveError("archive_unsafe_member", f"Hardlinked file refused in run directory: {redact_text(name)}")
                file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=run_dir_fd)
                try:
                    fst = os.fstat(file_fd)
                    if not stat.S_ISREG(fst.st_mode) or fst.st_nlink != 1:
                        raise ArchiveError("archive_unsafe_member", f"File changed type or link count: {redact_text(name)}")
                    sha, size, alloc = _sha256_fd(file_fd)
                    files.append({
                        "rel_path": name,
                        "category": "root",
                        "st_dev": int(fst.st_dev),
                        "st_ino": int(fst.st_ino),
                        "st_size": int(size),
                        "st_blocks": int(getattr(fst, "st_blocks", 0)),
                        "allocated_bytes": int(alloc),
                        "st_mtime_ns": int(fst.st_mtime_ns),
                        "st_ctime_ns": int(fst.st_ctime_ns),
                        "mode": stat.S_IMODE(fst.st_mode),
                        "sha256": sha,
                    })
                finally:
                    os.close(file_fd)
            else:
                raise ArchiveError("archive_unsafe_member", f"Non-regular entry refused in run directory: {redact_text(name)}")
    finally:
        os.close(run_dir_fd)

    files.sort(key=lambda item: (item["category"], item["rel_path"]))
    source_bytes = sum(int(item["st_size"]) for item in files)
    source_allocated = sum(int(item["allocated_bytes"]) for item in files)
    return {
        "files": files,
        "case_dirs": sorted(case_dirs),
        "omissions": omissions,
        "source_bytes": source_bytes,
        "source_allocated_bytes": source_allocated,
    }


def _snapshot_fingerprint(snapshot: Mapping[str, Any]) -> dict[str, tuple[Any, ...]]:
    return {
        f"{item['category']}:{item['rel_path']}": (
            item["st_dev"],
            item["st_ino"],
            item["st_size"],
            item["st_mtime_ns"],
            item["st_ctime_ns"],
            item["sha256"],
        )
        for item in snapshot["files"]
    }


class _HashingWriter(io.RawIOBase):
    """Streaming writer over a raw ``os`` file descriptor computing SHA-256 and byte count."""

    def __init__(self, fd: int) -> None:
        self.fd = fd
        self.digest = hashlib.sha256()
        self.bytes_written = 0

    def writable(self) -> bool:
        return True

    def write(self, b: bytes | bytearray | memoryview) -> int:
        data = memoryview(b).tobytes()
        if not data:
            return 0
        view = memoryview(data)
        total = 0
        while total < len(view):
            n = os.write(self.fd, view[total:])
            if n <= 0:
                raise OSError(errno.EIO, "Short write to archive destination")
            total += n
        self.digest.update(data)
        self.bytes_written += total
        return total


class _HashingReader(io.RawIOBase):
    """Streaming reader over a raw ``os`` file descriptor computing whole-archive SHA-256."""

    def __init__(self, fd: int) -> None:
        self.fd = fd
        self.digest = hashlib.sha256()
        self.bytes_read = 0

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        amount = STREAM_CHUNK_BYTES if size is None or size < 0 else size
        if amount == 0:
            return b""
        chunk = os.read(self.fd, amount)
        if chunk:
            self.digest.update(chunk)
            self.bytes_read += len(chunk)
        return chunk

    def readinto(self, b: bytearray | memoryview) -> int:
        view = memoryview(b)
        chunk = self.read(len(view))
        n = len(chunk)
        view[:n] = chunk
        return n

    def drain(self) -> None:
        while self.read(STREAM_CHUNK_BYTES):
            pass


def _arcname_for(item: Mapping[str, Any]) -> str:
    prefix = PAYLOAD_CASE_PREFIX if item["category"] == "case" else PAYLOAD_ROOT_PREFIX
    return prefix + _validate_relative_path(item["rel_path"])


def _add_bytes_to_tar(tar: tarfile.TarFile, arcname: str, data: bytes, mode: int = 0o644) -> None:
    info = tarfile.TarInfo(name=arcname)
    info.size = len(data)
    info.mode = mode
    tar.addfile(info, io.BytesIO(data))


def _stream_archive_to_fd(
    tmp_fd: int,
    run_dir: Path,
    snapshot: Mapping[str, Any],
    *,
    case_subdir: str,
    frozen_record_bytes: bytes,
    manifest_base: Mapping[str, Any],
    codec: str,
) -> tuple[str, int, dict[str, Any], str]:
    """Stream all snapshot files + frozen solver record + manifest into ``tmp_fd``."""
    case_subdir = _validate_segment(case_subdir, "case_subdir")
    writer = _HashingWriter(tmp_fd)
    members_meta: list[dict[str, Any]] = []
    run_dir_fd = _open_dir_nofollow(run_dir)
    try:
        with tarfile.open(fileobj=writer, mode=_CODEC_WRITE_MODES[codec]) as tar:
            for item in snapshot["files"]:
                rel = _validate_relative_path(item["rel_path"])
                arcname = _arcname_for(item)
                if item["category"] == "case":
                    base_fd = _open_subdir_nofollow(run_dir_fd, case_subdir, create=False)
                else:
                    base_fd = os.dup(run_dir_fd)
                try:
                    parent_rel, _, filename = rel.rpartition("/")
                    parent_fd = _open_subdir_nofollow(base_fd, parent_rel, create=False)
                    try:
                        ffd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent_fd)
                    finally:
                        os.close(parent_fd)
                finally:
                    os.close(base_fd)
                try:
                    fst = os.fstat(ffd)
                    if (
                        not stat.S_ISREG(fst.st_mode)
                        or fst.st_nlink != 1
                        or int(fst.st_dev) != item["st_dev"]
                        or int(fst.st_ino) != item["st_ino"]
                        or int(fst.st_size) != item["st_size"]
                    ):
                        raise ArchiveError(
                            "source_changed_during_archive",
                            f"Source file changed while streaming: {redact_text(rel)}",
                        )
                    info = tarfile.TarInfo(name=arcname)
                    info.size = int(fst.st_size)
                    info.mode = stat.S_IMODE(fst.st_mode)
                    info.mtime = int(fst.st_mtime)
                    digest = hashlib.sha256()
                    stream_bytes = 0

                    class _CheckedStream(io.RawIOBase):
                        def __init__(self, source_fd: int, hasher: Any) -> None:
                            self._source_fd = source_fd
                            self._hasher = hasher
                            self.stream_bytes = 0

                        def readable(self) -> bool:
                            return True

                        def read(self, size: int = -1) -> bytes:
                            amt = STREAM_CHUNK_BYTES if size is None or size < 0 else size
                            chunk = os.read(self._source_fd, amt)
                            if chunk:
                                self._hasher.update(chunk)
                                self.stream_bytes += len(chunk)
                            return chunk

                    checked = _CheckedStream(ffd, digest)
                    tar.addfile(info, checked)
                    stream_bytes = checked.stream_bytes
                    actual_sha = digest.hexdigest()
                    if stream_bytes != item["st_size"] or actual_sha != item["sha256"]:
                        raise ArchiveError(
                            "source_changed_during_archive",
                            f"Source file digest changed while streaming: {redact_text(rel)}",
                        )
                    members_meta.append({
                        "arcname": arcname,
                        "category": item["category"],
                        "rel_path": rel,
                        "size": int(stream_bytes),
                        "allocated_bytes": int(item["allocated_bytes"]),
                        "sha256": actual_sha,
                        "mode": int(info.mode),
                    })
                finally:
                    os.close(ffd)

            frozen_sha = _sha256_bytes(frozen_record_bytes)
            _add_bytes_to_tar(tar, FROZEN_RECORD_ARCNAME, frozen_record_bytes)
            members_meta.append({
                "arcname": FROZEN_RECORD_ARCNAME,
                "category": "meta",
                "rel_path": "frozen_solver_record.json",
                "size": len(frozen_record_bytes),
                "allocated_bytes": len(frozen_record_bytes),
                "sha256": frozen_sha,
                "mode": 0o644,
            })

            manifest = {
                **manifest_base,
                "frozen_solver_record_sha256": frozen_sha,
                "members": members_meta,
            }
            manifest_bytes = json.dumps(manifest, sort_keys=True, allow_nan=False).encode("utf-8")
            manifest_sha = _sha256_bytes(manifest_bytes)
            _add_bytes_to_tar(tar, MANIFEST_ARCNAME, manifest_bytes)
    finally:
        os.close(run_dir_fd)
    return writer.digest.hexdigest(), writer.bytes_written, manifest, manifest_sha


def _validate_tar_member(member: tarfile.TarInfo) -> str:
    """Refuse symlinks, hardlinks, FIFOs, devices, traversal, absolute paths, and NUL bytes."""
    if not member.isreg():
        raise ArchiveError("archive_unsafe_member", f"Archive contains disallowed non-regular member: {redact_text(member.name)}")
    if member.issym() or member.islnk() or member.isdev() or member.isfifo() or member.isdir():
        raise ArchiveError("archive_unsafe_member", f"Archive contains disallowed member type: {redact_text(member.name)}")
    if member.name.startswith(PAYLOAD_CASE_PREFIX):
        rel = _validate_relative_path(member.name[len(PAYLOAD_CASE_PREFIX):])
        return PAYLOAD_CASE_PREFIX + rel
    if member.name.startswith(PAYLOAD_ROOT_PREFIX):
        rel = _validate_relative_path(member.name[len(PAYLOAD_ROOT_PREFIX):])
        return PAYLOAD_ROOT_PREFIX + rel
    if member.name in (FROZEN_RECORD_ARCNAME, MANIFEST_ARCNAME):
        return member.name
    raise ArchiveError("archive_unsafe_member", f"Archive contains unexpected member path: {redact_text(member.name)}")


def _read_and_verify_archive_fd(
    fd: int,
    *,
    codec: str,
    expected_archive_sha256: str | None = None,
    expected_manifest: Mapping[str, Any] | None = None,
    expected_manifest_sha256: str | None = None,
    on_member: Callable[[str, bytes], None] | None = None,
    on_member_stream: Callable[[str, tarfile.TarInfo, io.BufferedReader | Any, str], None] | None = None,
    extract_filter: Callable[[str], bool] | None = None,
) -> tuple[str, int, dict[str, Any], str]:
    """Read back an entire archive stream from disk, verifying members, digests, and whole-archive SHA-256."""
    if codec not in _CODEC_READ_MODES:
        raise ArchiveError("archive_codec_unsupported", f"Unsupported archive codec: {codec}")
    _fadvise_dontneed(fd)
    os.lseek(fd, 0, os.SEEK_SET)
    st = os.fstat(fd)
    reader = _HashingReader(fd)
    seen: dict[str, tuple[int, str]] = {}
    manifest_bytes: bytes | None = None
    frozen_bytes: bytes | None = None
    try:
        with tarfile.open(fileobj=reader, mode=_CODEC_READ_MODES[codec]) as tar:
            for member in tar:
                arcname = _validate_tar_member(member)
                if arcname in seen:
                    raise ArchiveError("archive_corrupt", f"Duplicate archive member detected: {redact_text(arcname)}")
                extracted = tar.extractfile(member)
                if extracted is None:
                    raise ArchiveError("archive_corrupt", f"Unable to read archive member: {redact_text(arcname)}")
                want_bytes = (
                    arcname in (MANIFEST_ARCNAME, FROZEN_RECORD_ARCNAME)
                    or (on_member is not None and (extract_filter is None or extract_filter(arcname)))
                )
                digest = hashlib.sha256()
                size = 0
                buf = bytearray() if want_bytes else None
                if on_member_stream is not None and (extract_filter is None or extract_filter(arcname)):
                    # Caller handles streaming; still hash and count every byte.
                    chunks_sha = on_member_stream(arcname, member, extracted, "")
                    if isinstance(chunks_sha, tuple):
                        actual_sha, size = chunks_sha
                    else:
                        raise ArchiveError("archive_corrupt", "Internal streaming verification error.")
                else:
                    while chunk := extracted.read(STREAM_CHUNK_BYTES):
                        digest.update(chunk)
                        size += len(chunk)
                        if buf is not None:
                            buf.extend(chunk)
                    actual_sha = digest.hexdigest()
                if size != member.size:
                    raise ArchiveError("archive_corrupt", f"Archive member size mismatch: {redact_text(arcname)}")
                seen[arcname] = (size, actual_sha)
                if buf is not None:
                    raw = bytes(buf)
                    if arcname == MANIFEST_ARCNAME:
                        manifest_bytes = raw
                    elif arcname == FROZEN_RECORD_ARCNAME:
                        frozen_bytes = raw
                    if on_member is not None and (extract_filter is None or extract_filter(arcname)):
                        on_member(arcname, raw)
        reader.drain()
    except (tarfile.TarError, EOFError, OSError, ValueError) as exc:
        if isinstance(exc, ArchiveError):
            raise
        raise ArchiveError("archive_corrupt", f"Archive read-back verification failed: {exc}") from exc

    archive_sha = reader.digest.hexdigest()
    if reader.bytes_read != st.st_size:
        raise ArchiveError("archive_corrupt", "Archive byte count read from disk does not match file size.")
    if expected_archive_sha256 is not None and archive_sha != expected_archive_sha256:
        raise ArchiveError("archive_corrupt", "Whole-archive SHA-256 mismatch.")
    if manifest_bytes is None:
        raise ArchiveError("archive_corrupt", "Archive is missing meta/manifest.json.")
    manifest_sha = _sha256_bytes(manifest_bytes)
    if expected_manifest_sha256 is not None and manifest_sha != expected_manifest_sha256:
        raise ArchiveError("archive_corrupt", "Archive manifest SHA-256 mismatch.")
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except ValueError as exc:
        raise ArchiveError("archive_corrupt", "Archive manifest JSON is invalid.") from exc
    if not isinstance(manifest, dict) or not isinstance(manifest.get("members"), list):
        raise ArchiveError("archive_corrupt", "Archive manifest structure is invalid.")

    if frozen_bytes is not None:
        try:
            frozen = json.loads(frozen_bytes.decode("utf-8"))
        except ValueError as exc:
            raise ArchiveError("archive_corrupt", "Frozen solver record JSON is invalid.") from exc
        if isinstance(frozen, dict) and (set(frozen) & MUTABLE_ARCHIVE_FIELDS):
            raise ArchiveError("archive_corrupt", "Frozen solver record contains mutable archive transition fields.")

    expected_members: dict[str, tuple[int, str]] = {}
    for entry in manifest["members"]:
        arcname = entry.get("arcname")
        if not isinstance(arcname, str):
            raise ArchiveError("archive_corrupt", "Manifest member entry missing arcname.")
        expected_members[arcname] = (int(entry["size"]), str(entry["sha256"]))
    seen_without_manifest = {k: v for k, v in seen.items() if k != MANIFEST_ARCNAME}
    if seen_without_manifest != expected_members:
        raise ArchiveError("archive_corrupt", "Archive member list, sizes, or per-file SHA-256 digests do not match manifest.")

    if expected_manifest is not None:
        exp_map = {
            entry["arcname"]: (int(entry["size"]), str(entry["sha256"]))
            for entry in expected_manifest["members"]
        }
        if seen_without_manifest != exp_map:
            raise ArchiveError("archive_corrupt", "Archive read-back does not match written snapshot digests.")

    return archive_sha, reader.bytes_read, manifest, manifest_sha


def _is_valid_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _manifest_member_index(manifest: Mapping[str, Any]) -> dict[tuple[str, str], tuple[int, str]]:
    """Build ``{(category, rel_path): (size, sha256)}`` from a verified archive manifest."""
    index: dict[tuple[str, str], tuple[int, str]] = {}
    for entry in manifest.get("members") or []:
        if not isinstance(entry, Mapping):
            continue
        category = entry.get("category")
        if category not in ("case", "root"):
            continue
        raw_rel = entry.get("rel_path")
        raw_sha = entry.get("sha256")
        raw_size = entry.get("size")
        if not isinstance(raw_rel, str) or not isinstance(raw_sha, str) or not raw_sha or not _is_valid_int(raw_size):
            continue
        rel = _validate_relative_path(raw_rel)
        index[(str(category), rel)] = (int(raw_size), raw_sha)
    return index


def _verify_published_revision(
    opened: OpenedArchiveRoot,
    revision: Mapping[str, Any],
    *,
    expected_parent_id: tuple[int, int] | None = None,
    expected_st_dev: int | None = None,
    expected_st_ino: int | None = None,
    expected_manifest: Mapping[str, Any] | None = None,
) -> tuple[int, str, dict[str, Any]]:
    """Open via pinned root and verify a published revision archive exists, is unlinked/regular, and matches SHA-256."""
    rel_path = _validate_relative_path(str(revision["rel_path"]))
    parent_rel, _, filename = rel_path.rpartition("/")
    try:
        parent_fd = _open_subdir_nofollow(opened.root_fd, parent_rel, create=False)
    except OSError as exc:
        raise ArchiveMountUnavailableError("Published archive revision directory is missing on mount.") from exc
    if expected_parent_id is not None:
        pst = os.fstat(parent_fd)
        if (int(pst.st_dev), int(pst.st_ino)) != expected_parent_id:
            os.close(parent_fd)
            raise ArchiveError("archive_parent_moved", "Published archive revision parent directory changed identity.")
    try:
        fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent_fd)
    except OSError as exc:
        os.close(parent_fd)
        raise ArchiveMountUnavailableError("Published archive revision file is missing on mount.") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise ArchiveError("archive_corrupt", "Published archive revision is not a regular unlinked file.")
        if expected_st_dev is not None and int(st.st_dev) != int(expected_st_dev):
            raise ArchiveError("archive_corrupt", "Published archive revision device does not match written temp file.")
        if expected_st_ino is not None and int(st.st_ino) != int(expected_st_ino):
            raise ArchiveError("archive_corrupt", "Published archive revision inode does not match written temp file.")
        _vsha, vbytes, vmanifest, _vmsha = _read_and_verify_archive_fd(
            fd,
            codec=str(revision.get("codec") or DEFAULT_ARCHIVE_CODEC),
            expected_archive_sha256=str(revision["archive_sha256"]),
            expected_manifest=expected_manifest,
            expected_manifest_sha256=str(revision.get("manifest_sha256")) if revision.get("manifest_sha256") else None,
        )
        exp_bytes = revision.get("archive_bytes")
        if exp_bytes is not None and _is_valid_int(exp_bytes) and int(vbytes) != int(exp_bytes):
            raise ArchiveError("archive_corrupt", "Published archive revision byte size mismatch.")
        return fd, filename, vmanifest
    except Exception:
        with contextlib.suppress(OSError):
            os.close(fd)
        raise
    finally:
        os.close(parent_fd)


def _unlink_orphan_temp_if_proven(
    opened: OpenedArchiveRoot,
    pending_temp: Mapping[str, Any] | None,
) -> tuple[bool, str | None]:
    """Remove a recorded ``temp_relative_path`` orphan ONLY when ownership is strictly proven.

    Requires pinned volume identity, exact ``rev_<n>.<token>.tmp`` filename, and BOTH recorded
    ``temp_st_dev`` and ``temp_st_ino``. Returns ``(removed, warning_or_none)``.
    """
    if not isinstance(pending_temp, Mapping):
        return False, None
    raw_rel = pending_temp.get("temp_relative_path")
    raw_token = pending_temp.get("attempt_token")
    if not isinstance(raw_rel, str) or not raw_rel or not isinstance(raw_token, str) or not raw_token:
        return False, "orphan_temp_unproven: missing temp_relative_path or attempt_token"
    try:
        token = _validate_segment(raw_token, "attempt_token")
        rel_path = _validate_relative_path(raw_rel)
    except ArchiveError:
        return False, "orphan_temp_unproven: invalid temp_relative_path or attempt_token"
    expected_vol = pending_temp.get("volume_identity")
    if isinstance(expected_vol, Mapping):
        try:
            _verify_volume_identity(opened.volume_identity, expected_vol)
        except ArchiveMountUnavailableError:
            return False, "orphan_temp_unproven: volume identity mismatch"
    else:
        return False, "orphan_temp_unproven: missing pinned volume_identity"
    rec_dev = pending_temp.get("temp_st_dev")
    rec_ino = pending_temp.get("temp_st_ino")
    if not _is_valid_int(rec_dev) or not _is_valid_int(rec_ino):
        return False, "orphan_temp_unproven: missing recorded temp_st_dev or temp_st_ino"
    parent_rel, _, filename = rel_path.rpartition("/")
    if not re.fullmatch(rf"rev_\d+\.{re.escape(token)}\.tmp", filename):
        return False, "orphan_temp_unproven: filename does not carry recorded attempt token"
    try:
        parent_fd = _open_subdir_nofollow(opened.root_fd, parent_rel, create=False)
    except FileNotFoundError:
        return False, None
    except OSError:
        return False, "orphan_temp_unproven: unable to safely open temp parent directory"
    try:
        try:
            st = os.lstat(filename, dir_fd=parent_fd)
        except FileNotFoundError:
            return False, None
        if not stat.S_ISREG(st.st_mode):
            return False, f"orphan_temp_preserved: {redact_text(rel_path)} is not a regular file"
        if st.st_nlink != 1:
            return False, f"orphan_temp_preserved: {redact_text(rel_path)} has unexpected link count"
        if int(st.st_dev) != int(rec_dev):
            return False, f"orphan_temp_preserved: {redact_text(rel_path)} device does not match recorded ownership"
        if int(st.st_ino) != int(rec_ino):
            return False, f"orphan_temp_preserved: {redact_text(rel_path)} inode does not match recorded ownership"
        os.unlink(filename, dir_fd=parent_fd)
        _fsync_fd(parent_fd)
        return True, None
    except OSError as exc:
        return False, f"orphan_temp_preserved: failed to unlink proven orphan ({exc.strerror or type(exc).__name__})"
    finally:
        os.close(parent_fd)


def _quarantine_name_for(token: str, rel_path: str) -> str:
    path_sha = _sha256_text(rel_path)
    return f".quarantine.{token}.{path_sha[:16]}"


def _restore_quarantined_without_clobber(
    run_dir_fd: int,
    q_name: str,
    orig_parent_fd: int,
    orig_name: str,
) -> bool:
    """Restore ``q_name`` back to ``orig_name`` ONLY if ``orig_name`` does not exist."""
    try:
        _rename_noreplace(run_dir_fd, q_name, orig_parent_fd, orig_name)
        return True
    except OSError:
        return False


def _verify_quarantined_entry(run_dir_fd: int, q_name: str, entry: Mapping[str, Any]) -> tuple[bool, str]:
    try:
        st = os.lstat(q_name, dir_fd=run_dir_fd)
    except FileNotFoundError:
        return False, "missing"
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        return False, "type_or_link_changed"
    fd = -1
    try:
        fd = os.open(q_name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=run_dir_fd)
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or fst.st_nlink != 1:
            return False, "type_or_link_changed"
        if (
            int(fst.st_dev) != int(entry["st_dev"])
            or int(fst.st_ino) != int(entry["st_ino"])
            or int(fst.st_size) != int(entry["st_size"])
        ):
            return False, "identity_changed"
        sha, size, _alloc = _sha256_fd(fd)
        if size != int(entry["st_size"]) or sha != str(entry["sha256"]):
            return False, "sha256_changed"
        return True, "ok"
    except OSError:
        return False, "io_error"
    finally:
        if fd >= 0:
            with contextlib.suppress(OSError):
                os.close(fd)


def _target_rel_in_run_dir(entry: Mapping[str, Any], case_subdir: str = "case") -> str:
    case_subdir = _validate_segment(case_subdir, "case_subdir")
    rel = _validate_relative_path(str(entry["rel_path"]))
    if entry.get("category") == "case":
        return f"{case_subdir}/{rel}"
    return rel


def _validate_quarantine_mapping(
    entry: Mapping[str, Any],
    *,
    case_subdir: str,
    expected_token: str | None = None,
) -> tuple[str, str, str]:
    """Validate persisted quarantine name matches exact cleanup token and original path.

    Rejects traversal, absolute paths, retained metadata targets, and mismatched tokens or hashes.
    """
    case_subdir = _validate_segment(case_subdir, "case_subdir")
    raw_token = entry.get("cleanup_attempt_token")
    if not isinstance(raw_token, str) or not raw_token:
        raise ArchiveError("archive_unsafe_quarantine", "Quarantine entry is missing cleanup_attempt_token.")
    token = _validate_segment(raw_token, "cleanup_attempt_token")
    if expected_token is not None and token != expected_token:
        raise ArchiveError("archive_unsafe_quarantine", "Quarantine entry token does not match recorded cleanup attempt.")

    category = entry.get("category")
    if category not in ("case", "root"):
        raise ArchiveError("archive_unsafe_quarantine", "Quarantine entry has invalid payload category.")
    raw_rel = entry.get("rel_path")
    if not isinstance(raw_rel, str) or not raw_rel:
        raise ArchiveError("archive_unsafe_quarantine", "Quarantine entry is missing rel_path.")
    rel_path = _validate_relative_path(raw_rel)
    if category == "root" and _is_retained_root_file(rel_path):
        raise ArchiveError("archive_unsafe_quarantine", "Quarantine entry targets a retained local root file.")

    derived_orig = _target_rel_in_run_dir({"category": category, "rel_path": rel_path}, case_subdir)
    raw_orig = entry.get("original_rel_path")
    if raw_orig is None:
        orig_rel = derived_orig
    else:
        if not isinstance(raw_orig, str) or not raw_orig:
            raise ArchiveError("archive_unsafe_quarantine", "Quarantine entry has invalid original_rel_path.")
        orig_rel = _validate_relative_path(raw_orig)
        if orig_rel != derived_orig:
            raise ArchiveError("archive_unsafe_quarantine", "Quarantine original_rel_path does not match category/rel_path.")

    leaf_check = orig_rel.split("/", 1)[0]
    if leaf_check in (RUN_JSON_NAME, ARCHIVE_JSON_NAME, RUN_LOCK_FILENAME) or leaf_check.startswith(".quarantine.") or leaf_check.startswith(".restore_staging."):
        raise ArchiveError("archive_unsafe_quarantine", "Quarantine original_rel_path targets a reserved or internal path.")

    raw_q = entry.get("quarantine_rel_path")
    if not isinstance(raw_q, str) or not raw_q or "/" in raw_q or "\\" in raw_q or "\x00" in raw_q:
        raise ArchiveError("archive_unsafe_quarantine", "Quarantine path is invalid or contains traversal characters.")
    expected_q = _quarantine_name_for(token, orig_rel)
    if raw_q != expected_q:
        raise ArchiveError("archive_unsafe_quarantine", "Quarantine name does not match exact token and original path.")
    return token, orig_rel, raw_q


def _entry_matches_manifest(
    entry: Mapping[str, Any],
    verified_manifest_members: Mapping[tuple[str, str], tuple[int, str]] | None,
) -> tuple[bool, str]:
    """Fail-closed check that a cleanup entry matches a member of the verified archive manifest."""
    if verified_manifest_members is None:
        return False, "missing_verified_manifest"
    category = entry.get("category")
    if category not in ("case", "root"):
        return False, "invalid_category"
    raw_rel = entry.get("rel_path")
    if not isinstance(raw_rel, str) or not raw_rel:
        return False, "missing_rel_path"
    try:
        rel_path = _validate_relative_path(raw_rel)
    except ArchiveError:
        return False, "invalid_rel_path"
    if category == "root" and _is_retained_root_file(rel_path):
        return False, "retained_root_file"
    if not _is_valid_int(entry.get("st_dev")) or not _is_valid_int(entry.get("st_ino")):
        return False, "missing_device_or_inode"
    if not _is_valid_int(entry.get("st_size")) or not isinstance(entry.get("sha256"), str) or not entry.get("sha256"):
        return False, "missing_size_or_sha256"
    expected = verified_manifest_members.get((str(category), rel_path))
    if expected is None:
        return False, "not_in_verified_manifest"
    if (int(entry["st_size"]), str(entry["sha256"])) != expected:
        return False, "manifest_digest_or_size_mismatch"
    return True, "ok"


def _process_quarantine_entry(
    run_dir_fd: int,
    entry: Mapping[str, Any],
    *,
    case_subdir: str = "case",
    expected_token: str | None = None,
    verified_manifest_members: Mapping[tuple[str, str], tuple[int, str]] | None = None,
) -> tuple[str, int, int, str | None]:
    """Handle one already-recorded quarantine mapping.

    Returns ``(outcome, freed_apparent, freed_allocated, warning_or_none)`` where outcome is
    one of ``"deleted"``, ``"absent"``, ``"restored_changed"``, ``"retained_quarantine"``,
    or ``"invalid_quarantine"``.
    """
    try:
        _token, orig_rel, q_name = _validate_quarantine_mapping(
            entry, case_subdir=case_subdir, expected_token=expected_token
        )
    except ArchiveError as exc:
        return "invalid_quarantine", 0, 0, f"source_changed_during_cleanup: {exc.message}"
    try:
        st = os.lstat(q_name, dir_fd=run_dir_fd)
    except FileNotFoundError:
        return "absent", 0, 0, None

    manifest_ok, manifest_reason = _entry_matches_manifest(entry, verified_manifest_members)
    if manifest_ok:
        ok, reason = _verify_quarantined_entry(run_dir_fd, q_name, entry)
    else:
        ok, reason = False, manifest_reason
    if ok:
        os.unlink(q_name, dir_fd=run_dir_fd)
        _fsync_fd(run_dir_fd)
        freed_app = int(entry["st_size"])
        freed_alloc = int(st.st_blocks) * 512 if hasattr(st, "st_blocks") else int(entry.get("allocated_bytes", 0))
        return "deleted", freed_app, freed_alloc, None
    # Changed, unverified against manifest, or non-regular: restore only if original name is absent (never clobber).
    parent_rel, _, orig_name = orig_rel.rpartition("/")
    restored = False
    try:
        orig_parent_fd = _open_subdir_nofollow(run_dir_fd, parent_rel, create=False)
    except OSError:
        orig_parent_fd = -1
    if orig_parent_fd >= 0:
        try:
            restored = _restore_quarantined_without_clobber(run_dir_fd, q_name, orig_parent_fd, orig_name)
        finally:
            os.close(orig_parent_fd)
    if restored:
        return "restored_changed", 0, 0, f"source_changed_during_cleanup: restored modified {redact_text(orig_rel)} ({reason})"
    return (
        "retained_quarantine",
        0,
        0,
        f"source_changed_during_cleanup: preserved modified {redact_text(orig_rel)} in quarantine ({reason})",
    )


def _execute_cleanup_unlocked(
    run_dir: Path,
    archive_doc: dict[str, Any],
    *,
    case_subdir: str = "case",
    verified_manifest_members: Mapping[tuple[str, str], tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """Run durable quarantine-based cleanup after ``archive_status='cleaning'`` is committed."""
    case_subdir = _validate_segment(case_subdir, "case_subdir")
    if verified_manifest_members is None:
        raise ArchiveError("archive_corrupt", "Cleanup requires a verified archive manifest.")
    cleanup_plan: list[dict[str, Any]] = [dict(item) for item in (archive_doc.get("cleanup_plan") or []) if isinstance(item, Mapping)]
    cleanup_dirs: list[str] = list(archive_doc.get("cleanup_dirs") or [])
    token = str(archive_doc.get("cleanup_attempt_token") or uuid4().hex)
    token = _validate_segment(token, "cleanup_attempt_token")
    archive_doc["cleanup_attempt_token"] = token
    archive_doc["cleanup_case_subdir"] = case_subdir
    pending_q: list[dict[str, Any]] = [dict(item) for item in (archive_doc.get("pending_quarantine") or []) if isinstance(item, Mapping)]
    freed_apparent = int(archive_doc.get("freed_local_bytes") or 0)
    freed_allocated = int(archive_doc.get("freed_local_allocated_bytes") or 0)
    warnings: list[str] = list(archive_doc.get("cleanup_warnings") or [])
    changed = False

    existing_plan_originals: set[str] = set()
    for item in cleanup_plan:
        try:
            existing_plan_originals.add(_target_rel_in_run_dir(item, case_subdir))
        except ArchiveError:
            pass

    run_dir_fd = _open_dir_nofollow(run_dir)
    try:
        # 1. Recover any pending quarantine entries recorded before a prior crash.
        still_quarantined: list[dict[str, Any]] = []
        handled_originals: set[str] = set()
        for q_entry in pending_q:
            outcome, f_app, f_alloc, warn = _process_quarantine_entry(
                run_dir_fd,
                q_entry,
                case_subdir=case_subdir,
                expected_token=token,
                verified_manifest_members=verified_manifest_members,
            )
            if outcome == "invalid_quarantine":
                changed = True
                if warn:
                    warnings.append(warn)
                still_quarantined.append(q_entry)
                continue
            orig_rel = _target_rel_in_run_dir(q_entry, case_subdir)
            if outcome == "absent":
                # Crash may have happened BEFORE rename (leaving the original file in place).
                # Do NOT mark handled; ensure Step 2 checks the original against the manifest.
                if orig_rel not in existing_plan_originals:
                    cleanup_plan.append({
                        k: v for k, v in q_entry.items()
                        if k not in ("quarantine_rel_path", "cleanup_attempt_token")
                    })
                    existing_plan_originals.add(orig_rel)
                continue
            handled_originals.add(orig_rel)
            if outcome == "deleted":
                freed_apparent += f_app
                freed_allocated += f_alloc
            elif outcome in ("restored_changed", "retained_quarantine"):
                changed = True
                if warn:
                    warnings.append(warn)
                if outcome == "retained_quarantine":
                    still_quarantined.append(q_entry)
        pending_q = still_quarantined
        archive_doc["pending_quarantine"] = pending_q
        archive_doc["cleanup_plan"] = cleanup_plan
        archive_doc["freed_local_bytes"] = freed_apparent
        archive_doc["freed_local_allocated_bytes"] = freed_allocated
        archive_doc["cleanup_warnings"] = warnings
        archive_doc = write_archive_record(run_dir, archive_doc)

        # 2. Quarantine, verify, and unlink remaining entries in cleanup_plan.
        remaining_plan: list[dict[str, Any]] = []
        seen_plan_originals: set[str] = set()
        for entry in cleanup_plan:
            try:
                orig_rel = _target_rel_in_run_dir(entry, case_subdir)
            except ArchiveError:
                changed = True
                warnings.append("source_changed_during_cleanup: invalid cleanup_plan path skipped")
                remaining_plan.append(entry)
                continue
            if orig_rel in handled_originals or orig_rel in seen_plan_originals:
                continue
            seen_plan_originals.add(orig_rel)

            manifest_ok, manifest_reason = _entry_matches_manifest(entry, verified_manifest_members)
            if not manifest_ok:
                changed = True
                warnings.append(
                    f"source_changed_during_cleanup: skipped {redact_text(orig_rel)} ({manifest_reason})"
                )
                remaining_plan.append(entry)
                continue

            parent_rel, _, orig_name = orig_rel.rpartition("/")
            try:
                orig_parent_fd = _open_subdir_nofollow(run_dir_fd, parent_rel, create=False)
            except FileNotFoundError:
                continue
            except OSError:
                changed = True
                warnings.append(f"source_changed_during_cleanup: unable to safely open parent of {redact_text(orig_rel)}")
                remaining_plan.append(entry)
                continue
            try:
                try:
                    pre_st = os.lstat(orig_name, dir_fd=orig_parent_fd)
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(pre_st.st_mode) or pre_st.st_nlink != 1:
                    changed = True
                    warnings.append(f"source_changed_during_cleanup: skipped non-regular or hardlinked {redact_text(orig_rel)}")
                    continue
                if (
                    int(pre_st.st_dev) != int(entry["st_dev"])
                    or int(pre_st.st_ino) != int(entry["st_ino"])
                    or int(pre_st.st_size) != int(entry["st_size"])
                ):
                    changed = True
                    warnings.append(f"source_changed_during_cleanup: preserved modified {redact_text(orig_rel)} (identity_changed)")
                    continue
                q_name = _quarantine_name_for(token, orig_rel)
                q_entry = {
                    **entry,
                    "original_rel_path": orig_rel,
                    "quarantine_rel_path": q_name,
                    "cleanup_attempt_token": token,
                }
                # Persist quarantine mapping + ownership proof BEFORE atomic no-clobber move!
                pending_q.append(q_entry)
                archive_doc["pending_quarantine"] = pending_q
                archive_doc = write_archive_record(run_dir, archive_doc)

                try:
                    _rename_noreplace(
                        orig_parent_fd,
                        orig_name,
                        run_dir_fd,
                        q_name,
                        expected_src_id=(int(entry["st_dev"]), int(entry["st_ino"])),
                    )
                except FileNotFoundError:
                    pending_q = [item for item in pending_q if item.get("quarantine_rel_path") != q_name]
                    archive_doc["pending_quarantine"] = pending_q
                    archive_doc = write_archive_record(run_dir, archive_doc)
                    continue
                except (OSError, ArchiveError) as move_exc:
                    pending_q = [item for item in pending_q if item.get("quarantine_rel_path") != q_name]
                    changed = True
                    reason = move_exc.code if isinstance(move_exc, ArchiveError) else (move_exc.strerror or type(move_exc).__name__)
                    warnings.append(
                        f"source_changed_during_cleanup: preserved {redact_text(orig_rel)} (quarantine_move_refused: {reason})"
                    )
                    remaining_plan.append(entry)
                    archive_doc["pending_quarantine"] = pending_q
                    archive_doc["cleanup_warnings"] = warnings
                    archive_doc = write_archive_record(run_dir, archive_doc)
                    continue

                outcome, f_app, f_alloc, warn = _process_quarantine_entry(
                    run_dir_fd,
                    q_entry,
                    case_subdir=case_subdir,
                    expected_token=token,
                    verified_manifest_members=verified_manifest_members,
                )
                if outcome == "deleted":
                    freed_apparent += f_app
                    freed_allocated += f_alloc
                    pending_q = [item for item in pending_q if item.get("quarantine_rel_path") != q_name]
                elif outcome == "absent":
                    pending_q = [item for item in pending_q if item.get("quarantine_rel_path") != q_name]
                elif outcome == "restored_changed":
                    changed = True
                    if warn:
                        warnings.append(warn)
                    pending_q = [item for item in pending_q if item.get("quarantine_rel_path") != q_name]
                else:
                    changed = True
                    if warn:
                        warnings.append(warn)
                archive_doc["pending_quarantine"] = pending_q
                archive_doc["freed_local_bytes"] = freed_apparent
                archive_doc["freed_local_allocated_bytes"] = freed_allocated
                archive_doc["cleanup_warnings"] = warnings
                archive_doc = write_archive_record(run_dir, archive_doc)
            finally:
                os.close(orig_parent_fd)

        # 3. Remove empty subdirectories inside case/ bottom-up.
        prefixed_dirs = [f"{case_subdir}/{d}" for d in cleanup_dirs]
        _remove_empty_dirs_nofollow(run_dir_fd, prefixed_dirs)
        if not changed and not remaining_plan and not pending_q:
            # Remove case/ itself if completely empty; keep retained root files intact.
            _remove_empty_dirs_nofollow(run_dir_fd, [case_subdir])
    finally:
        os.close(run_dir_fd)

    local_usage = measure_tree_usage(run_dir)
    archive_doc["cleanup_plan"] = remaining_plan
    archive_doc["cleanup_dirs"] = [] if not changed else cleanup_dirs
    archive_doc["freed_local_bytes"] = freed_apparent
    archive_doc["freed_local_allocated_bytes"] = freed_allocated
    archive_doc["local_apparent_bytes"] = local_usage["apparent_bytes"]
    archive_doc["local_allocated_bytes"] = local_usage["allocated_bytes"]
    archive_doc["archive_status"] = "verified"
    if changed:
        archive_doc["cleanup_status"] = "source_changed_during_cleanup"
        archive_doc["archive_error_code"] = "source_changed_during_cleanup"
        archive_doc["archive_error"] = "; ".join(warnings) or "source_changed_during_cleanup"
    else:
        archive_doc["cleanup_status"] = "completed"
        archive_doc["cleaned_at"] = _now()
        archive_doc["archive_error_code"] = None
        archive_doc["archive_error"] = None
    return write_archive_record(run_dir, archive_doc)


def archive_summary_fields(archive_doc: Mapping[str, Any] | None) -> dict[str, Any]:
    """Extract redacted archival summary fields to mirror into ``run.json``."""
    if archive_doc is None:
        return {"archive_status": "disabled", "archive_enabled": False}
    revisions_out = [
        {
            "revision": rev["revision"],
            "format": rev.get("format", "tar"),
            "codec": rev.get("codec", DEFAULT_ARCHIVE_CODEC),
            "archive_bytes": rev.get("archive_bytes"),
            "source_bytes": rev.get("source_bytes"),
            "source_allocated_bytes": rev.get("source_allocated_bytes"),
            "compression_ratio": rev.get("compression_ratio"),
            "archive_sha256": rev.get("archive_sha256"),
            "manifest_sha256": rev.get("manifest_sha256"),
            "file_count": rev.get("file_count"),
            "verified_at": rev.get("verified_at"),
            "omissions": rev.get("omissions", []),
            "postprocess_export_valid": rev.get("postprocess_export_valid"),
            "postprocess_setup_digest": rev.get("postprocess_setup_digest"),
        }
        for rev in archive_doc.get("revisions") or []
        if isinstance(rev, Mapping)
    ]
    latest = revisions_out[-1] if revisions_out else None
    out: dict[str, Any] = {
        "archive_enabled": bool(archive_doc.get("archive_enabled", True)),
        "archive_status": str(archive_doc.get("archive_status") or "disabled"),
        "archive_revision": archive_doc.get("current_revision"),
        "archive_revisions": revisions_out,
        "archive_error_code": archive_doc.get("archive_error_code"),
        "archive_error": redact_text(archive_doc["archive_error"]) if archive_doc.get("archive_error") else None,
        "archive_updated_at": archive_doc.get("updated_at"),
        "archive_verified_at": latest.get("verified_at") if latest else None,
        "archive_bytes": latest.get("archive_bytes") if latest else None,
        "archive_source_bytes": latest.get("source_bytes") if latest else None,
        "archive_source_allocated_bytes": latest.get("source_allocated_bytes") if latest else None,
        "archive_compression_ratio": latest.get("compression_ratio") if latest else None,
        "archive_freed_local_bytes": int(archive_doc.get("freed_local_bytes") or 0),
        "archive_freed_local_allocated_bytes": int(archive_doc.get("freed_local_allocated_bytes") or 0),
        "archive_local_apparent_bytes": archive_doc.get("local_apparent_bytes"),
        "archive_local_allocated_bytes": archive_doc.get("local_allocated_bytes"),
        "archive_omissions": latest.get("omissions", []) if latest else [],
        "archive_orphan_warnings": [redact_text(w) for w in archive_doc.get("orphan_warnings") or []],
        "archive_cleanup_status": archive_doc.get("cleanup_status"),
        "archive_last_valid_export_revision": archive_doc.get("last_valid_export_revision"),
        "archive_restored_at": archive_doc.get("restored_at"),
    }
    if archive_doc.get("parent_field_archive_ref") is not None:
        out["parent_field_archive_ref"] = archive_doc["parent_field_archive_ref"]
    return out


def reconcile_run_json_from_archive(run_dir: Path, record: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Reconcile ``run.json`` from the single commit point ``archive.json`` without altering ``state``."""
    archive_doc = read_archive_record(run_dir)
    if archive_doc is None:
        return record
    current = record if record is not None else _read_json_file(run_dir / RUN_JSON_NAME)
    if current is None:
        return None
    mirrored = archive_summary_fields(archive_doc)
    updated = {**current, **mirrored}
    if updated != current:
        atomic_write_json(run_dir / RUN_JSON_NAME, updated)
    return updated


def _record_failed_attempt(
    run_dir: Path,
    archive_doc: dict[str, Any],
    code: str,
    message: str,
    *,
    preserve_last_valid_export: bool = False,
    clear_pending_temp: bool = True,
) -> dict[str, Any]:
    safe_msg = redact_text(message)
    archive_doc["archive_status"] = "failed"
    archive_doc["archive_error_code"] = code
    archive_doc["archive_error"] = safe_msg
    if clear_pending_temp:
        archive_doc["pending_temp"] = None
    if preserve_last_valid_export:
        archive_doc["last_valid_export_revision"] = archive_doc.get("last_valid_export_revision")
    archive_doc = write_archive_record(run_dir, archive_doc)
    reconcile_run_json_from_archive(run_dir)
    return archive_doc


def archive_run_dir(
    run_dir: Path,
    *,
    run_id: str | None = None,
    archive_root: Path | None = None,
    data_root: Path | None = None,
    namespace: str | None = None,
    codec: str = DEFAULT_ARCHIVE_CODEC,
    case_subdir: str = "case",
    solver_record: Mapping[str, Any] | None = None,
    extra_omissions: Sequence[Mapping[str, Any]] = (),
    postprocess_export_valid: bool | None = None,
    postprocess_setup_digest: str | None = None,
    cleanup_local: bool = True,
) -> dict[str, Any]:
    """Stream, verify, immutably publish, and optionally clean a completed CFD run directory.

    When ``JARVISOS_CFD_ARCHIVE_ROOT`` (and ``archive_root``) is unset, returns a disabled
    summary without touching or deleting any local files.
    """
    run_dir = Path(run_dir)
    configured = _configured_archive_root(archive_root)
    if configured is None:
        return {"archive_status": "disabled", "archive_enabled": False}
    if codec not in _CODEC_EXTENSIONS:
        raise ArchiveError("archive_codec_unsupported", f"Unsupported stdlib tarfile codec: {codec}")
    case_subdir = _validate_segment(case_subdir, "case_subdir")

    with _run_flock(run_dir):
        existing = read_archive_record(run_dir) or {
            "schema_version": ARCHIVE_SCHEMA_VERSION,
            "archive_enabled": True,
            "revisions": [],
            "current_revision": None,
            "freed_local_bytes": 0,
            "freed_local_allocated_bytes": 0,
            "orphan_warnings": [],
        }
        raw_run_record = dict(solver_record) if solver_record is not None else (_read_json_file(run_dir / RUN_JSON_NAME) or {})
        effective_run_id = run_id or str(raw_run_record.get("run_id") or run_dir.name)
        existing["run_id"] = effective_run_id
        existing["archive_enabled"] = True

        revisions: list[dict[str, Any]] = list(existing.get("revisions") or [])
        next_rev = (max((int(r["revision"]) for r in revisions), default=0) + 1)
        rev_name = f"rev_{next_rev:04d}{_CODEC_EXTENSIONS[codec]}"
        attempt_token = uuid4().hex
        ns = _archive_namespace_for_run(run_dir, effective_run_id, namespace=namespace)
        temp_rel_path = f"{ns}/rev_{next_rev:04d}.{attempt_token}.tmp"
        final_rel_path = f"{ns}/{rev_name}"
        pinned_vol = existing.get("volume_identity")

        # 1. Validate mount and volume identity (never mkdir under an unmounted mountpoint).
        try:
            opened = open_archive_root(
                configured,
                data_root=data_root,
                allow_init=pinned_vol is None,
                expected_volume_identity=pinned_vol,
            )
        except ArchiveMountUnavailableError as exc:
            return _record_failed_attempt(run_dir, existing, exc.code, exc.message, preserve_last_valid_export=bool(revisions))

        with opened, _root_flock(opened):
            existing["volume_identity"] = opened.volume_identity

            # 2. Snapshot all run payloads (excluding live run.json and archive.json).
            try:
                before_snapshot = snapshot_run_payloads(run_dir, case_subdir=case_subdir)
            except (ArchiveError, OSError) as exc:
                code = exc.code if isinstance(exc, ArchiveError) else "archive_source_error"
                return _record_failed_attempt(run_dir, existing, code, str(exc), preserve_last_valid_export=bool(revisions))

            if not before_snapshot["files"]:
                return _record_failed_attempt(
                    run_dir,
                    existing,
                    "archive_source_empty",
                    "Run directory contains no archivable payload files.",
                    preserve_last_valid_export=bool(revisions),
                )

            all_omissions = [*before_snapshot["omissions"], *[dict(o) for o in extra_omissions]]
            frozen_record = strip_mutable_archive_fields(raw_run_record)
            frozen_record_bytes = json.dumps(frozen_record, sort_keys=True, allow_nan=False).encode("utf-8")

            # 3. Persist pending temp_relative_path + ownership proof BEFORE creating temp file.
            pending_temp: dict[str, Any] = {
                "temp_relative_path": temp_rel_path,
                "final_relative_path": final_rel_path,
                "attempt_token": attempt_token,
                "run_id": effective_run_id,
                "revision": next_rev,
                "volume_identity": opened.volume_identity,
                "temp_st_dev": None,
                "temp_st_ino": None,
            }
            existing["archive_status"] = "archiving"
            existing["archive_error_code"] = None
            existing["archive_error"] = None
            existing["pending_temp"] = pending_temp
            existing["archive_namespace"] = ns
            existing = write_archive_record(run_dir, existing)
            reconcile_run_json_from_archive(run_dir)

            # 4. Create unique temp file anchored via dir_fd (O_CREAT | O_EXCL | O_NOFOLLOW).
            tmp_name = temp_rel_path.rpartition("/")[2]
            final_name = rev_name
            try:
                dest_dir_fd = _open_subdir_nofollow(opened.root_fd, ns, create=True)
            except OSError as exc:
                return _record_failed_attempt(
                    run_dir, existing, "archive_destination_error",
                    f"Unable to create revision directory on archive mount: {exc.strerror or type(exc).__name__}",
                    preserve_last_valid_export=bool(revisions),
                )

            tmp_fd = -1
            published = False
            clear_pending_on_fail = True
            verified_pub_manifest: dict[str, Any] | None = None
            rev_entry: dict[str, Any] | None = None
            try:
                dest_dir_stat = os.fstat(dest_dir_fd)
                expected_dest_dir_id = (int(dest_dir_stat.st_dev), int(dest_dir_stat.st_ino))
                tmp_fd = os.open(
                    tmp_name,
                    os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o644,
                    dir_fd=dest_dir_fd,
                )
                _fsync_fd(dest_dir_fd)
                tmp_stat = os.fstat(tmp_fd)
                expected_tmp_id = (int(tmp_stat.st_dev), int(tmp_stat.st_ino))
                pending_temp["temp_st_dev"] = expected_tmp_id[0]
                pending_temp["temp_st_ino"] = expected_tmp_id[1]
                existing["pending_temp"] = pending_temp
                existing = write_archive_record(run_dir, existing)

                manifest_base: dict[str, Any] = {
                    "schema_version": ARCHIVE_SCHEMA_VERSION,
                    "run_id": effective_run_id,
                    "kind": raw_run_record.get("kind", "pipe"),
                    "revision": next_rev,
                    "format": "tar",
                    "codec": codec,
                    "created_at": _now(),
                    "volume_identity": opened.volume_identity,
                    "source_bytes": before_snapshot["source_bytes"],
                    "source_allocated_bytes": before_snapshot["source_allocated_bytes"],
                    "omissions": all_omissions,
                    "postprocess_export_valid": postprocess_export_valid,
                    "postprocess_setup_digest": postprocess_setup_digest,
                }
                if existing.get("parent_field_archive_ref") is not None:
                    manifest_base["parent_field_archive_ref"] = existing["parent_field_archive_ref"]

                # 5. Stream directly to destination temp file.
                written_sha, written_bytes, manifest, manifest_sha = _stream_archive_to_fd(
                    tmp_fd,
                    run_dir,
                    before_snapshot,
                    case_subdir=case_subdir,
                    frozen_record_bytes=frozen_record_bytes,
                    manifest_base=manifest_base,
                    codec=codec,
                )
                _fsync_fd(tmp_fd)
                _fsync_fd(dest_dir_fd)
                _fadvise_dontneed(tmp_fd)
                os.close(tmp_fd)
                tmp_fd = -1

                # 6. Reopen through a freshly pinned archive root, confirm parent & temp identity,
                #    and perform full disk read-back verification.
                with open_archive_root(
                    configured,
                    data_root=data_root,
                    allow_init=False,
                    expected_volume_identity=opened.volume_identity,
                ) as verify_root:
                    try:
                        verify_dest_fd = _open_subdir_nofollow(verify_root.root_fd, ns, create=False)
                    except OSError as exc:
                        raise ArchiveError(
                            "archive_parent_moved",
                            "Archive destination directory moved or disappeared before verification.",
                        ) from exc
                    try:
                        vdest_st = os.fstat(verify_dest_fd)
                        if (int(vdest_st.st_dev), int(vdest_st.st_ino)) != expected_dest_dir_id:
                            raise ArchiveError(
                                "archive_parent_moved",
                                "Archive destination directory identity changed before verification.",
                            )
                        try:
                            verify_fd = os.open(tmp_name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=verify_dest_fd)
                        except OSError as exc:
                            raise ArchiveError(
                                "archive_temp_replaced",
                                "Temporary archive file disappeared or became unsafe before verification.",
                            ) from exc
                        try:
                            vst = os.fstat(verify_fd)
                            if (
                                not stat.S_ISREG(vst.st_mode)
                                or vst.st_nlink != 1
                                or (int(vst.st_dev), int(vst.st_ino)) != expected_tmp_id
                                or int(vst.st_size) != int(written_bytes)
                            ):
                                raise ArchiveError(
                                    "archive_temp_replaced",
                                    "Temporary archive file was replaced or altered before verification.",
                                )
                            verified_sha, verified_bytes, _verified_manifest, verified_manifest_sha = _read_and_verify_archive_fd(
                                verify_fd,
                                codec=codec,
                                expected_archive_sha256=written_sha,
                                expected_manifest=manifest,
                                expected_manifest_sha256=manifest_sha,
                            )
                        finally:
                            os.close(verify_fd)
                    finally:
                        os.close(verify_dest_fd)
                if verified_bytes != written_bytes:
                    raise ArchiveError("archive_corrupt", "Archive size changed between write and read-back verification.")

                # 7. Recheck source snapshot stability before immutable publish.
                after_snapshot = snapshot_run_payloads(run_dir, case_subdir=case_subdir)
                if _snapshot_fingerprint(after_snapshot) != _snapshot_fingerprint(before_snapshot):
                    raise ArchiveError(
                        "source_changed_during_archive",
                        "Run source payloads changed during archival; local source preserved.",
                    )

                # 8. Reopen pinned root and confirm parent & temp identity before publish.
                with open_archive_root(
                    configured,
                    data_root=data_root,
                    allow_init=False,
                    expected_volume_identity=opened.volume_identity,
                ) as pub_root:
                    try:
                        pub_dest_fd = _open_subdir_nofollow(pub_root.root_fd, ns, create=False)
                    except OSError as exc:
                        raise ArchiveError(
                            "archive_parent_moved",
                            "Archive destination directory moved or disappeared before publish.",
                        ) from exc
                    try:
                        pdest_st = os.fstat(pub_dest_fd)
                        if (int(pdest_st.st_dev), int(pdest_st.st_ino)) != expected_dest_dir_id:
                            raise ArchiveError(
                                "archive_parent_moved",
                                "Archive destination directory identity changed before publish.",
                            )
                        try:
                            pre_pub_st = os.lstat(tmp_name, dir_fd=pub_dest_fd)
                        except OSError as exc:
                            raise ArchiveError(
                                "archive_temp_replaced",
                                "Temporary archive file disappeared before publish.",
                            ) from exc
                        if (
                            not stat.S_ISREG(pre_pub_st.st_mode)
                            or pre_pub_st.st_nlink != 1
                            or (int(pre_pub_st.st_dev), int(pre_pub_st.st_ino)) != expected_tmp_id
                            or int(pre_pub_st.st_size) != int(verified_bytes)
                        ):
                            raise ArchiveError(
                                "archive_temp_replaced",
                                "Temporary archive file was replaced before publish.",
                            )
                        # 9. Immutable publish (never overwrite existing revisions).
                        try:
                            _rename_noreplace(
                                pub_dest_fd,
                                tmp_name,
                                pub_dest_fd,
                                final_name,
                                expected_src_id=expected_tmp_id,
                            )
                            published = True
                        except OSError as exc:
                            if exc.errno == errno.EEXIST:
                                raise ArchiveError(
                                    "archive_revision_exists",
                                    f"Immutable archive revision already exists: {rev_name}",
                                    status=409,
                                ) from exc
                            raise
                    finally:
                        os.close(pub_dest_fd)

                # 9b. Reopen published revision through a freshly pinned root and verify
                #     BEFORE committing archive.json or running any local cleanup.
                source_bytes = int(before_snapshot["source_bytes"])
                compression_ratio = (verified_bytes / source_bytes) if source_bytes > 0 else 0.0
                eff_post_valid = postprocess_export_valid
                if eff_post_valid is None and raw_run_record.get("postprocess_export_valid") is not None:
                    eff_post_valid = bool(raw_run_record.get("postprocess_export_valid"))
                eff_post_digest = postprocess_setup_digest or raw_run_record.get("postprocess_setup_digest")
                field_item = next(
                    (item for item in before_snapshot["files"] if item["category"] == "root" and item["rel_path"] == "field_g_w_m2.npy"),
                    None,
                )
                rev_entry = {
                    "revision": next_rev,
                    "rel_path": final_rel_path,
                    "format": "tar",
                    "codec": codec,
                    "archive_bytes": int(verified_bytes),
                    "source_bytes": source_bytes,
                    "source_allocated_bytes": int(before_snapshot["source_allocated_bytes"]),
                    "compression_ratio": round(compression_ratio, 6),
                    "archive_sha256": verified_sha,
                    "manifest_sha256": verified_manifest_sha,
                    "file_count": len(before_snapshot["files"]),
                    "verified_at": _now(),
                    "omissions": all_omissions,
                    "volume_identity": opened.volume_identity,
                    "postprocess_export_valid": eff_post_valid,
                    "postprocess_setup_digest": eff_post_digest,
                    "archived_field_npy": field_item is not None,
                    "archived_field_sha256": field_item["sha256"] if field_item is not None else None,
                }
                with open_archive_root(
                    configured,
                    data_root=data_root,
                    allow_init=False,
                    expected_volume_identity=opened.volume_identity,
                ) as post_pub_root:
                    pub_fd, _pub_name, verified_pub_manifest = _verify_published_revision(
                        post_pub_root,
                        rev_entry,
                        expected_parent_id=expected_dest_dir_id,
                        expected_st_dev=expected_tmp_id[0],
                        expected_st_ino=expected_tmp_id[1],
                        expected_manifest=manifest,
                    )
                    os.close(pub_fd)
            except (ArchiveError, OSError) as exc:
                if tmp_fd >= 0:
                    with contextlib.suppress(OSError):
                        os.close(tmp_fd)
                    tmp_fd = -1
                if not published:
                    try:
                        with open_archive_root(
                            configured,
                            data_root=data_root,
                            allow_init=False,
                            expected_volume_identity=opened.volume_identity,
                        ) as cleanup_root:
                            removed, warn = _unlink_orphan_temp_if_proven(cleanup_root, pending_temp)
                    except ArchiveMountUnavailableError as mount_exc:
                        removed, warn = False, f"orphan_temp_preserved: {mount_exc.message}"
                    if warn and not removed:
                        existing.setdefault("orphan_warnings", []).append(warn)
                        clear_pending_on_fail = False
                if isinstance(exc, ArchiveError):
                    code, msg = exc.code, exc.message
                elif exc.errno == errno.ENOSPC:
                    code, msg = "archive_destination_full", "Archive destination ran out of space (ENOSPC)."
                else:
                    code, msg = "archive_io_error", f"Archival I/O failure: {exc.strerror or type(exc).__name__}"
                os.close(dest_dir_fd)
                return _record_failed_attempt(
                    run_dir,
                    existing,
                    code,
                    msg,
                    preserve_last_valid_export=bool(revisions),
                    clear_pending_temp=clear_pending_on_fail,
                )
            finally:
                if tmp_fd >= 0:
                    with contextlib.suppress(OSError):
                        os.close(tmp_fd)
            os.close(dest_dir_fd)

            # 10. Commit verified revision in archive.json (single commit point).
            assert rev_entry is not None and verified_pub_manifest is not None
            revisions.append(rev_entry)
            existing["revisions"] = revisions
            existing["current_revision"] = next_rev
            existing["pending_temp"] = None
            existing["archive_error_code"] = None
            existing["archive_error"] = None
            if eff_post_valid is True or (eff_post_valid is None and existing.get("last_valid_export_revision") is None):
                existing["last_valid_export_revision"] = next_rev

            if not cleanup_local:
                local_usage = measure_tree_usage(run_dir)
                existing["local_apparent_bytes"] = local_usage["apparent_bytes"]
                existing["local_allocated_bytes"] = local_usage["allocated_bytes"]
                existing["archive_status"] = "verified"
                existing = write_archive_record(run_dir, existing)
                reconcile_run_json_from_archive(run_dir)
                return existing

            # 11. Commit cleanup intent (including case_subdir) BEFORE deleting any local file.
            verified_manifest_members = _manifest_member_index(verified_pub_manifest)
            cleanup_plan = [
                {
                    "rel_path": item["rel_path"],
                    "category": item["category"],
                    "original_rel_path": (
                        f"{case_subdir}/{item['rel_path']}" if item["category"] == "case" else item["rel_path"]
                    ),
                    "st_dev": item["st_dev"],
                    "st_ino": item["st_ino"],
                    "st_size": item["st_size"],
                    "st_blocks": item["st_blocks"],
                    "allocated_bytes": item["allocated_bytes"],
                    "sha256": item["sha256"],
                }
                for item in before_snapshot["files"]
                if item["category"] == "case" or not _is_retained_root_file(item["rel_path"])
            ]
            existing["archive_status"] = "cleaning"
            existing["cleanup_revision"] = next_rev
            existing["cleanup_case_subdir"] = case_subdir
            existing["cleanup_attempt_token"] = uuid4().hex
            existing["cleanup_plan"] = cleanup_plan
            existing["cleanup_dirs"] = before_snapshot["case_dirs"]
            existing["pending_quarantine"] = []
            existing["cleanup_warnings"] = []
            existing = write_archive_record(run_dir, existing)
            reconcile_run_json_from_archive(run_dir)

            existing = _execute_cleanup_unlocked(
                run_dir,
                existing,
                case_subdir=case_subdir,
                verified_manifest_members=verified_manifest_members,
            )
            reconcile_run_json_from_archive(run_dir)
            return existing


def _select_revision(archive_doc: Mapping[str, Any], revision: int | None = None) -> dict[str, Any]:
    revisions = [r for r in archive_doc.get("revisions") or [] if isinstance(r, Mapping)]
    if not revisions:
        raise ArchiveMountUnavailableError("No verified archive revision is recorded for this run.")
    if revision is None:
        current = archive_doc.get("current_revision")
        if current is not None:
            for item in revisions:
                if int(item["revision"]) == int(current):
                    return dict(item)
        return dict(revisions[-1])
    for item in revisions:
        if int(item["revision"]) == int(revision):
            return dict(item)
    raise ArchiveError("archive_revision_not_found", f"Archive revision {revision} was not found.", status=404)


def recover_archive_state(
    run_dir: Path,
    *,
    archive_root: Path | None = None,
    data_root: Path | None = None,
    retry_cleanup: bool = True,
) -> dict[str, Any] | None:
    """Recover interrupted ``archiving`` or halfway ``cleaning`` state from ``archive.json``."""
    with _run_flock(run_dir):
        archive_doc = read_archive_record(run_dir)
        if archive_doc is None:
            return None
        status = archive_doc.get("archive_status")
        configured = _configured_archive_root(archive_root)
        if status == "archiving":
            pending_temp = archive_doc.get("pending_temp")
            warnings = list(archive_doc.get("orphan_warnings") or [])
            if pending_temp is not None and configured is not None:
                expected_vol = pending_temp.get("volume_identity") if isinstance(pending_temp, Mapping) else None
                if not isinstance(expected_vol, Mapping) or any(
                    k not in expected_vol or expected_vol.get(k) is None for k in _VOLUME_IDENTITY_KEYS
                ):
                    warnings.append("orphan_temp_unproven: missing pinned volume_identity")
                else:
                    try:
                        with open_archive_root(
                            configured,
                            data_root=data_root,
                            allow_init=False,
                            expected_volume_identity=expected_vol,
                        ) as opened, _root_flock(opened):
                            removed, warn = _unlink_orphan_temp_if_proven(opened, pending_temp)
                            if warn:
                                warnings.append(warn)
                            if removed or warn is None:
                                archive_doc["pending_temp"] = None
                    except ArchiveMountUnavailableError as exc:
                        warnings.append(f"orphan_temp_preserved: {exc.message}")
            elif pending_temp is not None:
                warnings.append("orphan_temp_preserved: archive root is unconfigured")
            archive_doc["orphan_warnings"] = warnings
            archive_doc["archive_status"] = "interrupted"
            archive_doc["archive_error_code"] = "archive_interrupted"
            archive_doc["archive_error"] = "Archival was interrupted; local source files were preserved intact."
            archive_doc = write_archive_record(run_dir, archive_doc)
            reconcile_run_json_from_archive(run_dir)
            return archive_doc

        if status == "cleaning" and retry_cleanup:
            rev_num = archive_doc.get("cleanup_revision") or archive_doc.get("current_revision")
            if configured is None:
                reconcile_run_json_from_archive(run_dir)
                return archive_doc
            try:
                persisted_case_subdir = _validate_segment(
                    str(archive_doc.get("cleanup_case_subdir") or "case"),
                    "case_subdir",
                )
                revision = _select_revision(archive_doc, int(rev_num) if rev_num is not None else None)
                with open_archive_root(
                    configured,
                    data_root=data_root,
                    allow_init=False,
                    expected_volume_identity=revision.get("volume_identity") or archive_doc.get("volume_identity"),
                ) as opened, _root_flock(opened):
                    vfd, _, verified_manifest = _verify_published_revision(opened, revision)
                    os.close(vfd)
                verified_manifest_members = _manifest_member_index(verified_manifest)
            except (ArchiveError, OSError):
                # Do NOT touch local files until mount, volume identity, and archive SHA-256/manifest are revalidated.
                reconcile_run_json_from_archive(run_dir)
                return archive_doc
            archive_doc = _execute_cleanup_unlocked(
                run_dir,
                archive_doc,
                case_subdir=persisted_case_subdir,
                verified_manifest_members=verified_manifest_members,
            )
            reconcile_run_json_from_archive(run_dir)
            return archive_doc

        reconcile_run_json_from_archive(run_dir)
        return archive_doc


def read_archived_files(
    run_dir: Path,
    wanted_arcnames: Iterable[str],
    *,
    revision: int | None = None,
    archive_root: Path | None = None,
    data_root: Path | None = None,
) -> dict[str, bytes]:
    """Read and integrity-verify selected archive members in a single pass."""
    wanted = set(wanted_arcnames)
    with _run_flock(run_dir):
        archive_doc = read_archive_record(run_dir)
        if archive_doc is None:
            raise ArchiveMountUnavailableError("Run has no verified archive metadata.")
        rev = _select_revision(archive_doc, revision)
        expected_vol = rev.get("volume_identity") or archive_doc.get("volume_identity")
        with open_archive_root(
            archive_root,
            data_root=data_root,
            allow_init=False,
            expected_volume_identity=expected_vol,
        ) as opened:
            rel_path = _validate_relative_path(str(rev["rel_path"]))
            parent_rel, _, filename = rel_path.rpartition("/")
            try:
                parent_fd = _open_subdir_nofollow(opened.root_fd, parent_rel, create=False)
            except OSError as exc:
                raise ArchiveMountUnavailableError("Archive revision directory is unavailable on mount.") from exc
            try:
                fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent_fd)
            except OSError as exc:
                os.close(parent_fd)
                raise ArchiveMountUnavailableError("Archive revision file is unavailable on mount.") from exc
            found: dict[str, bytes] = {}
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                    raise ArchiveError("archive_corrupt", "Archive revision is not a regular unlinked file.")
                _read_and_verify_archive_fd(
                    fd,
                    codec=str(rev.get("codec") or DEFAULT_ARCHIVE_CODEC),
                    expected_archive_sha256=str(rev["archive_sha256"]),
                    expected_manifest_sha256=str(rev.get("manifest_sha256")) if rev.get("manifest_sha256") else None,
                    extract_filter=lambda name: name in wanted,
                    on_member=lambda name, raw: found.__setitem__(name, raw),
                )
            finally:
                os.close(fd)
                os.close(parent_fd)
            return found


def read_archived_case_files(
    run_dir: Path,
    rel_paths: Iterable[str],
    *,
    revision: int | None = None,
    archive_root: Path | None = None,
    data_root: Path | None = None,
) -> dict[str, bytes]:
    """Read verified ``case/<rel_path>`` files from the run's archive revision."""
    mapping = {PAYLOAD_CASE_PREFIX + _validate_relative_path(p): _validate_relative_path(p) for p in rel_paths}
    raw = read_archived_files(
        run_dir,
        mapping.keys(),
        revision=revision,
        archive_root=archive_root,
        data_root=data_root,
    )
    return {mapping[k]: v for k, v in raw.items()}


def has_verified_archive(run_dir: Path) -> bool:
    doc = read_archive_record(run_dir)
    return bool(doc and (doc.get("revisions") or []))


def build_parent_field_archive_ref(parent_run_dir: Path, parent_run_id: str) -> dict[str, Any] | None:
    """Build a durable reference to a parent run's archived ``field_g_w_m2.npy``."""
    doc = read_archive_record(parent_run_dir)
    if doc is None or not (doc.get("revisions") or []):
        return None
    rev = _select_revision(doc, None)
    if not rev.get("archived_field_npy"):
        return None
    field_sha = rev.get("archived_field_sha256")
    if not field_sha:
        with contextlib.suppress(ArchiveError):
            data = read_archived_files(
                parent_run_dir,
                [PAYLOAD_ROOT_PREFIX + "field_g_w_m2.npy"],
                revision=int(rev["revision"]),
            )
            raw = data.get(PAYLOAD_ROOT_PREFIX + "field_g_w_m2.npy")
            if raw is not None:
                field_sha = _sha256_bytes(raw)
    return {
        "parent_run_id": parent_run_id,
        "archive_revision": int(rev["revision"]),
        "archive_rel_path": rev["rel_path"],
        "archive_sha256": rev["archive_sha256"],
        "archive_manifest_sha256": rev.get("manifest_sha256"),
        "codec": rev.get("codec", DEFAULT_ARCHIVE_CODEC),
        "member_arcname": PAYLOAD_ROOT_PREFIX + "field_g_w_m2.npy",
        "sha256": field_sha,
        "volume_identity": rev.get("volume_identity") or doc.get("volume_identity"),
    }


def _read_parent_field_from_ref(
    run_dir: Path,
    ref: Mapping[str, Any],
    *,
    archive_root: Path | None = None,
    data_root: Path | None = None,
) -> bytes:
    """Resolve and integrity-verify ``field_g_w_m2.npy`` from a child's durable parent ref."""
    parent_run_id = _validate_segment(str(ref["parent_run_id"]), "parent_run_id")
    member_arcname = str(ref.get("member_arcname") or (PAYLOAD_ROOT_PREFIX + "field_g_w_m2.npy"))
    expected_member = PAYLOAD_ROOT_PREFIX + "field_g_w_m2.npy"
    if member_arcname != expected_member:
        raise ArchiveError("archive_unsafe_member", "Parent field reference must point to payload/root/field_g_w_m2.npy.")
    expected_vol = ref.get("volume_identity")
    if not isinstance(expected_vol, Mapping) or any(
        k not in expected_vol or expected_vol.get(k) is None for k in _VOLUME_IDENTITY_KEYS
    ):
        raise ArchiveMountUnavailableError("Parent field archive reference is missing pinned volume identity.")
    expected_sha = ref.get("sha256")
    rel_path = _validate_relative_path(str(ref["archive_rel_path"]))
    codec = str(ref.get("codec") or DEFAULT_ARCHIVE_CODEC)
    expected_archive_sha = str(ref["archive_sha256"])
    expected_manifest_sha = ref.get("archive_manifest_sha256")
    parent_dir = run_dir.parent / parent_run_id

    with open_archive_root(
        archive_root,
        data_root=data_root,
        allow_init=False,
        expected_volume_identity=expected_vol,
    ) as opened:
        # Cross-check parent archive.json if present.
        parent_doc = read_archive_record(parent_dir)
        if parent_doc is not None:
            p_rev = _select_revision(parent_doc, int(ref["archive_revision"]))
            if p_rev.get("archive_sha256") != expected_archive_sha:
                raise ArchiveError("archive_corrupt", "Parent archive revision digest no longer matches child reference.")
            if p_rev.get("rel_path") and _validate_relative_path(str(p_rev["rel_path"])) != rel_path:
                raise ArchiveError("archive_corrupt", "Parent archive revision path no longer matches child reference.")
            p_field_sha = p_rev.get("archived_field_sha256")
            if p_field_sha:
                if expected_sha and str(p_field_sha) != str(expected_sha):
                    raise ArchiveError("archive_corrupt", "Parent field digest no longer matches child reference.")
                expected_sha = str(p_field_sha)
        parent_rel, _, filename = rel_path.rpartition("/")
        try:
            parent_fd = _open_subdir_nofollow(opened.root_fd, parent_rel, create=False)
        except OSError as exc:
            raise ArchiveMountUnavailableError("Parent archive revision directory is unavailable on mount.") from exc
        try:
            fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent_fd)
        except OSError as exc:
            os.close(parent_fd)
            raise ArchiveMountUnavailableError("Parent archive revision file is unavailable on mount.") from exc
        found: dict[str, bytes] = {}
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise ArchiveError("archive_corrupt", "Parent archive revision is not a regular unlinked file.")
            _read_and_verify_archive_fd(
                fd,
                codec=codec,
                expected_archive_sha256=expected_archive_sha,
                expected_manifest_sha256=str(expected_manifest_sha) if expected_manifest_sha else None,
                extract_filter=lambda name: name == member_arcname,
                on_member=lambda name, raw: found.__setitem__(name, raw),
            )
        finally:
            os.close(fd)
            os.close(parent_fd)
    raw = found.get(member_arcname)
    if raw is None:
        raise ArchiveError("archive_corrupt", "Referenced parent field_g_w_m2.npy member is missing in archive.")
    if expected_sha and _sha256_bytes(raw) != str(expected_sha):
        raise ArchiveError("archive_corrupt", "Parent field_g_w_m2.npy SHA-256 mismatch against child reference.")
    return raw


def read_light_history_field_bytes(
    run_dir: Path,
    run_record: Mapping[str, Any] | None = None,
    *,
    archive_root: Path | None = None,
    data_root: Path | None = None,
) -> bytes | None:
    """Return ``field_g_w_m2.npy`` bytes locally, from this run's archive, or via parent ref.

    Returns ``None`` if the run never produced a field; raises ``ArchiveMountUnavailableError``
    when the field is archived and the external mount is absent.
    """
    local_field = run_dir / "field_g_w_m2.npy"
    try:
        st = os.lstat(local_field)
        if stat.S_ISLNK(st.st_mode):
            raise ArchiveError("archive_unsafe_member", "field_g_w_m2.npy must not be a symlink.")
        if stat.S_ISREG(st.st_mode):
            return local_field.read_bytes()
    except FileNotFoundError:
        pass

    archive_doc = read_archive_record(run_dir)
    if archive_doc is not None and archive_doc.get("revisions"):
        rev = _select_revision(archive_doc, None)
        if rev.get("archived_field_npy"):
            data = read_archived_files(
                run_dir,
                [PAYLOAD_ROOT_PREFIX + "field_g_w_m2.npy"],
                revision=int(rev["revision"]),
                archive_root=archive_root,
                data_root=data_root,
            )
            if PAYLOAD_ROOT_PREFIX + "field_g_w_m2.npy" in data:
                return data[PAYLOAD_ROOT_PREFIX + "field_g_w_m2.npy"]

    ref = (archive_doc or {}).get("parent_field_archive_ref") or (run_record or {}).get("parent_field_archive_ref")
    if isinstance(ref, Mapping):
        return _read_parent_field_from_ref(run_dir, ref, archive_root=archive_root, data_root=data_root)
    return None


def extract_archived_case_to_staging(
    run_dir: Path,
    staging_case_dir: Path,
    *,
    revision: int | None = None,
    archive_root: Path | None = None,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """Extract only verified ``payload/case/*`` members into a fresh empty ``staging_case_dir``."""
    stage_fd = _mkdir_parents_nofollow_fsync(Path(staging_case_dir))
    try:
        with os.scandir(stage_fd) as it:
            if any(True for _ in it):
                raise ArchiveError("restore_target_not_empty", "Staging case directory must be empty.")
        with _run_flock(run_dir):
            archive_doc = read_archive_record(run_dir)
            if archive_doc is None:
                raise ArchiveMountUnavailableError("Run has no verified archive metadata.")
            rev = _select_revision(archive_doc, revision)
            expected_vol = rev.get("volume_identity") or archive_doc.get("volume_identity")
            with open_archive_root(
                archive_root,
                data_root=data_root,
                allow_init=False,
                expected_volume_identity=expected_vol,
            ) as opened:
                rel_path = _validate_relative_path(str(rev["rel_path"]))
                parent_rel, _, filename = rel_path.rpartition("/")
                try:
                    parent_fd = _open_subdir_nofollow(opened.root_fd, parent_rel, create=False)
                except OSError as exc:
                    raise ArchiveMountUnavailableError("Archive revision directory is unavailable on mount.") from exc
                try:
                    fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent_fd)
                except OSError as exc:
                    os.close(parent_fd)
                    raise ArchiveMountUnavailableError("Archive revision file is unavailable on mount.") from exc
                try:
                    st = os.fstat(fd)
                    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                        raise ArchiveError("archive_corrupt", "Archive revision is not a regular unlinked file.")

                    def _write_stream(arcname: str, member: tarfile.TarInfo, extracted: Any, _unused: str) -> tuple[str, int]:
                        rel = _validate_relative_path(arcname[len(PAYLOAD_CASE_PREFIX):])
                        sub_rel, _, leaf = rel.rpartition("/")
                        dst_parent_fd = _open_subdir_nofollow(stage_fd, sub_rel, create=True)
                        out_fd = -1
                        digest = hashlib.sha256()
                        size = 0
                        try:
                            out_fd = os.open(
                                leaf,
                                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                stat.S_IMODE(member.mode) or 0o644,
                                dir_fd=dst_parent_fd,
                            )
                            while chunk := extracted.read(STREAM_CHUNK_BYTES):
                                digest.update(chunk)
                                view = memoryview(chunk)
                                written = 0
                                while written < len(view):
                                    n = os.write(out_fd, view[written:])
                                    if n <= 0:
                                        raise OSError(errno.EIO, "Short write during archive extraction")
                                    written += n
                                size += len(chunk)
                            _fsync_fd(out_fd)
                            _fsync_fd(dst_parent_fd)
                            return digest.hexdigest(), size
                        finally:
                            if out_fd >= 0:
                                with contextlib.suppress(OSError):
                                    os.close(out_fd)
                            os.close(dst_parent_fd)

                    _sha, _bytes, manifest, _msha = _read_and_verify_archive_fd(
                        fd,
                        codec=str(rev.get("codec") or DEFAULT_ARCHIVE_CODEC),
                        expected_archive_sha256=str(rev["archive_sha256"]),
                        expected_manifest_sha256=str(rev.get("manifest_sha256")) if rev.get("manifest_sha256") else None,
                        extract_filter=lambda name: name.startswith(PAYLOAD_CASE_PREFIX),
                        on_member_stream=_write_stream,
                    )
                    return {"revision": int(rev["revision"]), "manifest": manifest}
                finally:
                    os.close(fd)
                    os.close(parent_fd)
    finally:
        os.close(stage_fd)


def _check_restore_target_conflicts(run_dir: Path, manifest: Mapping[str, Any]) -> None:
    """Refuse non-empty ``case/``, symlinked ``case/``, or conflicting existing root payloads."""
    case_path = run_dir / "case"
    try:
        st = os.lstat(case_path)
    except FileNotFoundError:
        st = None
    if st is not None:
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise ArchiveError("restore_target_conflict", "Target case/ path is not a regular directory.", status=409)
        if any(case_path.iterdir()):
            raise ArchiveError("restore_target_not_empty", "Target case/ directory is not empty; refusing restore.", status=409)

    for entry in manifest.get("members") or []:
        if entry.get("category") != "root":
            continue
        rel = _validate_relative_path(str(entry["rel_path"]))
        if rel in (RUN_JSON_NAME, ARCHIVE_JSON_NAME):
            continue
        target = run_dir / rel
        try:
            rst = os.lstat(target)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(rst.st_mode) or not stat.S_ISREG(rst.st_mode):
            raise ArchiveError("restore_target_conflict", f"Existing target root path is unsafe: {redact_text(rel)}", status=409)
        if _is_retained_root_file(rel):
            # Retained local metadata must match byte-for-byte or refuse conflict.
            actual_sha = _sha256_bytes(target.read_bytes())
            if actual_sha != str(entry["sha256"]):
                raise ArchiveError(
                    "restore_target_conflict",
                    f"Existing local file conflicts with archived payload: {redact_text(rel)}",
                    status=409,
                )
        else:
            raise ArchiveError(
                "restore_target_conflict",
                f"Existing local payload would conflict with restore: {redact_text(rel)}",
                status=409,
            )


def _restore_offline_child_from_parent_ref(
    run_dir: Path,
    archive_doc: dict[str, Any],
    parent_ref: Mapping[str, Any],
    *,
    archive_root: Path | None = None,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """Restore ``field_g_w_m2.npy`` for an offline-created child run that has no revision of its own."""
    parent_field_bytes = _read_parent_field_from_ref(
        run_dir, parent_ref, archive_root=archive_root, data_root=data_root
    )
    verified_sha = _sha256_bytes(parent_field_bytes)
    run_dir_fd = _open_dir_nofollow(run_dir)
    staging_name = f".restore_staging.{uuid4().hex}"
    stage_created = False
    restored_files: list[str] = []
    try:
        local_exists = False
        try:
            fst = os.lstat("field_g_w_m2.npy", dir_fd=run_dir_fd)
            if stat.S_ISLNK(fst.st_mode) or not stat.S_ISREG(fst.st_mode):
                raise ArchiveError("restore_target_conflict", "Existing field_g_w_m2.npy path is unsafe.", status=409)
            lfd = os.open("field_g_w_m2.npy", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=run_dir_fd)
            try:
                actual_sha, _sz, _alloc = _sha256_fd(lfd)
            finally:
                os.close(lfd)
            if actual_sha != verified_sha:
                raise ArchiveError(
                    "restore_target_conflict",
                    "Existing field_g_w_m2.npy conflicts with parent archive ref.",
                    status=409,
                )
            local_exists = True
        except FileNotFoundError:
            pass

        if not local_exists:
            os.mkdir(staging_name, mode=0o755, dir_fd=run_dir_fd)
            _fsync_fd(run_dir_fd)
            stage_created = True
            stage_fd = os.open(staging_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=run_dir_fd)
            try:
                root_stage_fd = _open_subdir_nofollow(stage_fd, "root", create=True)
                try:
                    pfd = os.open(
                        "field_g_w_m2.npy",
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                        0o644,
                        dir_fd=root_stage_fd,
                    )
                    try:
                        view = memoryview(parent_field_bytes)
                        written = 0
                        while written < len(view):
                            n = os.write(pfd, view[written:])
                            if n <= 0:
                                raise OSError(errno.EIO, "Short write staging parent field")
                            written += n
                        _fsync_fd(pfd)
                    finally:
                        os.close(pfd)
                    _fsync_fd(root_stage_fd)
                    _rename_noreplace(root_stage_fd, "field_g_w_m2.npy", run_dir_fd, "field_g_w_m2.npy")
                    restored_files.append("field_g_w_m2.npy")
                finally:
                    os.close(root_stage_fd)
            finally:
                os.close(stage_fd)

        local_usage = measure_tree_usage(run_dir)
        archive_doc["parent_field_archive_ref"] = dict(parent_ref)
        archive_doc["archive_status"] = "restored"
        archive_doc["restored_at"] = _now()
        archive_doc["restored_revision"] = None
        archive_doc["restored_parent_revision"] = int(parent_ref["archive_revision"])
        archive_doc["archive_error_code"] = None
        archive_doc["archive_error"] = None
        archive_doc["local_apparent_bytes"] = local_usage["apparent_bytes"]
        archive_doc["local_allocated_bytes"] = local_usage["allocated_bytes"]
        archive_doc = write_archive_record(run_dir, archive_doc)
        reconcile_run_json_from_archive(run_dir)
        return {
            **archive_summary_fields(archive_doc),
            "restored_revision": None,
            "restored_parent_revision": int(parent_ref["archive_revision"]),
            "restored_items": restored_files,
        }
    finally:
        if stage_created:
            _rmtree_dir_fd_safe(run_dir_fd, staging_name)
        os.close(run_dir_fd)


def restore_run_archive(
    run_dir: Path,
    *,
    revision: int | None = None,
    archive_root: Path | None = None,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """Explicitly restore both ``case/`` and archived root payloads via a verified sibling staging dir."""
    run_dir = Path(run_dir)
    with _run_flock(run_dir):
        archive_doc = read_archive_record(run_dir)
        if archive_doc is None or not (archive_doc.get("revisions") or []):
            run_record = _read_json_file(run_dir / RUN_JSON_NAME) or {}
            parent_ref = (archive_doc or {}).get("parent_field_archive_ref") or run_record.get("parent_field_archive_ref")
            if isinstance(parent_ref, Mapping):
                if revision is not None:
                    raise ArchiveError(
                        "archive_revision_not_found",
                        f"Archive revision {revision} was not found for this run.",
                        status=404,
                    )
                doc = dict(archive_doc) if archive_doc is not None else {
                    "schema_version": ARCHIVE_SCHEMA_VERSION,
                    "run_id": str(run_record.get("run_id") or run_dir.name),
                    "archive_enabled": is_archive_configured(archive_root),
                    "revisions": [],
                    "current_revision": None,
                    "freed_local_bytes": 0,
                    "freed_local_allocated_bytes": 0,
                    "orphan_warnings": [],
                }
                return _restore_offline_child_from_parent_ref(
                    run_dir, doc, parent_ref, archive_root=archive_root, data_root=data_root
                )
            raise ArchiveMountUnavailableError("Run has no verified archive to restore.")
        rev = _select_revision(archive_doc, revision)
        expected_vol = rev.get("volume_identity") or archive_doc.get("volume_identity")

        # Validate mount and read/verify into sibling staging dir before installing anything.
        with open_archive_root(
            archive_root,
            data_root=data_root,
            allow_init=False,
            expected_volume_identity=expected_vol,
        ) as opened:
            rel_path = _validate_relative_path(str(rev["rel_path"]))
            parent_rel, _, filename = rel_path.rpartition("/")
            try:
                parent_fd = _open_subdir_nofollow(opened.root_fd, parent_rel, create=False)
            except OSError as exc:
                raise ArchiveMountUnavailableError("Archive revision directory is unavailable on mount.") from exc
            try:
                fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent_fd)
            except OSError as exc:
                os.close(parent_fd)
                raise ArchiveMountUnavailableError("Archive revision file is unavailable on mount.") from exc

            run_dir_fd = _open_dir_nofollow(run_dir)
            staging_name = f".restore_staging.{uuid4().hex}"
            os.mkdir(staging_name, mode=0o755, dir_fd=run_dir_fd)
            _fsync_fd(run_dir_fd)
            stage_fd = os.open(staging_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=run_dir_fd)
            stage_case_dir_created = False
            restored_files: list[str] = []
            try:
                arch_st = os.fstat(fd)
                if not stat.S_ISREG(arch_st.st_mode) or arch_st.st_nlink != 1:
                    raise ArchiveError("archive_corrupt", "Archive revision is not a regular unlinked file.")
                def _stage_stream(arcname: str, member: tarfile.TarInfo, extracted: Any, _unused: str) -> tuple[str, int]:
                    nonlocal stage_case_dir_created
                    if arcname.startswith(PAYLOAD_CASE_PREFIX):
                        sub_rel_full = f"case/{_validate_relative_path(arcname[len(PAYLOAD_CASE_PREFIX):])}"
                        stage_case_dir_created = True
                    elif arcname.startswith(PAYLOAD_ROOT_PREFIX):
                        rel = _validate_relative_path(arcname[len(PAYLOAD_ROOT_PREFIX):])
                        if rel in (RUN_JSON_NAME, ARCHIVE_JSON_NAME):
                            # Drain without staging over live metadata.
                            d = hashlib.sha256()
                            sz = 0
                            while ch := extracted.read(STREAM_CHUNK_BYTES):
                                d.update(ch)
                                sz += len(ch)
                            return d.hexdigest(), sz
                        sub_rel_full = f"root/{rel}"
                    else:
                        d = hashlib.sha256()
                        sz = 0
                        while ch := extracted.read(STREAM_CHUNK_BYTES):
                            d.update(ch)
                            sz += len(ch)
                        return d.hexdigest(), sz
                    parent_sub, _, leaf = sub_rel_full.rpartition("/")
                    dst_parent_fd = _open_subdir_nofollow(stage_fd, parent_sub, create=True)
                    out_fd = -1
                    digest = hashlib.sha256()
                    size = 0
                    try:
                        out_fd = os.open(
                            leaf,
                            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                            stat.S_IMODE(member.mode) or 0o644,
                            dir_fd=dst_parent_fd,
                        )
                        while chunk := extracted.read(STREAM_CHUNK_BYTES):
                            digest.update(chunk)
                            view = memoryview(chunk)
                            written = 0
                            while written < len(view):
                                n = os.write(out_fd, view[written:])
                                if n <= 0:
                                    raise OSError(errno.EIO, "Short write during restore staging")
                                written += n
                            size += len(chunk)
                        _fsync_fd(out_fd)
                        _fsync_fd(dst_parent_fd)
                        return digest.hexdigest(), size
                    finally:
                        if out_fd >= 0:
                            with contextlib.suppress(OSError):
                                os.close(out_fd)
                        os.close(dst_parent_fd)

                _sha, _bytes, manifest, _msha = _read_and_verify_archive_fd(
                    fd,
                    codec=str(rev.get("codec") or DEFAULT_ARCHIVE_CODEC),
                    expected_archive_sha256=str(rev["archive_sha256"]),
                    expected_manifest_sha256=str(rev.get("manifest_sha256")) if rev.get("manifest_sha256") else None,
                    extract_filter=lambda name: name.startswith(PAYLOAD_CASE_PREFIX) or name.startswith(PAYLOAD_ROOT_PREFIX),
                    on_member_stream=_stage_stream,
                )

                # Refuse non-empty case/ or conflicting root payloads BEFORE installing anything.
                _check_restore_target_conflicts(run_dir, manifest)

                # If this run references a parent's archived field_g_w_m2.npy, resolve and verify it too.
                run_record = _read_json_file(run_dir / RUN_JSON_NAME) or {}
                parent_ref = archive_doc.get("parent_field_archive_ref") or run_record.get("parent_field_archive_ref")
                staged_parent_field = False
                if isinstance(parent_ref, Mapping) and not rev.get("archived_field_npy"):
                    parent_field_bytes = _read_parent_field_from_ref(
                        run_dir, parent_ref, archive_root=archive_root, data_root=data_root
                    )
                    expected_parent_sha = _sha256_bytes(parent_field_bytes)
                    local_field = run_dir / "field_g_w_m2.npy"
                    if local_field.exists() or local_field.is_symlink():
                        if local_field.is_symlink() or not local_field.is_file():
                            raise ArchiveError("restore_target_conflict", "Existing field_g_w_m2.npy path is unsafe.", status=409)
                        if _sha256_bytes(local_field.read_bytes()) != expected_parent_sha:
                            raise ArchiveError("restore_target_conflict", "Existing field_g_w_m2.npy conflicts with parent archive ref.", status=409)
                    else:
                        root_stage_fd = _open_subdir_nofollow(stage_fd, "root", create=True)
                        try:
                            pfd = os.open(
                                "field_g_w_m2.npy",
                                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                0o644,
                                dir_fd=root_stage_fd,
                            )
                            try:
                                view = memoryview(parent_field_bytes)
                                written = 0
                                while written < len(view):
                                    n = os.write(pfd, view[written:])
                                    if n <= 0:
                                        raise OSError(errno.EIO, "Short write staging parent field")
                                    written += n
                                _fsync_fd(pfd)
                            finally:
                                os.close(pfd)
                            _fsync_fd(root_stage_fd)
                        finally:
                            os.close(root_stage_fd)
                        staged_parent_field = True

                # Install staged case/ (after removing empty case/ if present) without clobbering.
                if stage_case_dir_created:
                    try:
                        cst = os.lstat("case", dir_fd=run_dir_fd)
                        if stat.S_ISDIR(cst.st_mode):
                            os.rmdir("case", dir_fd=run_dir_fd)
                            _fsync_fd(run_dir_fd)
                    except FileNotFoundError:
                        pass
                    _rename_noreplace(stage_fd, "case", run_dir_fd, "case")
                    restored_files.append("case/")

                # Install staged root payloads without overwriting existing files.
                root_entries = [
                    _validate_relative_path(str(e["rel_path"]))
                    for e in manifest.get("members") or []
                    if e.get("category") == "root" and e.get("rel_path") not in (RUN_JSON_NAME, ARCHIVE_JSON_NAME)
                ]
                if staged_parent_field and "field_g_w_m2.npy" not in root_entries:
                    root_entries.append("field_g_w_m2.npy")
                if root_entries:
                    stage_root_fd = _open_subdir_nofollow(stage_fd, "root", create=False)
                    try:
                        for rel in root_entries:
                            sub_rel, _, leaf = rel.rpartition("/")
                            if (run_dir / rel).exists():
                                # Retained file verified identical; keep local copy.
                                continue
                            src_parent_fd = _open_subdir_nofollow(stage_root_fd, sub_rel, create=False)
                            dst_parent_fd = _open_subdir_nofollow(run_dir_fd, sub_rel, create=True)
                            try:
                                _rename_noreplace(src_parent_fd, leaf, dst_parent_fd, leaf)
                                restored_files.append(rel)
                            finally:
                                os.close(src_parent_fd)
                                os.close(dst_parent_fd)
                    finally:
                        os.close(stage_root_fd)

                local_usage = measure_tree_usage(run_dir)
                archive_doc["archive_status"] = "restored"
                archive_doc["restored_at"] = _now()
                archive_doc["restored_revision"] = int(rev["revision"])
                archive_doc["archive_error_code"] = None
                archive_doc["archive_error"] = None
                archive_doc["local_apparent_bytes"] = local_usage["apparent_bytes"]
                archive_doc["local_allocated_bytes"] = local_usage["allocated_bytes"]
                archive_doc = write_archive_record(run_dir, archive_doc)
                reconcile_run_json_from_archive(run_dir)
                return {
                    **archive_summary_fields(archive_doc),
                    "restored_revision": int(rev["revision"]),
                    "restored_items": restored_files,
                }
            finally:
                # Remove only our own temporary staging dir safely without following symlinks.
                os.close(stage_fd)
                _rmtree_dir_fd_safe(run_dir_fd, staging_name)
                os.close(run_dir_fd)
                os.close(fd)
                os.close(parent_fd)


def _rmtree_dir_fd_safe(parent_fd: int, name: str) -> None:
    """Safely remove a directory owned by this module using ``dir_fd`` and ``O_NOFOLLOW``."""
    try:
        st = os.lstat(name, dir_fd=parent_fd)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return
    dir_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    try:
        with os.scandir(dir_fd) as it:
            entries = [entry.name for entry in it]
        for child in entries:
            cst = os.lstat(child, dir_fd=dir_fd)
            if stat.S_ISDIR(cst.st_mode) and not stat.S_ISLNK(cst.st_mode):
                _rmtree_dir_fd_safe(dir_fd, child)
            else:
                os.unlink(child, dir_fd=dir_fd)
    finally:
        os.close(dir_fd)
    with contextlib.suppress(OSError):
        os.rmdir(name, dir_fd=parent_fd)
        _fsync_fd(parent_fd)


def record_disabled_archive(run_dir: Path, record: Mapping[str, Any]) -> dict[str, Any]:
    """Return ``record`` stamped with ``archive_status='disabled'`` without touching files."""
    return {
        **record,
        "archive_enabled": False,
        "archive_status": "disabled",
    }


def record_parent_field_ref(run_dir: Path, ref: Mapping[str, Any]) -> dict[str, Any]:
    """Persist a durable parent-field archive reference in the child run's ``archive.json``."""
    with _run_flock(run_dir):
        doc = read_archive_record(run_dir) or {
            "schema_version": ARCHIVE_SCHEMA_VERSION,
            "archive_enabled": is_archive_configured(),
            "archive_status": "pending" if is_archive_configured() else "disabled",
            "revisions": [],
            "current_revision": None,
            "freed_local_bytes": 0,
            "freed_local_allocated_bytes": 0,
            "orphan_warnings": [],
        }
        doc["parent_field_archive_ref"] = dict(ref)
        doc = write_archive_record(run_dir, doc)
        reconcile_run_json_from_archive(run_dir)
        return doc


def record_failed_repostprocess_export(run_dir: Path, error: str) -> dict[str, Any] | None:
    """Keep prior archived revision addressable as last valid export after a failed repostprocess."""
    with _run_flock(run_dir):
        doc = read_archive_record(run_dir)
        if doc is None:
            return None
        doc["archive_error_code"] = "repostprocess_failed"
        doc["archive_error"] = redact_text(error)
        doc = write_archive_record(run_dir, doc)
        reconcile_run_json_from_archive(run_dir)
        return doc
