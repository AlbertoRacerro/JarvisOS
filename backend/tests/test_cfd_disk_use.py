"""2026-12-29: finished runs kept every result twice until the drive under the virtual disk was full and everything stopped."""

from collections import namedtuple
from pathlib import Path

import pytest

from app.modules.bluecad.cfd_pipe import mesh_limits
from app.modules.bluecad.cfd_pipe.solver_execution import drop_processor_copies

GB = 10**9


def _case(root: Path, times: list[str], joined: list[str]) -> Path:
    for part in ("processor0", "processor1"):
        for time in ["constant", *times]:
            (root / part / time).mkdir(parents=True)
    for time in ["constant", "system", *joined]:
        (root / time).mkdir()
    return root


def test_the_parts_go_once_every_time_is_put_together(tmp_path: Path) -> None:
    case = tmp_path / "case"
    drop_processor_copies(_case(case, ["0", "0.5", "1"], ["0", "0.5", "1"]))
    assert sorted(path.name for path in case.iterdir()) == ["0", "0.5", "1", "constant", "system"]


def test_a_time_only_the_parts_have_is_never_lost(tmp_path: Path) -> None:
    case = tmp_path / "case"
    drop_processor_copies(_case(case, ["0", "0.5", "1"], ["0", "1"]))
    assert (case / "processor1" / "0.5").is_dir()


def test_free_space_is_that_of_the_drive_under_a_virtual_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    usage = namedtuple("usage", "total used free")
    drives = {tmp_path: usage(1000 * GB, 600 * GB, 400 * GB), Path("/host"): usage(900 * GB, 890 * GB, 10 * GB)}
    monkeypatch.setattr(mesh_limits.shutil, "disk_usage", drives.__getitem__)
    assert mesh_limits.read_host(tmp_path).disk_free_bytes == 400 * GB
    monkeypatch.setenv("JARVISOS_HOST_DISK_PATH", "/host")
    readings = mesh_limits.read_host(tmp_path)
    assert readings.disk_free_bytes == 10 * GB and "/host" in readings.disk_source
