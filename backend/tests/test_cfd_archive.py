"""Comprehensive offline tests for Spec 521 verified CFD archival."""

from __future__ import annotations

import errno
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
import threading
import time
from collections import namedtuple
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from app.core.config import get_settings
from app.modules.bluecad.cfd_pipe import (
    archive,
    case_runs,
    generic_flow_execution,
    light_execution,
    light_settings,
    streamline_case,
)
from app.modules.bluecad.cfd_pipe.generic_flow_settings import admit_generic_flow_postprocess_settings
from app.modules.bluecad.cfd_pipe.mesh_limits import admit_mesh_limits, read_host
from app.modules.bluecad.cfd_pipe.snappy_execution import POLYMESH_FILES
from app.modules.bluecad.registry import ToolRunResult

_REPO_ROOT = Path(__file__).resolve().parents[2]
_FAKE_STAT = namedtuple("FakeStat", "st_mode st_dev st_ino st_size st_nlink st_mtime_ns st_ctime_ns st_blocks st_mtime")
_FAKE_VFS = namedtuple("FakeVfs", "f_fsid")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_mount_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    archive_dev: int = 999,
    data_dev: int = 111,
    host_dev: int | None = None,
    archive_fsid: int = 424242,
    archive_source: str = "/dev/sdb1",
    archive_fs_type: str = "ext4",
    host_source: str = "/dev/sda1",
    host_fs_type: str = "ext4",
    mount_present: bool = True,
) -> tuple[Path, Path]:
    """Configure an isolated data_root + archive_root using boundary doubles (no bypass flag)."""
    data_root = tmp_path / "data_root"
    data_root.mkdir(parents=True, exist_ok=True)
    archive_root = tmp_path / "ext_archive"
    archive_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(data_root))
    monkeypatch.setenv("JARVISOS_CFD_ARCHIVE_ROOT", str(archive_root))
    if host_dev is not None:
        host_disk = tmp_path / "host_disk"
        host_disk.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("JARVISOS_HOST_DISK_PATH", str(host_disk))
    else:
        host_disk = None
        monkeypatch.delenv("JARVISOS_HOST_DISK_PATH", raising=False)
    get_settings.cache_clear()

    real_fstat = os.fstat
    real_stat = os.stat
    real_fstatvfs = os.fstatvfs
    real_open = os.open

    arch_fd_set: set[int] = set()
    arch_norm = os.path.normpath(str(archive_root))
    data_norm = os.path.normpath(str(data_root))
    host_norm = os.path.normpath(str(host_disk)) if host_disk is not None else None

    def _patched_open(path, flags, mode=0o777, *, dir_fd=None):
        fd = real_open(path, flags, mode, dir_fd=dir_fd)
        if dir_fd is None and os.path.normpath(str(path)) == arch_norm:
            arch_fd_set.add(fd)
        return fd

    real_close = os.close

    def _patched_close(fd):
        arch_fd_set.discard(fd)
        return real_close(fd)

    def _clone_stat(st, dev: int):
        return _FAKE_STAT(
            st.st_mode, dev, st.st_ino, st.st_size, st.st_nlink,
            st.st_mtime_ns, st.st_ctime_ns, getattr(st, "st_blocks", 8), st.st_mtime,
        )

    def _patched_fstat(fd):
        st = real_fstat(fd)
        if fd in arch_fd_set:
            return _clone_stat(st, archive_dev)
        return st

    def _patched_stat(path, *, dir_fd=None, follow_symlinks=True):
        st = real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
        if dir_fd is None:
            pnorm = os.path.normpath(str(path))
            if pnorm == arch_norm:
                return _clone_stat(st, archive_dev)
            if pnorm == data_norm:
                return _clone_stat(st, data_dev)
            if host_norm is not None and pnorm == host_norm:
                return _clone_stat(st, host_dev if host_dev is not None else data_dev)
        return st

    def _patched_fstatvfs(fd):
        if fd in arch_fd_set:
            return _FAKE_VFS(archive_fsid)
        return real_fstatvfs(fd)

    mount_lines = [
        f"10 1 8:1 / {data_norm} rw - ext4 /dev/sda2 rw",
    ]
    if host_norm is not None:
        mount_lines.append(f"11 1 8:2 / {host_norm} rw - {host_fs_type} {host_source} rw")
    if mount_present:
        mount_lines.append(f"20 1 8:16 / {arch_norm} rw - {archive_fs_type} {archive_source} rw")
    mount_entries = archive.parse_mountinfo("\n".join(mount_lines))

    real_is_git = archive.is_inside_git_checkout

    def _patched_is_git(p: Path) -> bool:
        pn = Path(os.path.normpath(str(p)))
        # Ignore any stray /tmp/.git on the test host for the simulated mount root only.
        if pn == Path(arch_norm) or pn.is_relative_to(Path(arch_norm)):
            return False
        return real_is_git(p)

    monkeypatch.setattr(os, "open", _patched_open)
    monkeypatch.setattr(os, "close", _patched_close)
    monkeypatch.setattr(os, "fstat", _patched_fstat)
    monkeypatch.setattr(os, "stat", _patched_stat)
    monkeypatch.setattr(os, "fstatvfs", _patched_fstatvfs)
    monkeypatch.setattr(archive, "read_mountinfo", lambda *_a, **_kw: mount_entries)
    monkeypatch.setattr(archive, "is_inside_git_checkout", _patched_is_git)
    return data_root, archive_root


def _make_run_dir(
    data_root: Path,
    run_id: str,
    *,
    kind: str = "pipe",
    workspace_id: str = "ws1",
    component_id: str = "comp1",
    with_processors: bool = True,
    with_field_npy: bool = False,
    with_results: bool = False,
    with_shear: bool = False,
) -> tuple[Path, dict[str, bytes]]:
    run_dir = data_root / "workspaces" / workspace_id / "design_cfd_runs" / component_id / run_id
    case_dir = run_dir / "case"
    (case_dir / "constant" / "polyMesh").mkdir(parents=True)
    (case_dir / "system").mkdir(parents=True)
    (case_dir / "1").mkdir(parents=True)
    (case_dir / "postProcessing" / "pipe_fields" / "1").mkdir(parents=True)

    payloads: dict[str, bytes] = {}
    for name in POLYMESH_FILES:
        content = f"polymesh-{name}-{run_id}\n".encode()
        (case_dir / "constant" / "polyMesh" / name).write_bytes(content)
        payloads[f"case/constant/polyMesh/{name}"] = content

    ctrl = b"application simpleFoam;\nendTime 1;\n"
    (case_dir / "system" / "controlDict").write_bytes(ctrl)
    payloads["case/system/controlDict"] = ctrl

    reconstructed_u = b"reconstructed U field data 1234567890\n"
    (case_dir / "1" / "U").write_bytes(reconstructed_u)
    payloads["case/1/U"] = reconstructed_u

    vtk_data = b"# vtk DataFile Version 2.0\nsurface\nASCII\n"
    (case_dir / "postProcessing" / "pipe_fields" / "1" / "slice.vtk").write_bytes(vtk_data)
    payloads["case/postProcessing/pipe_fields/1/slice.vtk"] = vtk_data

    log_bytes = f"{kind} solver completed End\n".encode()
    (case_dir / f"{kind}.log").write_bytes(log_bytes)
    payloads[f"case/{kind}.log"] = log_bytes

    if with_processors:
        # Deliberately differ in BOTH filename and byte size from reconstructed files!
        for idx in (0, 1):
            pdir = case_dir / f"processor{idx}" / "0.5"
            pdir.mkdir(parents=True)
            data = f"rank {idx} un-reconstructed partial field {'X' * (17 + idx * 13)}\n".encode()
            (pdir / f"U_rank_only_{idx}").write_bytes(data)
            payloads[f"case/processor{idx}/0.5/U_rank_only_{idx}"] = data

    setup_bytes = json.dumps({"kind": kind, "run_id": run_id}, sort_keys=True).encode()
    (run_dir / "setup.json").write_bytes(setup_bytes)
    (run_dir / "contract.json").write_bytes(b'{"version":1}')
    (run_dir / "geometry_spec.json").write_bytes(b'{"parts":[]}')
    (run_dir / "events.jsonl").write_bytes(b'{"seq":1,"kind":"log","line":"ok"}\n')

    if with_results:
        res_doc = {
            "tracks": [
                {
                    "seed_index": 0,
                    "seed": [0.0, 0.0, 0.0],
                    "end": "outlet",
                    "end_patch": "outlet",
                    "complete": True,
                    "samples": 2,
                    "retained_samples": 2,
                    "timed_samples": 2,
                    "duration_s": 1.0,
                    "points": [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0]],
                    "speeds": [1.0, 1.0],
                    "times": [0.0, 1.0],
                    "g_w_m2": [100.0, 50.0],
                }
            ],
            "dropped_seeds": [],
            "stagnation_floor_m_s": 1e-4,
            "distribution": None,
            "field": {"available": True, "count": 4},
        }
        (run_dir / "results.json").write_text(json.dumps(res_doc), encoding="utf-8")

    if with_field_npy:
        arr = np.array([10.0, 20.0, 30.0, 40.0], dtype=float)
        buf = io.BytesIO()
        np.save(buf, arr)
        raw_npy = buf.getvalue()
        (run_dir / "field_g_w_m2.npy").write_bytes(raw_npy)
        payloads["field_g_w_m2.npy"] = raw_npy

    if with_shear:
        (run_dir / "shear_summary.json").write_text(json.dumps({"tau_w_pa": 1.25}), encoding="utf-8")
        (run_dir / "shear_summaries").mkdir(exist_ok=True)
        (run_dir / "shear_summaries" / "s1.json").write_text(json.dumps({"tau_w_pa": 1.25}), encoding="utf-8")

    run_record: dict[str, Any] = {
        "run_id": run_id,
        "workspace_id": workspace_id,
        "component_id": component_id,
        "kind": kind,
        "state": "finished",
        "status": "finished",
        "queued_at": "2026-12-30T00:00:00Z",
        "finished_at": "2026-12-30T00:01:00Z",
        "archive_status": "pending",
        "archive_error": "prior transient message",
    }
    if kind == "light_history":
        run_record.update({
            "light_digest": "sha256:abc123",
            "flow_run_id": "a" * 32,
            "mesh_run_id": "b" * 32,
            "tracks_digest": "sha256:def456",
            "setup_digest": "sha256:setup1",
            "dropped_seeds": [],
            "settings": {"exposure": {"values": {"dark_threshold_w_m2": 60.0}, "sources": {"dark_threshold_w_m2": "user"}}},
            "coverage": {"scope": {"physics": {"exposure": True}}, "entries": [{"id": "modelled_physics", "detail": "tracks"}]},
        })
    (run_dir / "run.json").write_text(json.dumps(run_record, sort_keys=True), encoding="utf-8")
    return run_dir, payloads


def test_disabled_noop_and_legacy_cfd_runs_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root = tmp_path / "data"
    data_root.mkdir()
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(data_root))
    monkeypatch.delenv("JARVISOS_CFD_ARCHIVE_ROOT", raising=False)
    get_settings.cache_clear()

    legacy = data_root / "cfd_runs" / "ws1" / "comp1" / ("f" * 32)
    legacy.mkdir(parents=True)
    (legacy / "run.json").write_text('{"state":"finished"}', encoding="utf-8")
    (legacy / "keep.txt").write_text("legacy", encoding="utf-8")

    run_dir, _ = _make_run_dir(data_root, "1" * 32, kind="pipe", with_processors=True)
    res = archive.archive_run_dir(run_dir)
    assert res["archive_status"] == "disabled"
    assert res["archive_enabled"] is False
    assert (run_dir / "case" / "processor0" / "0.5" / "U_rank_only_0").is_file()
    assert (legacy / "keep.txt").read_text(encoding="utf-8") == "legacy"


def test_git_dir_and_git_worktree_file_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Real .git directory
    repo_dir = tmp_path / "repo_dir"
    (repo_dir / ".git").mkdir(parents=True)
    nested_a = repo_dir / "sub" / "arch"
    nested_a.mkdir(parents=True)
    assert archive.is_inside_git_checkout(nested_a) is True

    # 2. Git worktree .git file
    wt_dir = tmp_path / "wt_dir"
    wt_dir.mkdir()
    (wt_dir / ".git").write_text("gitdir: /some/other/.git/worktrees/wt\n", encoding="utf-8")
    nested_b = wt_dir / "sub" / "arch"
    nested_b.mkdir(parents=True)
    assert archive.is_inside_git_checkout(nested_b) is True

    data_root, _ = _write_mount_env(monkeypatch, tmp_path)
    with pytest.raises(archive.ArchiveMountUnavailableError):
        archive.open_archive_root(nested_a, data_root=data_root, allow_init=True)
    with pytest.raises(archive.ArchiveMountUnavailableError):
        archive.open_archive_root(nested_b, data_root=data_root, allow_init=True)


def test_path_redaction_and_measured_block_accounting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root, arch_root = _write_mount_env(monkeypatch, tmp_path)
    run_dir, _ = _make_run_dir(data_root, "2" * 32, kind="pipe", with_processors=True)
    usage = archive.measure_tree_usage(run_dir)
    assert usage["apparent_bytes"] > 0
    assert usage["allocated_bytes"] >= 0
    assert usage["file_count"] > 0

    redacted = archive.redact_text(f"failed at {arch_root}/secret/file and {data_root}/x")
    assert str(arch_root) not in redacted
    assert str(data_root) not in redacted
    assert "<archive_root>" in redacted or "<path>" in redacted


@pytest.mark.parametrize("kind", ["mesh", "pipe", "generic_flow", "light_history"])
def test_full_round_trip_all_four_run_kinds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    data_root, arch_root = _write_mount_env(monkeypatch, tmp_path)
    run_id = {"mesh": "a", "pipe": "b", "generic_flow": "c", "light_history": "d"}[kind] * 32
    run_dir, payloads = _make_run_dir(
        data_root,
        run_id,
        kind=kind,
        with_processors=True,
        with_field_npy=(kind == "light_history"),
        with_results=(kind == "light_history"),
        with_shear=(kind == "pipe"),
    )

    fadvise_calls: list[int] = []
    real_fadvise = archive._fadvise_dontneed

    def _track_fadvise(fd: int) -> None:
        fadvise_calls.append(fd)
        real_fadvise(fd)

    monkeypatch.setattr(archive, "_fadvise_dontneed", _track_fadvise)

    arch = archive.archive_run_dir(run_dir)
    assert arch["archive_status"] == "verified"
    assert arch["freed_local_bytes"] > 0
    assert arch["revisions"][0]["format"] == "tar"
    assert arch["revisions"][0]["codec"] == "gzip"
    assert arch["revisions"][0]["compression_ratio"] > 0
    assert fadvise_calls  # POSIX_FADV_DONTNEED attempted before read-back

    # Heavy payloads and processor[0-9]* removed locally; retained metadata kept offline.
    assert not (run_dir / "case").exists()
    assert (run_dir / "setup.json").is_file()
    assert (run_dir / "contract.json").is_file()
    assert (run_dir / "events.jsonl").is_file()
    assert (run_dir / "archive.json").is_file()
    if kind == "light_history":
        assert not (run_dir / "field_g_w_m2.npy").exists()
        assert (run_dir / "results.json").is_file()
    if kind == "pipe":
        assert (run_dir / "shear_summary.json").is_file()
        assert (run_dir / "shear_summaries" / "s1.json").is_file()

    # Check frozen solver record inside archive has NO mutable archive fields, and no host paths leaked.
    rev = arch["revisions"][0]
    arch_file = arch_root / rev["rel_path"]
    with tarfile.open(arch_file, "r:gz") as tar:
        frozen = json.loads(tar.extractfile(archive.FROZEN_RECORD_ARCNAME).read().decode("utf-8"))
        manifest_raw = tar.extractfile(archive.MANIFEST_ARCNAME).read().decode("utf-8")
    assert not (set(frozen) & archive.MUTABLE_ARCHIVE_FIELDS)
    assert str(arch_root) not in manifest_raw
    assert str(data_root) not in manifest_raw
    manifest = json.loads(manifest_raw)
    assert manifest["omissions"]
    for om in manifest["omissions"]:
        assert {"path", "bytes", "reason", "recompute"} <= set(om)

    # Restore case/ and root payloads and verify byte-for-byte identity without OS symlinks.
    restored = archive.restore_run_archive(run_dir)
    assert restored["archive_status"] == "restored"
    for rel, expected_bytes in payloads.items():
        target = run_dir / rel
        assert not target.is_symlink()
        assert target.read_bytes() == expected_bytes


def test_mount_and_volume_identity_refusals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Same device as data_root -> refused
    data_root, arch_root = _write_mount_env(monkeypatch, tmp_path, archive_dev=111, data_dev=111)
    with pytest.raises(archive.ArchiveMountUnavailableError):
        archive.open_archive_root(arch_root, data_root=data_root, allow_init=True)

    # Same backing device as JARVISOS_HOST_DISK_PATH -> refused
    data_root, arch_root = _write_mount_env(
        monkeypatch, tmp_path, archive_dev=999, data_dev=111, host_dev=999,
        archive_source="/dev/sda1", host_source="/dev/sda1",
    )
    with pytest.raises(archive.ArchiveMountUnavailableError):
        archive.open_archive_root(arch_root, data_root=data_root, allow_init=True)

    # Unmounted (absent from mountinfo) -> refused
    data_root, arch_root = _write_mount_env(monkeypatch, tmp_path, mount_present=False)
    with pytest.raises(archive.ArchiveMountUnavailableError):
        archive.open_archive_root(arch_root, data_root=data_root, allow_init=True)

    # Valid mount -> archive once, then swap marker UUID -> refused
    data_root, arch_root = _write_mount_env(monkeypatch, tmp_path)
    run_dir, _ = _make_run_dir(data_root, "3" * 32, kind="pipe")
    res = archive.archive_run_dir(run_dir)
    assert res["archive_status"] == "verified"

    marker_path = arch_root / archive.MARKER_FILENAME
    marker_path.write_text(json.dumps({"schema": 1, "marker_uuid": "wrong-uuid"}), encoding="utf-8")
    with pytest.raises(archive.ArchiveMountUnavailableError):
        archive.restore_run_archive(run_dir)

    # Missing marker UUID -> refused
    marker_path.unlink()
    with pytest.raises(archive.ArchiveMountUnavailableError):
        archive.restore_run_archive(run_dir)


def test_corrupt_readback_enospc_and_eexist_preserve_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Corrupt read-back
    data_root, arch_root = _write_mount_env(monkeypatch, tmp_path)
    run_dir, payloads = _make_run_dir(data_root, "4" * 32, kind="pipe")
    real_verify = archive._read_and_verify_archive_fd

    def _corrupt_verify(*args, **kwargs):
        raise archive.ArchiveError("archive_corrupt", "simulated corrupt byte")

    monkeypatch.setattr(archive, "_read_and_verify_archive_fd", _corrupt_verify)
    res = archive.archive_run_dir(run_dir)
    assert res["archive_status"] == "failed"
    assert res["archive_error_code"] == "archive_corrupt"
    assert (run_dir / "case" / "1" / "U").read_bytes() == payloads["case/1/U"]
    assert json.loads((run_dir / "run.json").read_text())["state"] == "finished"
    monkeypatch.setattr(archive, "_read_and_verify_archive_fd", real_verify)

    # 2. ENOSPC during streaming
    def _enospc_stream(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(archive, "_stream_archive_to_fd", _enospc_stream)
    res2 = archive.archive_run_dir(run_dir)
    assert res2["archive_status"] == "failed"
    assert res2["archive_error_code"] == "archive_destination_full"
    assert (run_dir / "case" / "1" / "U").is_file()
    monkeypatch.undo()

    # 3. EEXIST on immutable publish
    data_root, arch_root = _write_mount_env(monkeypatch, tmp_path)
    run_dir3, _ = _make_run_dir(data_root, "5" * 32, kind="pipe")
    dest_dir = arch_root / "runs" / "ws1" / "comp1" / ("5" * 32)
    dest_dir.mkdir(parents=True)
    # Initialize marker so open_archive_root succeeds.
    with archive.open_archive_root(arch_root, data_root=data_root, allow_init=True):
        pass
    (dest_dir / "rev_0001.tar.gz").write_bytes(b"existing-immutable")
    res3 = archive.archive_run_dir(run_dir3)
    assert res3["archive_status"] == "failed"
    assert res3["archive_error_code"] == "archive_revision_exists"
    assert (dest_dir / "rev_0001.tar.gz").read_bytes() == b"existing-immutable"
    assert (run_dir3 / "case" / "1" / "U").is_file()


@pytest.mark.parametrize(
    "bad_name,member_type",
    [
        ("payload/case/../escape", tarfile.REGTYPE),
        ("/abs/escape", tarfile.REGTYPE),
        ("payload/case/bad\x00name", tarfile.REGTYPE),
        ("payload/case/link", tarfile.SYMTYPE),
        ("payload/case/hardlink", tarfile.LNKTYPE),
    ],
)
def test_unsafe_tar_members_refused(bad_name: str, member_type: bytes) -> None:
    info = tarfile.TarInfo(name=bad_name)
    info.type = member_type
    with pytest.raises(archive.ArchiveError):
        archive._validate_tar_member(info)


def test_symlinked_case_root_rejected_before_resolve(tmp_path: Path) -> None:
    real_case = tmp_path / "real_case"
    (real_case / "2" / "polyMesh").mkdir(parents=True)
    (real_case / "1").mkdir(parents=True)
    (real_case / "1" / "U").write_text("U", encoding="utf-8")
    link_case = tmp_path / "link_case"
    link_case.symlink_to(real_case)

    with pytest.raises(streamline_case.VelocityError) as vel_exc:
        streamline_case.read_source_velocity(
            {"kind": "generic_flow", "state": "finished", "status": "finished",
             "residual_converged": True, "solver_mode": "simpleFoam",
             "mesh_run_id": "m", "component_id": "c", "candidate_digest": "d",
             "velocity": {"sha256": "abc", "time": "1", "polymesh_sha256": {"points": "1"}},
             "final_time": "1"},
            link_case,
            {"run_id": "m", "component_id": "c", "candidate_digest": "d",
             "mesh": {"polymesh_sha256": {"points": "1"}}},
        )
    assert vel_exc.value.code == "VELOCITY_SYMLINK"

    # verify_checked_mesh rejects symlinked case root before .resolve()
    setup = {
        "mapping": {
            "candidate_digest": "d",
            "enclosure_id": "enc",
            "solid_id": None,
            "solid_wall": None,
            "inlet": {"name": "inlet", "faces": ["f1"]},
            "outlet": {"name": "outlet", "faces": ["f2"]},
            "enclosure_wall": {"name": "walls", "faces": ["f3"]},
        }
    }
    setup_digest = "sha256:" + _sha(json.dumps(setup, sort_keys=True, separators=(",", ":")).encode())
    with pytest.raises(ValueError, match="symlink"):
        generic_flow_execution.verify_checked_mesh(
            {"kind": "mesh", "state": "finished", "candidate_digest": "d",
             "setup_digest": "s", "setup_file_digest": setup_digest,
             "mesh": {"status": "meshed", "polymesh_sha256": {f: "x" for f in POLYMESH_FILES}}},
            setup,
            link_case,
            current_candidate_digest="d",
            current_mesh_setup_digest="s",
        )


def test_source_changed_during_archive_and_live_json_excluded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root, _ = _write_mount_env(monkeypatch, tmp_path)
    run_dir, _ = _make_run_dir(data_root, "6" * 32, kind="light_history", with_field_npy=True, with_results=True)

    # 1. Mutating root-level field_g_w_m2.npy mid-archive MUST fail with source_changed_during_archive.
    real_stream = archive._stream_archive_to_fd

    def _mutate_field_after_stream(*args, **kwargs):
        out = real_stream(*args, **kwargs)
        (run_dir / "field_g_w_m2.npy").write_bytes(b"mutated-field-bytes")
        return out

    monkeypatch.setattr(archive, "_stream_archive_to_fd", _mutate_field_after_stream)
    res = archive.archive_run_dir(run_dir)
    assert res["archive_status"] == "failed"
    assert res["archive_error_code"] == "source_changed_during_archive"
    assert (run_dir / "field_g_w_m2.npy").read_bytes() == b"mutated-field-bytes"

    # 2. Mutating live run.json / archive.json mid-archive must NOT trigger source_changed_during_archive!
    def _mutate_live_metadata(*args, **kwargs):
        out = real_stream(*args, **kwargs)
        rec = json.loads((run_dir / "run.json").read_text())
        rec["archive_error"] = "live transition update"
        (run_dir / "run.json").write_text(json.dumps(rec), encoding="utf-8")
        return out

    monkeypatch.setattr(archive, "_stream_archive_to_fd", _mutate_live_metadata)
    res2 = archive.archive_run_dir(run_dir)
    assert res2["archive_status"] == "verified"


def test_quarantine_changed_source_and_crash_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root, _ = _write_mount_env(monkeypatch, tmp_path)
    run_dir, _ = _make_run_dir(data_root, "7" * 32, kind="pipe", with_processors=False)

    # Archive with cleanup_local=False first so we can test cleanup/quarantine mechanics directly.
    doc = archive.archive_run_dir(run_dir, cleanup_local=False)
    assert doc["archive_status"] == "verified"

    # Simulate modifying case/1/U after archive snapshot verification before quarantine unlink.
    snap = archive.snapshot_run_payloads(run_dir)
    u_entry = next(f for f in snap["files"] if f["rel_path"] == "1/U")
    (run_dir / "case" / "1" / "U").write_bytes(b"user-modified-after-archive")

    doc["archive_status"] = "cleaning"
    doc["cleanup_revision"] = doc["current_revision"]
    doc["cleanup_attempt_token"] = "tok123"
    doc["cleanup_plan"] = [u_entry]
    doc["cleanup_dirs"] = []
    doc["pending_quarantine"] = []
    archive.write_archive_record(run_dir, doc)

    recovered = archive.recover_archive_state(run_dir, retry_cleanup=True)
    assert recovered is not None
    assert recovered["cleanup_status"] == "source_changed_during_cleanup"
    assert (run_dir / "case" / "1" / "U").read_bytes() == b"user-modified-after-archive"

    # Crash between quarantine rename and unlink: recovery verifies & finishes deletion OR restores without clobber.
    run_dir2, payloads2 = _make_run_dir(data_root, "8" * 32, kind="pipe", with_processors=False)
    doc2 = archive.archive_run_dir(run_dir2, cleanup_local=False)
    snap2 = archive.snapshot_run_payloads(run_dir2)
    u2 = next(f for f in snap2["files"] if f["rel_path"] == "1/U")
    q_name = archive._quarantine_name_for("crash1", "case/1/U")
    os.rename(run_dir2 / "case" / "1" / "U", run_dir2 / q_name)
    # Place a NEW file at original path to verify non-clobbering if quarantined file were modified!
    doc2["archive_status"] = "cleaning"
    doc2["cleanup_revision"] = doc2["current_revision"]
    doc2["cleanup_attempt_token"] = "crash1"
    doc2["cleanup_plan"] = []
    doc2["cleanup_dirs"] = []
    doc2["pending_quarantine"] = [{**u2, "original_rel_path": "case/1/U", "quarantine_rel_path": q_name, "cleanup_attempt_token": "crash1"}]
    archive.write_archive_record(run_dir2, doc2)
    rec2 = archive.recover_archive_state(run_dir2, retry_cleanup=True)
    assert rec2 is not None
    assert not (run_dir2 / q_name).exists()  # matching verified file finished unlinking
    assert rec2["freed_local_bytes"] >= len(payloads2["case/1/U"])


def test_quarantine_recovery_no_clobber_new_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root, _ = _write_mount_env(monkeypatch, tmp_path)
    run_dir, _ = _make_run_dir(data_root, "9" * 32, kind="pipe", with_processors=False)
    doc = archive.archive_run_dir(run_dir, cleanup_local=False)
    snap = archive.snapshot_run_payloads(run_dir)
    u_entry = next(f for f in snap["files"] if f["rel_path"] == "1/U")
    q_name = archive._quarantine_name_for("crash2", "case/1/U")
    os.rename(run_dir / "case" / "1" / "U", run_dir / q_name)
    # Modify quarantined copy AND create a brand-new file at original path.
    (run_dir / q_name).write_bytes(b"modified-in-quarantine")
    (run_dir / "case" / "1" / "U").write_bytes(b"brand-new-replacement")
    doc["archive_status"] = "cleaning"
    doc["cleanup_revision"] = doc["current_revision"]
    doc["cleanup_attempt_token"] = "crash2"
    doc["cleanup_plan"] = []
    doc["cleanup_dirs"] = []
    doc["pending_quarantine"] = [{**u_entry, "original_rel_path": "case/1/U", "quarantine_rel_path": q_name, "cleanup_attempt_token": "crash2"}]
    archive.write_archive_record(run_dir, doc)
    rec = archive.recover_archive_state(run_dir, retry_cleanup=True)
    assert rec is not None
    assert rec["cleanup_status"] == "source_changed_during_cleanup"
    assert (run_dir / "case" / "1" / "U").read_bytes() == b"brand-new-replacement"
    assert (run_dir / q_name).read_bytes() == b"modified-in-quarantine"


def test_orphan_temp_cleanup_ownership_proof(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root, arch_root = _write_mount_env(monkeypatch, tmp_path)
    run_dir, _ = _make_run_dir(data_root, "e" * 32, kind="pipe", with_processors=False)
    with archive.open_archive_root(arch_root, data_root=data_root, allow_init=True) as opened:
        vol = opened.volume_identity

    rev_dir = arch_root / "runs" / "ws1" / "comp1" / ("e" * 32)
    rev_dir.mkdir(parents=True)

    # 1. Proven orphan temp -> deleted on recovery
    proven = rev_dir / "rev_0001.tokgood.tmp"
    proven.write_bytes(b"partial")
    st = os.stat(proven)
    archive.write_archive_record(run_dir, {
        "schema_version": 1,
        "run_id": "e" * 32,
        "archive_enabled": True,
        "archive_status": "archiving",
        "revisions": [],
        "current_revision": None,
        "pending_temp": {
            "temp_relative_path": f"runs/ws1/comp1/{'e' * 32}/rev_0001.tokgood.tmp",
            "attempt_token": "tokgood",
            "run_id": "e" * 32,
            "revision": 1,
            "volume_identity": vol,
            "temp_st_dev": st.st_dev,
            "temp_st_ino": st.st_ino,
        },
        "orphan_warnings": [],
    })
    rec = archive.recover_archive_state(run_dir)
    assert rec is not None and rec["archive_status"] == "interrupted"
    assert not proven.exists()
    assert (run_dir / "case" / "1" / "U").is_file()  # source preserved!

    # 2. Mismatched inode orphan temp -> PRESERVED and reported!
    unproven = rev_dir / "rev_0001.tokbad.tmp"
    unproven.write_bytes(b"keep-me")
    archive.write_archive_record(run_dir, {
        "schema_version": 1,
        "run_id": "e" * 32,
        "archive_enabled": True,
        "archive_status": "archiving",
        "revisions": [],
        "current_revision": None,
        "pending_temp": {
            "temp_relative_path": f"runs/ws1/comp1/{'e' * 32}/rev_0001.tokbad.tmp",
            "attempt_token": "tokbad",
            "run_id": "e" * 32,
            "revision": 1,
            "volume_identity": vol,
            "temp_st_dev": st.st_dev,
            "temp_st_ino": st.st_ino + 999999,
        },
        "orphan_warnings": [],
    })
    rec2 = archive.recover_archive_state(run_dir)
    assert rec2 is not None and rec2["archive_status"] == "interrupted"
    assert unproven.exists()
    assert rec2["orphan_warnings"]


def test_offline_threshold_rerun_parent_field_ref_and_restore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root, arch_root = _write_mount_env(monkeypatch, tmp_path)
    parent_id = "1" * 31 + "a"
    parent_dir, parent_payloads = _make_run_dir(
        data_root, parent_id, kind="light_history", with_field_npy=True, with_results=True
    )
    arch = archive.archive_run_dir(parent_dir)
    assert arch["archive_status"] == "verified"
    assert not (parent_dir / "field_g_w_m2.npy").exists()

    # Disconnect mount!
    _write_mount_env(monkeypatch, tmp_path, mount_present=False)

    # Parent read with include_field=True returns unavailable + archive_mount_unavailable, results stay readable.
    parent_read = case_runs.read_light_history_run("ws1", "comp1", parent_id, include_results=True, include_field=True)
    assert parent_read["results"] is not None
    assert parent_read["field_status"] == "unavailable"
    assert parent_read["code"] == "archive_mount_unavailable"

    # rerun_light_history_threshold succeeds offline from retained results.json!
    exp_adm = light_settings.admit_exposure_settings({"dark_threshold_w_m2": 75.0}, {"dark_threshold_w_m2": "user"})
    child = case_runs.rerun_light_history_threshold(
        "ws1", "comp1", parent_id, exp_adm, setup_digest="sha256:child1", source="user"
    )
    assert child["state"] == "finished"
    assert child["threshold_rerun_of"] == parent_id
    assert child["parent_field_archive_ref"]["parent_run_id"] == parent_id
    assert child["parent_field_archive_ref"]["archive_revision"] == 1
    assert not child.get("archive_verified_at")  # did not inherit mutable archive fields

    child_id = child["run_id"]
    child_offline = case_runs.read_light_history_run("ws1", "comp1", child_id, include_results=True, include_field=True)
    assert child_offline["field_status"] == "unavailable"
    assert child_offline["code"] == "archive_mount_unavailable"
    assert child_offline["results"] is not None

    # Reconnect mount -> child include_field=True AND child restore resolve parent's verified field_g_w_m2.npy!
    _write_mount_env(monkeypatch, tmp_path, mount_present=True)
    child_online = case_runs.read_light_history_run("ws1", "comp1", child_id, include_results=True, include_field=True)
    assert child_online["field_status"] == "available"
    assert child_online["field_g_w_m2"] == [10.0, 20.0, 30.0, 40.0]

    # Restore parent first (no conflict)
    parent_restore = archive.restore_run_archive(parent_dir)
    assert parent_restore["archive_status"] == "restored"
    assert (parent_dir / "field_g_w_m2.npy").read_bytes() == parent_payloads["field_g_w_m2.npy"]


def test_offline_child_restore_resolves_parent_and_enforces_conflicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root, _ = _write_mount_env(monkeypatch, tmp_path)
    parent_id = "2" * 31 + "a"
    parent_dir, parent_payloads = _make_run_dir(
        data_root, parent_id, kind="light_history", with_field_npy=True, with_results=True
    )
    assert archive.archive_run_dir(parent_dir)["archive_status"] == "verified"

    # Disconnect mount and create child threshold rerun while offline.
    _write_mount_env(monkeypatch, tmp_path, mount_present=False)
    exp_adm = light_settings.admit_exposure_settings({"dark_threshold_w_m2": 80.0}, {"dark_threshold_w_m2": "user"})
    child = case_runs.rerun_light_history_threshold(
        "ws1", "comp1", parent_id, exp_adm, setup_digest="sha256:child_restore", source="user"
    )
    child_id = child["run_id"]
    child_dir = parent_dir.parent / child_id
    assert not (child_dir / "field_g_w_m2.npy").exists()

    # Restoring offline child while unmounted -> typed 503 ArchiveMountUnavailableError.
    with pytest.raises(archive.ArchiveMountUnavailableError) as exc_off:
        archive.restore_run_archive(child_dir)
    assert exc_off.value.status == 503

    # Reconnect mount -> explicit revision request fails with 404.
    _write_mount_env(monkeypatch, tmp_path, mount_present=True)
    with pytest.raises(archive.ArchiveError) as exc_rev:
        archive.restore_run_archive(child_dir, revision=1)
    assert exc_rev.value.code == "archive_revision_not_found"

    # Conflicting local field_g_w_m2.npy is refused without clobbering.
    (child_dir / "field_g_w_m2.npy").write_bytes(b"conflicting-child-field")
    with pytest.raises(archive.ArchiveError) as exc_conf:
        archive.restore_run_archive(child_dir)
    assert exc_conf.value.code == "restore_target_conflict"
    assert (child_dir / "field_g_w_m2.npy").read_bytes() == b"conflicting-child-field"
    (child_dir / "field_g_w_m2.npy").unlink()

    # Clean offline child restore resolves and verifies parent's field_g_w_m2.npy!
    restored = archive.restore_run_archive(child_dir)
    assert restored["archive_status"] == "restored"
    assert restored["restored_revision"] is None
    assert restored["restored_parent_revision"] == 1
    assert restored["restored_items"] == ["field_g_w_m2.npy"]
    assert (child_dir / "field_g_w_m2.npy").read_bytes() == parent_payloads["field_g_w_m2.npy"]
    assert archive.read_archive_record(child_dir)["revisions"] == []


def test_pinned_root_reopen_temp_replacement_moved_parent_and_post_publish_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root, arch_root = _write_mount_env(monkeypatch, tmp_path)

    # 1. Temp file replaced before verification -> refused, replacement NOT unlinked, source preserved.
    run_dir1, payloads1 = _make_run_dir(data_root, "a1" * 16, kind="pipe", with_processors=False)
    real_stream = archive._stream_archive_to_fd
    replaced_path: list[Path] = []

    def _replace_temp_after_stream(tmp_fd, *args, **kwargs):
        out = real_stream(tmp_fd, *args, **kwargs)
        rev_dir = arch_root / "runs" / "ws1" / "comp1" / ("a1" * 16)
        tmps = list(rev_dir.glob("*.tmp"))
        assert len(tmps) == 1
        swapped = tmps[0].with_name("swap_src")
        swapped.write_bytes(tmps[0].read_bytes())
        os.replace(swapped, tmps[0])
        replaced_path.append(tmps[0])
        return out

    monkeypatch.setattr(archive, "_stream_archive_to_fd", _replace_temp_after_stream)
    res1 = archive.archive_run_dir(run_dir1)
    assert res1["archive_status"] == "failed"
    assert res1["archive_error_code"] == "archive_temp_replaced"
    assert (run_dir1 / "case" / "1" / "U").read_bytes() == payloads1["case/1/U"]
    assert replaced_path and replaced_path[0].exists()  # replacement preserved
    assert res1["pending_temp"] is not None  # kept for investigation
    monkeypatch.setattr(archive, "_stream_archive_to_fd", real_stream)

    # 2. Parent directory moved before publish -> refused, source preserved.
    run_dir2, payloads2 = _make_run_dir(data_root, "a2" * 16, kind="pipe", with_processors=False)
    real_verify = archive._read_and_verify_archive_fd

    def _move_parent_after_verify(*args, **kwargs):
        out = real_verify(*args, **kwargs)
        rev_dir = arch_root / "runs" / "ws1" / "comp1" / ("a2" * 16)
        moved = arch_root / "runs" / "ws1" / "comp1" / ("moved_" + "a2" * 16)
        os.rename(rev_dir, moved)
        return out

    monkeypatch.setattr(archive, "_read_and_verify_archive_fd", _move_parent_after_verify)
    res2 = archive.archive_run_dir(run_dir2)
    assert res2["archive_status"] == "failed"
    assert res2["archive_error_code"] == "archive_parent_moved"
    assert (run_dir2 / "case" / "1" / "U").read_bytes() == payloads2["case/1/U"]
    monkeypatch.setattr(archive, "_read_and_verify_archive_fd", real_verify)

    # 3. Post-publish verification fails -> NOT committed to archive.json, NO cleanup performed.
    run_dir3, payloads3 = _make_run_dir(data_root, "a3" * 16, kind="pipe", with_processors=False)

    def _fail_post_publish(*_args, **_kwargs):
        raise archive.ArchiveError("archive_corrupt", "published revision tampered")

    monkeypatch.setattr(archive, "_verify_published_revision", _fail_post_publish)
    res3 = archive.archive_run_dir(run_dir3)
    assert res3["archive_status"] == "failed"
    assert res3["archive_error_code"] == "archive_corrupt"
    assert res3["revisions"] == []
    assert res3["current_revision"] is None
    assert (run_dir3 / "case" / "1" / "U").read_bytes() == payloads3["case/1/U"]


def test_orphan_temp_preserved_without_both_dev_and_inode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root, arch_root = _write_mount_env(monkeypatch, tmp_path)
    run_dir, _ = _make_run_dir(data_root, "b1" * 16, kind="pipe", with_processors=False)
    with archive.open_archive_root(arch_root, data_root=data_root, allow_init=True) as opened:
        vol = opened.volume_identity
    rev_dir = arch_root / "runs" / "ws1" / "comp1" / ("b1" * 16)
    rev_dir.mkdir(parents=True)

    for idx, (rec_dev, rec_ino, bad_vol) in enumerate([
        (None, 12345, vol),
        (999, None, vol),
        (None, None, vol),
        (1, 2, None),
    ]):
        tmp_file = rev_dir / f"rev_0001.tok{idx}.tmp"
        tmp_file.write_bytes(b"preserve-unproven")
        st = os.stat(tmp_file)
        archive.write_archive_record(run_dir, {
            "schema_version": 1,
            "run_id": "b1" * 16,
            "archive_enabled": True,
            "archive_status": "archiving",
            "revisions": [],
            "current_revision": None,
            "pending_temp": {
                "temp_relative_path": f"runs/ws1/comp1/{'b1' * 16}/rev_0001.tok{idx}.tmp",
                "attempt_token": f"tok{idx}",
                "run_id": "b1" * 16,
                "revision": 1,
                "volume_identity": bad_vol,
                "temp_st_dev": st.st_dev if rec_dev is not None else None,
                "temp_st_ino": st.st_ino if rec_ino is not None else None,
            },
            "orphan_warnings": [],
        })
        rec = archive.recover_archive_state(run_dir)
        assert rec is not None and rec["archive_status"] == "interrupted"
        assert tmp_file.exists()
        assert rec["pending_temp"] is not None
        assert rec["orphan_warnings"]


def test_quarantine_validation_rejects_traversal_wrong_token_and_no_clobber(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root, _ = _write_mount_env(monkeypatch, tmp_path)
    run_dir, payloads = _make_run_dir(data_root, "c1" * 16, kind="pipe", with_processors=False)
    doc = archive.archive_run_dir(run_dir, cleanup_local=False)
    snap = archive.snapshot_run_payloads(run_dir)
    u_entry = next(f for f in snap["files"] if f["rel_path"] == "1/U")

    outside = run_dir.parent / "outside_victim.txt"
    outside.write_bytes(b"do-not-delete")

    # 1. Traversal, wrong token, wrong original hash all rejected untouched.
    bad_names = [
        "../outside_victim.txt",
        archive._quarantine_name_for("wrongtok", "case/1/U"),
        archive._quarantine_name_for("tokgood", "case/other/file"),
    ]
    for bad_q in bad_names:
        doc["archive_status"] = "cleaning"
        doc["cleanup_revision"] = doc["current_revision"]
        doc["cleanup_attempt_token"] = "tokgood"
        doc["cleanup_plan"] = []
        doc["cleanup_dirs"] = []
        doc["pending_quarantine"] = [{
            **u_entry,
            "original_rel_path": "case/1/U",
            "quarantine_rel_path": bad_q,
            "cleanup_attempt_token": "tokgood",
        }]
        archive.write_archive_record(run_dir, doc)
        rec = archive.recover_archive_state(run_dir, retry_cleanup=True)
        assert rec is not None and rec["cleanup_status"] == "source_changed_during_cleanup"
        assert outside.read_bytes() == b"do-not-delete"
        assert (run_dir / "case" / "1" / "U").read_bytes() == payloads["case/1/U"]

    # 2. Existing file at quarantine destination is NOT clobbered on cleanup move.
    q_target = archive._quarantine_name_for("noclob", "case/1/U")
    (run_dir / q_target).write_bytes(b"existing-quarantine-content")
    doc["archive_status"] = "cleaning"
    doc["cleanup_revision"] = doc["current_revision"]
    doc["cleanup_attempt_token"] = "noclob"
    doc["cleanup_plan"] = [u_entry]
    doc["cleanup_dirs"] = []
    doc["pending_quarantine"] = []
    archive.write_archive_record(run_dir, doc)
    rec2 = archive.recover_archive_state(run_dir, retry_cleanup=True)
    assert rec2 is not None and rec2["cleanup_status"] == "source_changed_during_cleanup"
    assert (run_dir / q_target).read_bytes() == b"existing-quarantine-content"
    assert (run_dir / "case" / "1" / "U").read_bytes() == payloads["case/1/U"]


def test_explicit_repost_work_case_subdir_archived_and_persisted_for_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root, arch_root = _write_mount_env(monkeypatch, tmp_path)
    run_id = "d1" * 16
    run_dir, _ = _make_run_dir(data_root, run_id, kind="generic_flow", with_processors=False)
    work_subdir = ".repost_work.deadbeef01"
    other_scratch = ".repost_work.unrelated99"
    os.rename(run_dir / "case", run_dir / work_subdir)
    (run_dir / other_scratch).mkdir()
    (run_dir / other_scratch / "ignore.txt").write_bytes(b"scratch-only")

    # Archive without cleanup first to inspect archive contents and snapshot inclusion.
    doc = archive.archive_run_dir(run_dir, case_subdir=work_subdir, cleanup_local=False)
    assert doc["archive_status"] == "verified"
    rev_path = arch_root / doc["revisions"][0]["rel_path"]
    with tarfile.open(rev_path, "r:gz") as tar:
        names = set(tar.getnames())
    assert "payload/case/1/U" in names
    assert f"payload/root/{other_scratch}/ignore.txt" not in names

    # Now persist cleanup state with cleanup_case_subdir and simulate interrupted cleanup recovery.
    snap = archive.snapshot_run_payloads(run_dir, case_subdir=work_subdir)
    u_entry = next(f for f in snap["files"] if f["category"] == "case" and f["rel_path"] == "1/U")
    doc["archive_status"] = "cleaning"
    doc["cleanup_revision"] = doc["current_revision"]
    doc["cleanup_case_subdir"] = work_subdir
    doc["cleanup_attempt_token"] = "repoclean1"
    doc["cleanup_plan"] = [u_entry]
    doc["cleanup_dirs"] = ["1"]
    doc["pending_quarantine"] = []
    archive.write_archive_record(run_dir, doc)

    recovered = archive.recover_archive_state(run_dir, retry_cleanup=True)
    assert recovered is not None
    assert recovered["cleanup_status"] == "completed"
    assert not (run_dir / work_subdir / "1" / "U").exists()
    assert (run_dir / other_scratch / "ignore.txt").read_bytes() == b"scratch-only"


def test_interrupted_cleanup_checks_verified_manifest_no_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root, _ = _write_mount_env(monkeypatch, tmp_path)
    run_dir, _ = _make_run_dir(data_root, "e1" * 16, kind="pipe", with_processors=False)
    doc = archive.archive_run_dir(run_dir, cleanup_local=False)

    # Create an unarchived file and forge cleanup_plan + pending_quarantine entries pointing to it.
    unarchived = run_dir / "case" / "1" / "unarchived_keep.txt"
    unarchived.write_bytes(b"never-delete-unarchived")
    ust = os.stat(unarchived)
    forged_entry = {
        "rel_path": "1/unarchived_keep.txt",
        "category": "case",
        "original_rel_path": "case/1/unarchived_keep.txt",
        "st_dev": ust.st_dev,
        "st_ino": ust.st_ino,
        "st_size": ust.st_size,
        "st_blocks": getattr(ust, "st_blocks", 0),
        "allocated_bytes": getattr(ust, "st_blocks", 0) * 512,
        "sha256": _sha(b"never-delete-unarchived"),
    }
    doc["archive_status"] = "cleaning"
    doc["cleanup_revision"] = doc["current_revision"]
    doc["cleanup_attempt_token"] = "manifestchk1"
    doc["cleanup_plan"] = [forged_entry]
    doc["cleanup_dirs"] = []
    doc["pending_quarantine"] = []
    archive.write_archive_record(run_dir, doc)
    rec = archive.recover_archive_state(run_dir, retry_cleanup=True)
    assert rec is not None and rec["cleanup_status"] == "source_changed_during_cleanup"
    assert unarchived.read_bytes() == b"never-delete-unarchived"

    # Also test a forged pending_quarantine entry (not in manifest) -> restored, never unlinked!
    q_name = archive._quarantine_name_for("manifestchk2", "case/1/unarchived_keep.txt")
    os.rename(unarchived, run_dir / q_name)
    doc["archive_status"] = "cleaning"
    doc["cleanup_attempt_token"] = "manifestchk2"
    doc["cleanup_plan"] = []
    doc["pending_quarantine"] = [{**forged_entry, "quarantine_rel_path": q_name, "cleanup_attempt_token": "manifestchk2"}]
    archive.write_archive_record(run_dir, doc)
    rec2 = archive.recover_archive_state(run_dir, retry_cleanup=True)
    assert rec2 is not None and rec2["cleanup_status"] == "source_changed_during_cleanup"
    assert unarchived.read_bytes() == b"never-delete-unarchived"
    assert not (run_dir / q_name).exists()

    # Direct call without verified manifest fails closed.
    with pytest.raises(archive.ArchiveError):
        archive._execute_cleanup_unlocked(run_dir, doc, verified_manifest_members=None)


def test_crash_before_rename_leaving_original_is_recovered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root, _ = _write_mount_env(monkeypatch, tmp_path)

    # 1. Crash after recording pending_quarantine BEFORE rename; original untouched -> cleaned up!
    run_dir1, payloads1 = _make_run_dir(data_root, "f1" * 16, kind="pipe", with_processors=False)
    doc1 = archive.archive_run_dir(run_dir1, cleanup_local=False)
    snap1 = archive.snapshot_run_payloads(run_dir1)
    u1 = next(f for f in snap1["files"] if f["rel_path"] == "1/U")
    q1 = archive._quarantine_name_for("pre_rename1", "case/1/U")
    doc1["archive_status"] = "cleaning"
    doc1["cleanup_revision"] = doc1["current_revision"]
    doc1["cleanup_attempt_token"] = "pre_rename1"
    doc1["cleanup_plan"] = []
    doc1["cleanup_dirs"] = ["1"]
    doc1["pending_quarantine"] = [{**u1, "original_rel_path": "case/1/U", "quarantine_rel_path": q1, "cleanup_attempt_token": "pre_rename1"}]
    archive.write_archive_record(run_dir1, doc1)
    rec1 = archive.recover_archive_state(run_dir1, retry_cleanup=True)
    assert rec1 is not None and rec1["cleanup_status"] == "completed"
    assert not (run_dir1 / "case" / "1" / "U").exists()
    assert rec1["freed_local_bytes"] >= len(payloads1["case/1/U"])

    # 2. Same crash before rename, except original was modified -> preserved with source_changed_during_cleanup!
    run_dir2, _ = _make_run_dir(data_root, "f2" * 16, kind="pipe", with_processors=False)
    doc2 = archive.archive_run_dir(run_dir2, cleanup_local=False)
    snap2 = archive.snapshot_run_payloads(run_dir2)
    u2 = next(f for f in snap2["files"] if f["rel_path"] == "1/U")
    (run_dir2 / "case" / "1" / "U").write_bytes(b"modified-before-recovery")
    q2 = archive._quarantine_name_for("pre_rename2", "case/1/U")
    doc2["archive_status"] = "cleaning"
    doc2["cleanup_revision"] = doc2["current_revision"]
    doc2["cleanup_attempt_token"] = "pre_rename2"
    doc2["cleanup_plan"] = []
    doc2["cleanup_dirs"] = ["1"]
    doc2["pending_quarantine"] = [{**u2, "original_rel_path": "case/1/U", "quarantine_rel_path": q2, "cleanup_attempt_token": "pre_rename2"}]
    archive.write_archive_record(run_dir2, doc2)
    rec2 = archive.recover_archive_state(run_dir2, retry_cleanup=True)
    assert rec2 is not None and rec2["cleanup_status"] == "source_changed_during_cleanup"
    assert (run_dir2 / "case" / "1" / "U").read_bytes() == b"modified-before-recovery"


def test_volatile_and_missing_mount_fallback_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Volatile mounts refused (tmpfs, ramfs, devtmpfs, shm)
    for fs_type in ("tmpfs", "ramfs", "devtmpfs", "shm"):
        data_root, arch_root = _write_mount_env(monkeypatch, tmp_path / fs_type, archive_fs_type=fs_type)
        with pytest.raises(archive.ArchiveMountUnavailableError, match="volatile|pseudo"):
            archive.open_archive_root(arch_root, data_root=data_root, allow_init=True)

    # 2. Missing dedicated mount falling back to root "/" refused
    data_root, arch_root = _write_mount_env(monkeypatch, tmp_path / "rootfb", mount_present=False)
    root_only = archive.parse_mountinfo(
        f"1 0 8:1 / / rw - ext4 /dev/sda1 rw\n"
        f"10 1 8:2 / {os.path.normpath(str(data_root))} rw - ext4 /dev/sda2 rw\n"
    )
    monkeypatch.setattr(archive, "read_mountinfo", lambda *_a, **_kw: root_only)
    with pytest.raises(archive.ArchiveMountUnavailableError, match="root filesystem"):
        archive.open_archive_root(arch_root, data_root=data_root, allow_init=True)

    # 3. Missing data_root mountinfo entry refused instead of silently skipped
    data_root3, arch_root3 = _write_mount_env(monkeypatch, tmp_path / "nodatami")
    arch_only = archive.parse_mountinfo(
        f"20 1 8:16 / {os.path.normpath(str(arch_root3))} rw - ext4 /dev/sdb1 rw\n"
    )
    monkeypatch.setattr(archive, "read_mountinfo", lambda *_a, **_kw: arch_only)
    with pytest.raises(archive.ArchiveMountUnavailableError, match="data_root"):
        archive.open_archive_root(arch_root3, data_root=data_root3, allow_init=True)

    # 4. Missing JARVISOS_HOST_DISK_PATH mountinfo entry refused instead of silently skipped
    data_root4, arch_root4 = _write_mount_env(monkeypatch, tmp_path / "nohostmi", host_dev=222)
    no_host = archive.parse_mountinfo(
        f"10 1 8:1 / {os.path.normpath(str(data_root4))} rw - ext4 /dev/sda2 rw\n"
        f"20 1 8:16 / {os.path.normpath(str(arch_root4))} rw - ext4 /dev/sdb1 rw\n"
    )
    monkeypatch.setattr(archive, "read_mountinfo", lambda *_a, **_kw: no_host)
    with pytest.raises(archive.ArchiveMountUnavailableError, match="JARVISOS_HOST_DISK_PATH"):
        archive.open_archive_root(arch_root4, data_root=data_root4, allow_init=True)


def test_fsync_called_for_new_directory_parents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fsync_fds: list[int] = []
    real_fsync = archive._fsync_fd

    def _track_fsync(fd: int) -> None:
        fsync_fds.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(archive, "_fsync_fd", _track_fsync)
    base = tmp_path / "base"
    base.mkdir()
    base_fd = archive._open_dir_nofollow(base)
    try:
        sub_fd = archive._open_subdir_nofollow(base_fd, "a/b/c", create=True)
        os.close(sub_fd)
    finally:
        os.close(base_fd)
    # One parent fsync per newly created directory segment: a, b, c.
    assert len(fsync_fds) >= 3

    fsync_fds.clear()
    nested = tmp_path / "stage" / "inner"
    nfd = archive._mkdir_parents_nofollow_fsync(nested)
    os.close(nfd)
    assert len(fsync_fds) >= 2


def test_restore_refuses_non_empty_case_and_conflicting_root_payload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root, _ = _write_mount_env(monkeypatch, tmp_path)
    run_dir, _ = _make_run_dir(data_root, "f" * 32, kind="light_history", with_field_npy=True, with_results=True)
    archive.archive_run_dir(run_dir)

    live_run_before = (run_dir / "run.json").read_text(encoding="utf-8")
    live_arch_before = (run_dir / "archive.json").read_text(encoding="utf-8")

    # 1. Non-empty case/
    (run_dir / "case").mkdir(parents=True)
    (run_dir / "case" / "existing.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(archive.ArchiveError) as exc1:
        archive.restore_run_archive(run_dir)
    assert exc1.value.code == "restore_target_not_empty"
    assert (run_dir / "run.json").read_text(encoding="utf-8") == live_run_before
    assert (run_dir / "archive.json").read_text(encoding="utf-8") == live_arch_before
    (run_dir / "case" / "existing.txt").unlink()
    (run_dir / "case").rmdir()

    # 2. Conflicting root payload (field_g_w_m2.npy)
    (run_dir / "field_g_w_m2.npy").write_bytes(b"different-local-field")
    with pytest.raises(archive.ArchiveError) as exc2:
        archive.restore_run_archive(run_dir)
    assert exc2.value.code == "restore_target_conflict"
    assert (run_dir / "field_g_w_m2.npy").read_bytes() == b"different-local-field"


def test_reconcile_run_json_and_recover_skips_non_run_re(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root, _ = _write_mount_env(monkeypatch, tmp_path)
    run_dir, _ = _make_run_dir(data_root, "0" * 32, kind="pipe", with_processors=False)
    # Create a non-RUN_RE directory that recover_interrupted must skip.
    bogus = run_dir.parent / "not_a_run_id"
    bogus.mkdir()
    (bogus / "run.json").write_text('{"run_id":"not_a_run_id","state":"running"}', encoding="utf-8")

    archive.archive_run_dir(run_dir)
    # Simulate crash leaving stale run.json behind committed archive.json.
    stale = json.loads((run_dir / "run.json").read_text())
    stale["archive_status"] = "archiving"
    (run_dir / "run.json").write_text(json.dumps(stale), encoding="utf-8")

    case_runs.recover_interrupted()
    reconciled = json.loads((run_dir / "run.json").read_text())
    assert reconciled["archive_status"] == "verified"
    assert reconciled["state"] == "finished"
    assert json.loads((bogus / "run.json").read_text())["state"] == "running"


def test_repostprocess_creates_immutable_second_revision_and_keeps_prior_valid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root, arch_root = _write_mount_env(monkeypatch, tmp_path)
    run_id = "c" * 31 + "1"
    run_dir, _ = _make_run_dir(data_root, run_id, kind="generic_flow", with_processors=False)
    rec = json.loads((run_dir / "run.json").read_text())
    rec.update({
        "solver_mode": "simpleFoam",
        "final_time": "1",
        "patches": {"inlet": "inlet", "outlet": "outlet", "enclosure_wall": "walls"},
        "settings": {"values": {"solver_mode": "simpleFoam", "simulationType": "laminar"}, "sources": {}},
        "setup_digest": "sha256:s1",
        "postprocess_export_valid": True,
        "postprocess_setup_digest": "sha256:p1",
    })
    (run_dir / "run.json").write_text(json.dumps(rec), encoding="utf-8")

    arch1 = archive.archive_run_dir(run_dir, postprocess_export_valid=True, postprocess_setup_digest="sha256:p1")
    rev1_path = arch_root / arch1["revisions"][0]["rel_path"]
    rev1_bytes = rev1_path.read_bytes()

    post_adm = admit_generic_flow_postprocess_settings({}, {})

    # 1. Succeeding repostprocess publishes immutable rev 2 without altering rev 1.
    monkeypatch.setattr(
        case_runs,
        "repostprocess_generic_flow",
        lambda *_a, **kw: (
            (kw["case_dir"] / "postProcess3d-ok.log").write_text("ok", encoding="utf-8"),
            {
                "status": "finished",
                "postprocess_settings": {"values": {}, "sources": {}},
                "postprocess_setup_digest": "sha256:p2",
                "tool_versions": {"openfoam_postprocess": "v2412"},
                "tool_runs": [{"tool": "openfoam_postprocess", "log": "postProcess3d-ok.log", "returncode": 0}],
            },
        )[1],
    )
    updated = case_runs.repostprocess_generic_flow_run("ws1", "comp1", run_id, post_adm)
    assert updated["archive_revision"] == 2
    assert updated["archive_last_valid_export_revision"] == 2
    assert rev1_path.read_bytes() == rev1_bytes

    # 2. Failing repostprocess after before_run invalidation keeps rev 2 addressable as last valid export.
    def _fail_after_invalidation(*_a, **kw):
        kw["before_run"]()
        (kw["case_dir"] / "postProcess3d-fail.log").write_text("boom", encoding="utf-8")
        return {
            "status": "refused",
            "reason": "boom",
            "tool_versions": {},
            "tool_runs": [{"tool": "openfoam_postprocess", "log": "postProcess3d-fail.log", "returncode": 1}],
        }

    monkeypatch.setattr(case_runs, "repostprocess_generic_flow", _fail_after_invalidation)
    with pytest.raises(case_runs.CaseRunError):
        case_runs.repostprocess_generic_flow_run("ws1", "comp1", run_id, post_adm)
    after_fail = json.loads((run_dir / "run.json").read_text())
    assert after_fail["archive_last_valid_export_revision"] == 2


def test_cross_process_flock_contention(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    lockfile = run_dir / archive.RUN_LOCK_FILENAME
    ready = tmp_path / "ready"

    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import fcntl, pathlib, time;"
                f"fd = open({str(lockfile)!r}, 'a+');"
                "fcntl.flock(fd, fcntl.LOCK_EX);"
                f"pathlib.Path({str(ready)!r}).write_text('locked');"
                "time.sleep(0.4);"
                "fcntl.flock(fd, fcntl.LOCK_UN);"
                "fd.close()"
            ),
        ]
    )
    try:
        deadline = time.monotonic() + 5
        while not ready.exists():
            assert time.monotonic() < deadline
            time.sleep(0.02)
        t0 = time.monotonic()
        with archive._run_flock(run_dir):
            elapsed = time.monotonic() - t0
        assert elapsed >= 0.25
    finally:
        proc.wait(timeout=5)
    assert fcntl.LOCK_EX  # explicit module sanity


def test_lock_order_no_deadlock_recover_vs_readers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root, _ = _write_mount_env(monkeypatch, tmp_path)
    run_id = "d" * 31 + "2"
    run_dir, _ = _make_run_dir(data_root, run_id, kind="generic_flow", with_processors=False)
    archive.archive_run_dir(run_dir)
    errors: list[Exception] = []

    def _run_recover() -> None:
        try:
            for _ in range(10):
                case_runs.recover_interrupted()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def _run_reader() -> None:
        try:
            for _ in range(10):
                case_runs.read_generic_flow_run_fields_3d("ws1", "comp1", run_id)
                case_runs.request_stop("ws1", "comp1", run_id)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    t1 = threading.Thread(target=_run_recover)
    t2 = threading.Thread(target=_run_reader)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert not t1.is_alive() and not t2.is_alive()
    assert not errors


def test_upstream_verified_archive_reads_and_offline_503(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root, _ = _write_mount_env(monkeypatch, tmp_path)
    mesh_id = "a" * 31 + "9"
    mesh_dir, _ = _make_run_dir(data_root, mesh_id, kind="mesh", with_processors=False)
    poly_sha = {name: _sha((mesh_dir / "case" / "constant" / "polyMesh" / name).read_bytes()) for name in POLYMESH_FILES}
    # Move polyMesh to 2/polyMesh to match verify_checked_mesh layout.
    (mesh_dir / "case" / "2").mkdir(parents=True)
    os.rename(mesh_dir / "case" / "constant" / "polyMesh", mesh_dir / "case" / "2" / "polyMesh")
    archive.archive_run_dir(mesh_dir)
    assert not (mesh_dir / "case").exists()

    setup = {
        "mapping": {
            "candidate_digest": "d",
            "enclosure_id": "enc",
            "solid_id": None,
            "solid_wall": None,
            "inlet": {"name": "inlet", "faces": ["f1"]},
            "outlet": {"name": "outlet", "faces": ["f2"]},
            "enclosure_wall": {"name": "walls", "faces": ["f3"]},
        }
    }
    setup_digest = "sha256:" + _sha(json.dumps(setup, sort_keys=True, separators=(",", ":")).encode())
    mesh_rec = {
        "kind": "mesh", "state": "finished", "run_id": mesh_id, "component_id": "comp1",
        "candidate_digest": "d", "setup_digest": "s", "setup_file_digest": setup_digest,
        "mesh": {"status": "meshed", "polymesh_sha256": poly_sha},
    }

    # Disconnect mount -> verify_checked_mesh raises typed ArchiveMountUnavailableError (503).
    _write_mount_env(monkeypatch, tmp_path, mount_present=False)
    with pytest.raises(archive.ArchiveMountUnavailableError) as exc_mesh:
        generic_flow_execution.verify_checked_mesh(
            mesh_rec, setup, mesh_dir / "case", current_candidate_digest="d", current_mesh_setup_digest="s"
        )
    assert exc_mesh.value.status == 503
    assert exc_mesh.value.code == "archive_mount_unavailable"


def test_e2e_harnesses_stopping_polling_and_preservation(tmp_path: Path) -> None:
    def _load(name: str):
        spec = importlib.util.spec_from_file_location(name, _REPO_ROOT / "e2e" / f"{name}.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod

    pipe_mod = _load("generic_cfd_single_pipe_validation")
    deen_mod = _load("euler_deen_validation")
    light_mod = _load("light_history_validation")

    assert pipe_mod._is_run_settled({"state": "stopping", "archive_status": "disabled"}) is False
    assert pipe_mod._is_run_settled({"state": "finished", "archive_status": "archiving"}) is False
    assert pipe_mod._is_run_settled({"state": "finished", "archive_status": "cleaning"}) is False
    assert pipe_mod._is_run_settled({"state": "finished", "archive_status": "verified"}) is True
    assert deen_mod.is_run_settled({"state": "stopping"}) is False
    assert deen_mod.is_run_settled({"state": "finished", "archive_status": "pending"}) is False
    assert deen_mod.is_run_settled({"state": "finished", "archive_status": "verified"}) is True

    # _fresh refuses non-empty directory and symlinks instead of blind rmtree!
    non_empty = tmp_path / "non_empty"
    non_empty.mkdir()
    (non_empty / "keep.txt").write_text("do-not-delete", encoding="utf-8")
    with pytest.raises(light_mod.HarnessError):
        light_mod._fresh(non_empty)
    assert (non_empty / "keep.txt").is_file()

    # Source check: light_history_validation calls archive_run_dir and passes data_root to read_host.
    light_src = (_REPO_ROOT / "e2e" / "light_history_validation.py").read_text(encoding="utf-8")
    assert "archive_run_dir" in light_src
    assert "read_host(data_root)" in light_src
    assert "tempfile.mkdtemp" not in light_src.split("def main")[0]


def test_light_history_shared_case_disk_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen_disk_paths: list[Path] = []

    def _fake_run_tool(tool_id, args, cwd, timeout, registry_path=None, *, cancel=None, on_stdout=None, limits=None):
        if limits is not None:
            seen_disk_paths.append(limits.disk_path)
        out = cwd / "postProcessing" / "sets" / "tracks" / "1"
        out.mkdir(parents=True, exist_ok=True)
        (out / "track0.vtp").write_text("", encoding="utf-8")
        return ToolRunResult(0, "Tracks:0\nEnd\n", "")

    monkeypatch.setattr(light_execution, "resolve_tool", lambda *_: {"version_pin": "v2412"})
    monkeypatch.setattr(light_execution, "run_tool", _fake_run_tool)

    case_root = tmp_path / "case"
    case_root.mkdir()
    readings = read_host(tmp_path)
    adm = admit_mesh_limits(
        {"wall_seconds": 60.0, "memory_bytes": 512 * 1024 * 1024},
        {"wall_seconds": "user", "memory_bytes": "user"},
        readings,
    )
    polymesh = {name: b"dummy" for name in POLYMESH_FILES}
    mesh = {
        "points": np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], dtype=float),
        "faces": [np.array([0, 1, 2, 3]), np.array([4, 5, 6, 7]), np.array([0, 1, 5, 4])],
        "owner": np.array([0, 0, 0]),
        "neighbour": np.array([], dtype=int),
        "patches": {"inlet": (0, 1), "outlet": (1, 1), "walls": (2, 1)},
    }
    light_adm = light_settings.admit_light_settings(
        {"window_patches": ["inlet"], "beams": [{"direction": [1, 0, 0], "flux_w_m2": 100.0}, {"direction": [0, 1, 0], "flux_w_m2": 50.0}], "absorption_coefficient_1_m": 1.0},
        {"window_patches": "user", "beams": "user", "absorption_coefficient_1_m": "user"},
        {"inlet": "inlet", "outlet": "outlet", "enclosure_wall": "walls"},
    )
    light_execution.execute_light(
        light_adm, track_points=[], mesh=mesh, polymesh=polymesh,
        case_dir=case_root / "light", limits=adm, disk_root=case_root,
    )
    # Even if parsing fails after the first beam, the disk_path passed must be shared case_root!
    assert seen_disk_paths
    assert all(p == case_root.resolve() for p in seen_disk_paths)
