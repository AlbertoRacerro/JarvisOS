"""Application limits of one checked mesh run (spec 478, typed contract and limits).

Five limits protect the host: cells, wall time, memory, disk and output per tool. They
are shared settings, editable by the user and the AI with the same bounds and with
their source recorded. Memory and disk are further capped by ceilings read from the
current host at admission; a value above its ceiling refuses the launch and is never
lowered silently. ``run_limits`` turns an admission into the registry's ``RunLimits``.
"""

from __future__ import annotations

import math
import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.modules.bluecad.registry import RunLimits

MIB = 1024 * 1024
GIB = 1024 * MIB
SOURCES = {"default", "local_model", "chat", "user"}
# Per-cell memory coefficient from the measured flange scaling (about 2.1 kB per final cell), with headroom.
_ESTIMATE_BYTES_PER_CELL = 2500
_ESTIMATE_BASE_BYTES = 128 * MIB


@dataclass(frozen=True)
class LimitField:
    default: int | float
    minimum: int | float
    maximum: int | float | None  # None: bounded above by the host ceiling
    unit: str
    integer: bool


LIMIT_FIELDS: dict[str, LimitField] = {
    "cell_limit": LimitField(2_000_000, 1, 50_000_000, "cells", True),
    "wall_seconds": LimitField(3600.0, 10.0, 43_200.0, "s", False),
    "memory_bytes": LimitField(6 * GIB, 256 * MIB, None, "bytes", True),
    "disk_bytes": LimitField(2 * GIB, 64 * MIB, None, "bytes", True),
    "output_bytes": LimitField(8 * MIB, 1 * MIB, 256 * MIB, "bytes", True),
}


class MeshLimitError(ValueError):
    """A limit value or ceiling that refuses the launch; ``field`` names the setting."""

    def __init__(self, code: str, field: str, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(f"{code}: {field}: {message}")
        self.code = code
        self.field = field
        self.detail = detail or {}


@dataclass(frozen=True)
class HostReadings:
    available_memory_bytes: int
    disk_free_bytes: int
    disk_total_bytes: int
    read_at: str
    memory_source: str
    disk_source: str


@dataclass(frozen=True)
class MeshLimitAdmission:
    values: dict[str, int | float]
    sources: dict[str, str]
    ceilings: dict[str, Any]
    warnings: tuple[str, ...]


def read_host(data_root: Path, meminfo: Path = Path("/proc/meminfo")) -> HostReadings:
    """Read available memory and free disk on the data-root filesystem now."""
    available = None
    for line in meminfo.read_text(encoding="utf-8").splitlines():
        if line.startswith("MemAvailable:"):
            available = int(line.split()[1]) * 1024
    if available is None:
        raise MeshLimitError("HOST_READING_UNAVAILABLE", "memory_bytes", f"MemAvailable missing from {meminfo}")
    # A virtual disk (WSL) says it is free while the drive that holds it is full: the scarcer of the two counts.
    disks = {"disk usage of the data-root filesystem": data_root}
    if host := os.environ.get("JARVISOS_HOST_DISK_PATH"):
        disks[f"disk usage of {host}, which holds the data-root filesystem"] = Path(host)
    usages = {source: shutil.disk_usage(path) for source, path in disks.items()}
    source = min(usages, key=lambda name: usages[name].free - usages[name].total // 10)
    return HostReadings(available, usages[source].free, usages[source].total, datetime.now(UTC).isoformat(),
                        f"{meminfo} MemAvailable", source)


def host_ceilings(readings: HostReadings, admitted_memory_bytes: int = 0) -> dict[str, Any]:
    """Memory: half of available minus runs already admitted. Disk: free minus 10% of total."""
    return {
        "memory_bytes": readings.available_memory_bytes // 2 - admitted_memory_bytes,
        "disk_bytes": readings.disk_free_bytes - readings.disk_total_bytes // 10,
        "admitted_memory_bytes": admitted_memory_bytes,
        "read_at": readings.read_at,
        "memory_source": readings.memory_source,
        "disk_source": readings.disk_source,
    }


def _finite(value: int | float) -> bool:
    try:
        return math.isfinite(value)
    except OverflowError:  # an int too large for a float
        return False


def _checked(name: str, value: Any, spec: LimitField, ceiling: int | None) -> int | float:
    if spec.integer:
        if isinstance(value, bool) or not isinstance(value, int):
            raise MeshLimitError("LIMIT_NOT_INTEGER", name, f"must be an integer number of {spec.unit}", {"value": value})
    elif isinstance(value, bool) or not isinstance(value, int | float) or not _finite(value):
        raise MeshLimitError("LIMIT_NOT_FINITE", name, f"must be a finite number of {spec.unit}", {"value": value})
    maximum = spec.maximum if spec.maximum is not None else ceiling
    if value < spec.minimum or (maximum is not None and value > maximum):
        code = "LIMIT_ABOVE_HOST_CEILING" if spec.maximum is None and value >= spec.minimum else "LIMIT_OUT_OF_BOUNDS"
        raise MeshLimitError(code, name, f"must be between {spec.minimum} and {maximum} {spec.unit}",
                             {"value": value, "minimum": spec.minimum, "maximum": maximum})
    return value if spec.integer else float(value)


def admit_mesh_limits(
    values: Mapping[str, Any] | None,
    sources: Mapping[str, str] | None,
    readings: HostReadings,
    admitted_memory_bytes: int = 0,
) -> MeshLimitAdmission:
    """Validate the five limits against their bounds and the current host ceilings.

    Unset fields take their default with source ``default``; a set field must name its
    source (user, chat or local model). Any invalid value refuses the whole admission.
    """
    values = dict(values or {})
    sources = dict(sources or {})
    unknown = sorted((set(values) | set(sources)) - set(LIMIT_FIELDS))
    if unknown:
        raise MeshLimitError("LIMIT_UNKNOWN", unknown[0], "is not a mesh run limit")
    ceilings = host_ceilings(readings, admitted_memory_bytes)
    admitted: dict[str, int | float] = {}
    origin: dict[str, str] = {}
    for name, spec in LIMIT_FIELDS.items():
        source = sources.get(name, "default" if name not in values else None)
        if source not in SOURCES or (source == "default") != (name not in values):
            raise MeshLimitError("LIMIT_SOURCE_INVALID", name, "a set value needs its source: user, chat or local_model",
                                 {"source": source})
        admitted[name] = _checked(name, values.get(name, spec.default), spec, ceilings.get(name))
        origin[name] = source
    warnings = []
    estimate = admitted["cell_limit"] * _ESTIMATE_BYTES_PER_CELL + _ESTIMATE_BASE_BYTES
    if estimate > admitted["memory_bytes"]:
        warnings.append(
            f"A mesh at the cell limit may need about {estimate} bytes of memory, above the memory limit of "
            f"{admitted['memory_bytes']} bytes; the run stops at the memory limit if it gets there."
        )
    return MeshLimitAdmission(admitted, origin, ceilings, tuple(warnings))


def pre_launch_cell_refusals(admission: MeshLimitAdmission, background_cells: int, max_global_cells: int) -> list[str]:
    """Cells are checked before launch and after checkMesh only; in flight snappy is bounded by memory, disk and wall."""
    limit = admission.values["cell_limit"]
    refusals = []
    if background_cells > limit:
        refusals.append(f"The background mesh has {background_cells} cells, above the cell limit of {limit}.")
    if max_global_cells > limit:
        refusals.append(f"maxGlobalCells is {max_global_cells}, above the cell limit of {limit}.")
    return refusals


def run_limits(admission: MeshLimitAdmission, case_dir: Path, remaining_wall_seconds: float) -> RunLimits:
    """Limits for the next tool of the run; wall time is counted from the first tool start."""
    values = admission.values
    return RunLimits(
        wall_seconds=min(float(values["wall_seconds"]), remaining_wall_seconds),
        memory_bytes=int(values["memory_bytes"]),
        disk_bytes=int(values["disk_bytes"]),
        output_bytes=int(values["output_bytes"]),
        disk_path=case_dir,
    )
