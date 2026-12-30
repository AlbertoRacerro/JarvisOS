"""Host-verified fluid-geometry measurements from hash-pinned STEP files (spec 519).

Authored geometry source is NEVER executed here. STEP verification and measurement
run in ``step_verifier.py`` as a separate isolated subprocess (``python -I``) that
receives only the pinned STEP path, expected SHA-256 digest, expected unit system,
and explicit face assignments.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.core.database import open_sqlite_connection
from app.core.paths import build_paths
from app.modules.bluecad.cfd_pipe.region_mapping import RegionMappingError, metres_per_unit
from app.modules.runner.linked_parameters import require_linked_parameters_usable
from app.modules.runner.safety import RunnerSafetyError, model_implementation_root, run_root

STEP_VERIFICATION_METHOD = "studio_host_step_ocp_v1"
MEASUREMENT_SCHEMA_VERSION = "studio_fluid_measurements_v1"
DOMAIN_SELECTION_VERSION = "studio_fluid_domain_v1"
FLOW_MODEL_ENCLOSED_WETTED = "fully_enclosed_fully_wetted"

# cap: OS/IPC safety limit on STEP file size before streaming into isolated OCCT verifier
MAX_STEP_BYTES = 64 * 1024 * 1024
# cap: OS/IPC safety limit on JSON request payload sent to isolated STEP verifier subprocess
MAX_REQUEST_BYTES = 1024 * 1024
# cap: OS/IPC safety limit on stdout response from isolated STEP verifier (refuses rather than truncates)
MAX_VERIFIER_RESPONSE_BYTES = 16 * 1024 * 1024
# cap: OS/IPC safety limit on stderr diagnostic output from isolated STEP verifier (refuses rather than truncates)
MAX_VERIFIER_STDERR_BYTES = 256 * 1024
# cap: OS RLIMIT_AS memory ceiling for native OCCT STEP verifier subprocess to prevent host OOM
VERIFIER_MAX_MEMORY_BYTES = 4 * 1024 * 1024 * 1024
VERIFIER_MAX_CPU_SECONDS = 120
# cap: OS RLIMIT_FSIZE file ceiling for isolated STEP verifier subprocess (matches MAX_STEP_BYTES + 1 MiB)
VERIFIER_MAX_FILE_BYTES = MAX_STEP_BYTES + 1024 * 1024
_VERIFIER_EXIT_LIMITS = {3: "memory_bytes", 4: "file_bytes", 5: "scratch_bytes"}
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_LINEAR_REL_TOL = 1e-6
DEFAULT_AREA_REL_TOL = 1e-5
DEFAULT_VOLUME_REL_TOL = 1e-5
DEFAULT_NORMAL_TOL = 1e-6
DEFAULT_ABS_LENGTH_TOL_M = 1e-9

_SUPPORTED_EXPECTED_UNITS = ("mm", "m")
_VERIFIER_SCRIPT = Path(__file__).with_name("step_verifier.py").resolve()
_GEOMETRY_IMPLEMENTATION_KIND = "studio_geometry_v1"
_REQUIRED_GEOMETRY_ARTIFACTS = frozenset({"model.glb", "model.step", "model.stl"})
MAX_SOURCE_BYTES = 1024 * 1024


class FluidMeasurementError(ValueError):
    """Typed refusal with implicated face identities and machine-readable code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        identities: tuple[str, ...] | list[str] = (),
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.identities = tuple(sorted(set(identities)))
        self.detail = dict(detail or {})


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha256_json(value: Any) -> str:
    return "sha256:" + hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError):
        return False


def _check_all_finite(value: Any) -> bool:
    if isinstance(value, dict):
        return all(isinstance(k, str) and _check_all_finite(v) for k, v in value.items())
    if isinstance(value, list):
        return all(_check_all_finite(v) for v in value)
    if isinstance(value, float):
        return math.isfinite(value)
    return value is None or isinstance(value, (str, int, bool))


def _require_expected_unit(expected_unit: str) -> float:
    if not isinstance(expected_unit, str):
        raise FluidMeasurementError("unit_unverified", f"Unsupported or missing expected unit: {expected_unit!r}")
    try:
        return metres_per_unit(expected_unit)
    except RegionMappingError as exc:
        raise FluidMeasurementError("unit_unverified", str(exc)) from exc


def _is_unit_vector(vec: tuple[float, float, float]) -> bool:
    if not all(_is_finite_number(v) for v in vec):
        return False
    norm = math.hypot(float(vec[0]), float(vec[1]), float(vec[2]))
    return math.isclose(norm, 1.0, rel_tol=0.0, abs_tol=1e-5)


def _strict_json_loads(raw: str) -> Any:
    def _reject_constant(token: str) -> Any:
        raise ValueError(f"Non-finite JSON constant: {token}")

    return json.loads(raw, parse_constant=_reject_constant)


def _trusted_root_for_workspace_paths() -> Path:
    paths = build_paths()
    # Anchor at data_root when workspaces_dir lives under it so a symlinked
    # `workspaces/` directory is rejected by segment-by-segment O_NOFOLLOW.
    try:
        paths.workspaces_dir.relative_to(paths.data_root)
        return paths.data_root
    except ValueError:
        return paths.workspaces_dir


def _open_pinned_regular_fd(
    file_path: Path,
    *,
    root_dir: Path | None,
    invalid_code: str,
    label: str,
) -> int:
    if not isinstance(file_path, Path):
        file_path = Path(file_path)
    if not file_path.is_absolute() or ".." in file_path.parts or "." in file_path.parts:
        raise FluidMeasurementError(invalid_code, f"{label} path must be a normalized absolute path.")

    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
    nofollow = os.O_NOFOLLOW
    file_flags = os.O_RDONLY | nofollow | os.O_NONBLOCK | os.O_CLOEXEC

    if root_dir is not None:
        if not root_dir.is_absolute() or ".." in root_dir.parts or "." in root_dir.parts:
            raise FluidMeasurementError(invalid_code, f"{label} root directory must be a normalized absolute path.")
        try:
            rel = file_path.relative_to(root_dir)
        except ValueError as exc:
            raise FluidMeasurementError(invalid_code, f"{label} path is outside the pinned root directory.") from exc
        if not rel.parts:
            raise FluidMeasurementError(invalid_code, f"{label} path must name a file inside root directory.")
        anchor = os.fspath(root_dir)
        segments = rel.parts
    else:
        if len(file_path.parts) < 2:
            raise FluidMeasurementError(invalid_code, f"{label} path must name a regular file.")
        anchor = "/"
        segments = file_path.parts[1:]

    cur_fd: int | None = None
    try:
        cur_fd = os.open(anchor, dir_flags)
        for segment in segments[:-1]:
            next_fd = os.open(segment, dir_flags | nofollow, dir_fd=cur_fd)
            os.close(cur_fd)
            cur_fd = next_fd
        return os.open(segments[-1], file_flags, dir_fd=cur_fd)
    except OSError as exc:
        raise FluidMeasurementError(invalid_code, f"{label} file cannot be opened safely: {exc}") from exc
    finally:
        if cur_fd is not None:
            os.close(cur_fd)


def _sha256_pinned_regular_file(
    file_path: Path,
    expected_sha256: str,
    *,
    root_dir: Path | None = None,
    mismatch_code: str,
    invalid_code: str,
    label: str,
    max_bytes: int,
) -> str:
    if not isinstance(expected_sha256, str) or len(expected_sha256) != 64:
        raise FluidMeasurementError(mismatch_code, f"Expected {label} SHA-256 must be a 64-char hex digest.")
    fd = _open_pinned_regular_fd(file_path, root_dir=root_dir, invalid_code=invalid_code, label=label)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise FluidMeasurementError(invalid_code, f"{label} path must be a regular file.")
        if info.st_size == 0:
            raise FluidMeasurementError(invalid_code, f"{label} file is empty.")
        if info.st_size > max_bytes:
            raise FluidMeasurementError(invalid_code, f"{label} file exceeds {max_bytes} byte limit.")
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(fd, min(1 << 20, max_bytes + 1 - total))
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise FluidMeasurementError(invalid_code, f"{label} file exceeds {max_bytes} byte limit.")
    finally:
        os.close(fd)
    actual = digest.hexdigest()
    if actual != expected_sha256:
        raise FluidMeasurementError(
            mismatch_code,
            f"{label} file SHA-256 does not match the pinned digest.",
            detail={"expected_sha256": expected_sha256, "actual_sha256": actual},
        )
    return actual


def _hash_pinned_step_file(
    step_path: Path,
    expected_step_sha256: str,
    *,
    root_dir: Path | None = None,
) -> str:
    return _sha256_pinned_regular_file(
        step_path,
        expected_step_sha256,
        root_dir=root_dir,
        mismatch_code="step_hash_mismatch",
        invalid_code="step_file_invalid",
        label="STEP",
        max_bytes=MAX_STEP_BYTES,
    )


def compute_input_digest(input_payload: dict[str, Any]) -> str:
    """Canonical SHA-256 digest of a verified Studio generation input payload."""
    return _sha256_json(input_payload)


@contextmanager
def _db_connection(connection: sqlite3.Connection | None):
    if connection is not None:
        yield connection
        return
    with open_sqlite_connection() as own_connection:
        yield own_connection


class FluidDomainSelection(BaseModel):
    """Explicit user declaration of a single closed, fully wetted fluid domain."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal["studio_fluid_domain_v1"] = DOMAIN_SELECTION_VERSION
    domain_id: str = Field(min_length=1, max_length=128)
    flow_model: Literal["fully_enclosed_fully_wetted"]
    boundary_basis: Literal["all_faces_assigned"] = "all_faces_assigned"
    expected_unit: Literal["mm", "m"]
    inlet_faces: tuple[str, ...] = Field(min_length=1)
    outlet_faces: tuple[str, ...] = Field(min_length=1)
    wall_faces: tuple[str, ...] = Field(min_length=1)

    @field_validator("domain_id")
    @classmethod
    def valid_domain_id(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped or stripped != value or ":" in value or "/" in value or "\\" in value:
            raise ValueError("domain_id must be a trimmed identifier without ':', '/' or '\\'.")
        return value

    @field_validator("inlet_faces", "outlet_faces", "wall_faces")
    @classmethod
    def unique_non_empty_faces(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not isinstance(item, str) or not item.strip() for item in value):
            raise ValueError("Face identities must be non-empty strings.")
        if len(value) != len(set(value)):
            raise ValueError("Face identities within a role must be unique.")
        return tuple(sorted(value))

    @model_validator(mode="after")
    def disjoint_roles(self) -> FluidDomainSelection:
        seen: dict[str, str] = {}
        for role, faces in (
            ("inlet", self.inlet_faces),
            ("outlet", self.outlet_faces),
            ("wall", self.wall_faces),
        ):
            for fid in faces:
                if fid in seen:
                    raise ValueError(f"Face {fid!r} cannot be assigned to both {seen[fid]!r} and {role!r}.")
                seen[fid] = role
        return self

    def digest(self) -> str:
        return _sha256_json(self.model_dump(mode="json"))


def validate_domain_selection(raw: FluidDomainSelection | dict[str, Any]) -> FluidDomainSelection:
    """Validate a domain selection dict/model, returning a typed refusal for free surfaces."""
    if isinstance(raw, FluidDomainSelection):
        return raw
    if not isinstance(raw, dict):
        raise FluidMeasurementError("invalid_selection", "Fluid domain selection must be an object.")
    flow_model = raw.get("flow_model")
    if flow_model != FLOW_MODEL_ENCLOSED_WETTED:
        code = (
            "free_surface_unsupported"
            if isinstance(flow_model, str) and ("free" in flow_model.lower() or "open" in flow_model.lower() or "partial" in flow_model.lower())
            else "unsupported_flow_model"
        )
        raise FluidMeasurementError(
            code,
            f"Unsupported flow_model {flow_model!r}; slice 1 supports only {FLOW_MODEL_ENCLOSED_WETTED!r}.",
        )
    if "expected_unit" not in raw:
        raise FluidMeasurementError("unit_unverified", "expected_unit must be explicitly declared ('mm' or 'm').")
    _require_expected_unit(raw["expected_unit"])
    try:
        return FluidDomainSelection.model_validate(raw)
    except ValidationError as exc:
        msg = str(exc)
        code = "overlapping_assignment" if "cannot be assigned to both" in msg else "invalid_selection"
        raise FluidMeasurementError(code, f"Invalid fluid domain selection: {msg}") from exc


class MeasurementProvenance(BaseModel):
    """Source identity and integrity pins bound to a verified published Studio generation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_workspace_id: str = Field(min_length=1)
    source_run_id: str = Field(min_length=1)
    source_version_id: str = Field(min_length=1)
    source_model_spec_id: str = Field(min_length=1)
    step_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    selection_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    source_contract_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_code_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    worker_hints_used: Literal[False] = False


@dataclass(frozen=True)
class VerifiedGeometryGeneration:
    """Host-verified snapshot of a persisted published Studio geometry generation."""

    workspace_id: str
    simulation_run_id: str
    model_spec_id: str
    model_version_id: str
    version_label: str
    source_path: Path
    source_sha256: str
    contract: dict[str, Any]
    contract_sha256: str
    input_payload: dict[str, Any]
    input_digest: str
    step_path: Path
    step_sha256: str
    glb_sha256: str
    stl_sha256: str
    superseded: bool
    linked_inputs_usable: bool
    linked_inputs_reason: str | None
    newer_run_ids: tuple[str, ...]
    trusted_root: Path | None = None

    def to_provenance(self, selection_digest: str) -> MeasurementProvenance:
        return MeasurementProvenance(
            source_workspace_id=self.workspace_id,
            source_run_id=self.simulation_run_id,
            source_version_id=self.model_version_id,
            source_model_spec_id=self.model_spec_id,
            step_sha256=self.step_sha256,
            input_digest=self.input_digest,
            selection_digest=selection_digest,
            source_contract_sha256=self.contract_sha256,
            source_code_sha256=self.source_sha256,
            worker_hints_used=False,
        )

    def summary(self) -> dict[str, Any]:
        return {
            "workspace_id": self.workspace_id,
            "simulation_run_id": self.simulation_run_id,
            "model_spec_id": self.model_spec_id,
            "model_version_id": self.model_version_id,
            "version_label": self.version_label,
            "source_sha256": self.source_sha256,
            "contract_sha256": self.contract_sha256,
            "input_digest": self.input_digest,
            "step_sha256": self.step_sha256,
            "glb_sha256": self.glb_sha256,
            "stl_sha256": self.stl_sha256,
            "superseded": self.superseded,
            "linked_inputs_usable": self.linked_inputs_usable,
            "linked_inputs_reason": self.linked_inputs_reason,
            "rebind_available": bool(self.newer_run_ids),
            "newer_run_ids": list(self.newer_run_ids),
        }


class GenerationMeasurementCurrency(BaseModel):
    """Result of re-verifying a measurement record against persisted Studio state."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    valid: bool
    current: bool
    stale: bool
    superseded: bool
    rebind_available: bool
    newer_run_ids: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    detail: dict[str, Any] = Field(default_factory=dict)


class UnitConversionEvidence(BaseModel):
    """Independently parsed STEP length unit and exact SI conversion factors."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    parsed_step_unit: str
    parsed_step_unit_name: str
    declared_unit: Literal["mm", "m"]
    expected_unit: Literal["mm", "m"]
    length_to_m_factor: float
    area_to_m2_factor: float
    volume_to_m3_factor: float
    occt_system_length_unit_mm: float
    file_units_raw: tuple[str, ...]
    unit_context_count: int

    @model_validator(mode="after")
    def verify_factors(self) -> UnitConversionEvidence:
        for name in ("length_to_m_factor", "area_to_m2_factor", "volume_to_m3_factor", "occt_system_length_unit_mm"):
            value = getattr(self, name)
            if not _is_finite_number(value) or value <= 0.0:
                raise ValueError(f"{name} must be finite and positive.")
        if self.declared_unit != self.expected_unit or self.parsed_step_unit != self.expected_unit:
            raise ValueError("Parsed, declared and expected units must agree.")
        if not math.isclose(self.area_to_m2_factor, self.length_to_m_factor ** 2, rel_tol=1e-12, abs_tol=0.0):
            raise ValueError("area_to_m2_factor must equal length_to_m_factor squared.")
        if not math.isclose(self.volume_to_m3_factor, self.length_to_m_factor ** 3, rel_tol=1e-12, abs_tol=0.0):
            raise ValueError("volume_to_m3_factor must equal length_to_m_factor cubed.")
        return self


class FaceGeometryDetail(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    face_id: str
    role: Literal["inlet", "outlet", "wall"]
    surface_type: str
    area_m2: float
    center_m: tuple[float, float, float]
    plane_origin_m: tuple[float, float, float] | None = None
    outward_normal: tuple[float, float, float] | None = None
    is_planar: bool
    is_single_circle: bool = False
    circle_radius_m: float | None = None
    circle_center_m: tuple[float, float, float] | None = None
    wire_count: int = Field(ge=1)

    @model_validator(mode="after")
    def finite_values(self) -> FaceGeometryDetail:
        if not _is_finite_number(self.area_m2) or self.area_m2 <= 0.0:
            raise ValueError("area_m2 must be finite and positive.")
        for vec in (self.center_m, self.plane_origin_m, self.outward_normal, self.circle_center_m):
            if vec is not None and not all(_is_finite_number(v) for v in vec):
                raise ValueError("Face coordinates and normals must be finite.")
        if self.is_planar:
            if self.plane_origin_m is None or self.outward_normal is None:
                raise ValueError("Planar face requires plane_origin_m and outward_normal.")
            if not _is_unit_vector(self.outward_normal):
                raise ValueError("Planar face outward_normal must be a unit vector.")
        else:
            if self.plane_origin_m is not None or self.outward_normal is not None:
                raise ValueError("Non-planar face must not carry plane_origin_m or outward_normal.")
        if self.circle_radius_m is not None and (not _is_finite_number(self.circle_radius_m) or self.circle_radius_m <= 0.0):
            raise ValueError("circle_radius_m must be finite and positive.")
        return self


class FaceSectionMeasure(BaseModel):
    """Per-face cross-sectional measurement for one explicitly assigned inlet or outlet face."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    face_id: str = Field(min_length=1)
    role: Literal["inlet", "outlet"]
    surface_type: str = Field(min_length=1)
    status: Literal["verified", "unavailable"]
    value: float | None
    unit: Literal["m2"] = "m2"
    plane_origin_m: tuple[float, float, float] | None = None
    outward_normal: tuple[float, float, float] | None = None
    unavailable_code: str | None = None
    unavailable_reason: str | None = None

    @model_validator(mode="after")
    def consistent_section(self) -> FaceSectionMeasure:
        if self.status == "verified":
            if self.value is None or not _is_finite_number(self.value) or self.value <= 0.0:
                raise ValueError("Verified face section requires a finite positive area.")
            if self.plane_origin_m is None or self.outward_normal is None:
                raise ValueError("Verified face section requires plane_origin_m and outward_normal.")
            if not all(_is_finite_number(v) for v in self.plane_origin_m) or not _is_unit_vector(self.outward_normal):
                raise ValueError("Verified face section requires finite plane origin and unit normal.")
            if self.unavailable_code is not None or self.unavailable_reason is not None:
                raise ValueError("Verified face section must not carry an unavailable reason.")
        else:
            if self.value is not None:
                raise ValueError("Unavailable face section must have value=None.")
            if self.plane_origin_m is not None or self.outward_normal is not None:
                raise ValueError("Unavailable face section must not carry plane_origin_m or outward_normal.")
            if not self.unavailable_code or not self.unavailable_reason:
                raise ValueError("Unavailable face section must carry a code and reason.")
        return self


class StraightCircularBoreCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    verified: bool
    code: str | None = None
    reason: str | None = None
    diameter_m: float | None = None
    radius_m: float | None = None
    length_m: float | None = None
    axis_origin_m: tuple[float, float, float] | None = None
    axis_direction: tuple[float, float, float] | None = None
    inlet_normal_dot_axis: float | None = None
    outlet_normal_dot_axis: float | None = None
    inlet_outlet_normal_dot: float | None = None
    inlet_outlet_area_rel_diff: float | None = None
    wall_area_rel_error: float | None = None
    volume_rel_error: float | None = None

    @model_validator(mode="after")
    def consistent_state(self) -> StraightCircularBoreCheck:
        if self.verified:
            if any(v is None or not _is_finite_number(v) or v <= 0.0 for v in (self.diameter_m, self.radius_m, self.length_m)):
                raise ValueError("Verified straight circular bore requires positive finite diameter, radius, and length.")
            if self.axis_origin_m is None or self.axis_direction is None:
                raise ValueError("Verified straight circular bore requires axis origin and direction.")
            if self.reason is not None or self.code is not None:
                raise ValueError("Verified straight circular bore must not carry a refusal reason.")
        else:
            if not self.reason or not self.code:
                raise ValueError("Unverified straight circular bore requires a refusal code and reason.")
            if any(v is not None for v in (self.diameter_m, self.radius_m, self.length_m)):
                raise ValueError("Unverified straight circular bore must not report bore length or diameter.")
        return self


class TypedFluidMeasure(BaseModel):
    """One host-verified or explicitly unavailable fluid geometry quantity."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    measure_id: Literal["inlet_area", "outlet_area", "wetted_wall_area", "fluid_volume", "flow_path_length"]
    quantity_kind: Literal["cross_sectional_area", "wetted_wall_area", "fluid_volume", "flow_path_length"]
    role: Literal["inlet", "outlet", "wall", "domain", "flow_path"]
    status: Literal["verified", "unavailable"]
    value: float | None
    unit: Literal["m2", "m3", "m"]
    unavailable_code: str | None = None
    unavailable_reason: str | None = None
    plane_origin_m: tuple[float, float, float] | None = None
    outward_normal: tuple[float, float, float] | None = None
    face_identities: tuple[str, ...]
    measurement_basis: str = Field(min_length=1)
    method: str = Field(min_length=1)
    geometry_identity: str = Field(min_length=1)
    selected_domain: str = Field(min_length=1)
    provenance: MeasurementProvenance
    unit_conversion: UnitConversionEvidence

    @model_validator(mode="after")
    def valid_value(self) -> TypedFluidMeasure:
        if self.status == "verified":
            if self.value is None or not _is_finite_number(self.value) or self.value <= 0.0:
                raise ValueError("Verified measure must carry a finite positive value.")
            if self.unavailable_reason is not None or self.unavailable_code is not None:
                raise ValueError("Verified measure must not carry an unavailable reason.")
            if self.quantity_kind == "cross_sectional_area":
                if len(self.face_identities) != 1:
                    raise ValueError("Verified cross_sectional_area must bind to exactly one planar face.")
                if self.plane_origin_m is None or self.outward_normal is None:
                    raise ValueError("Verified cross_sectional_area requires plane_origin_m and outward_normal.")
                if not _is_unit_vector(self.outward_normal):
                    raise ValueError("Verified cross_sectional_area outward_normal must be a unit vector.")
        else:
            if self.value is not None:
                raise ValueError("Unavailable measure must have value=None.")
            if not self.unavailable_reason or not self.unavailable_code:
                raise ValueError("Unavailable measure must explain why it is unavailable.")
            if self.quantity_kind == "cross_sectional_area" and (
                self.plane_origin_m is not None or self.outward_normal is not None
            ):
                raise ValueError("Unavailable cross_sectional_area must not carry plane_origin_m or outward_normal.")
        for vec in (self.plane_origin_m, self.outward_normal):
            if vec is not None and not all(_is_finite_number(v) for v in vec):
                raise ValueError("Plane origin and normal must be finite.")
        return self


class FluidMeasurementRecord(BaseModel):
    """Complete immutable, digest-stamped record of host-verified STEP fluid measurements."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["studio_fluid_measurements_v1"] = MEASUREMENT_SCHEMA_VERSION
    method: str = STEP_VERIFICATION_METHOD
    geometry_identity: str = Field(min_length=1)
    kernel_version: str = Field(min_length=1)
    selected_domain: FluidDomainSelection
    provenance: MeasurementProvenance
    unit_conversion: UnitConversionEvidence
    solid_count: Literal[1] = 1
    shell_count: Literal[1] = 1
    total_surface_area_m2: float
    bbox_min_m: tuple[float, float, float]
    bbox_max_m: tuple[float, float, float]
    faces: tuple[FaceGeometryDetail, ...]
    face_sections: tuple[FaceSectionMeasure, ...]
    straight_circular_bore: StraightCircularBoreCheck
    inlet_area: TypedFluidMeasure
    outlet_area: TypedFluidMeasure
    wetted_wall_area: TypedFluidMeasure
    fluid_volume: TypedFluidMeasure
    flow_path_length: TypedFluidMeasure
    assumptions: tuple[str, ...]
    tolerances: dict[str, float]
    record_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")

    def measures(self) -> dict[str, TypedFluidMeasure]:
        return {
            "inlet_area": self.inlet_area,
            "outlet_area": self.outlet_area,
            "wetted_wall_area": self.wetted_wall_area,
            "fluid_volume": self.fluid_volume,
            "flow_path_length": self.flow_path_length,
        }

    def compute_digest(self) -> str:
        payload = self.model_dump(mode="json", exclude={"record_digest"})
        return _sha256_json(payload)

    def digest_valid(self) -> bool:
        return self.record_digest == self.compute_digest()


def _kill_process_group(proc: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait()


def _read_bounded_regular_file(path: Path, *, max_bytes: int) -> tuple[bytes, int, bool]:
    """Read a regular file completely when <= max_bytes; refuse without reading more when over limit."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise FluidMeasurementError("worker_failed", "STEP verifier output file is not a regular file.")
        if info.st_size > max_bytes:
            return b"", int(info.st_size), True
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65_536, max_bytes + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                return b"", total, True
        return b"".join(chunks), total, False
    finally:
        os.close(fd)


def _verifier_limit_error(returncode: int, stderr_text: str = "") -> FluidMeasurementError | None:
    limit_name: str | None = None
    limit_value: int | None = None
    if returncode < 0:
        sig = -returncode
        if sig == signal.SIGXCPU:
            limit_name, limit_value = "cpu_seconds", VERIFIER_MAX_CPU_SECONDS
        elif sig == signal.SIGXFSZ:
            limit_name, limit_value = "file_bytes", VERIFIER_MAX_FILE_BYTES
        elif sig == signal.SIGKILL:
            limit_name = "killed"
    elif returncode in _VERIFIER_EXIT_LIMITS:
        limit_name = _VERIFIER_EXIT_LIMITS[returncode]
        limit_value = {
            "memory_bytes": VERIFIER_MAX_MEMORY_BYTES,
            "file_bytes": VERIFIER_MAX_FILE_BYTES,
        }.get(limit_name)
    if limit_name is None:
        return None
    detail: dict[str, Any] = {"exit_code": returncode, "limit": limit_name}
    if limit_value is not None:
        detail["limit_value"] = limit_value
    if stderr_text:
        detail["stderr"] = stderr_text
    if limit_name == "killed":
        message = f"STEP verifier was killed by SIGKILL (exit {returncode})."
    else:
        message = (
            f"STEP verifier hit the {limit_name} limit"
            + (f" ({limit_value})" if limit_value is not None else "")
            + f" (exit {returncode})."
        )
    if stderr_text:
        message = f"{message} {stderr_text}"
    return FluidMeasurementError("worker_limit", message, detail=detail)


def _invoke_step_verifier(request: dict[str, Any], *, timeout_seconds: float) -> dict[str, Any]:
    if not _VERIFIER_SCRIPT.is_file():
        raise FluidMeasurementError("verifier_unavailable", "Standalone STEP verifier script is missing.")
    if not _is_finite_number(timeout_seconds) or float(timeout_seconds) <= 0.0:
        raise FluidMeasurementError("invalid_request", "timeout_seconds must be a finite positive number.")
    try:
        request_bytes = _canonical_json(request).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise FluidMeasurementError("invalid_request", f"Verifier request is not canonical JSON: {exc}") from exc
    if len(request_bytes) > MAX_REQUEST_BYTES:
        raise FluidMeasurementError(
            "invalid_request",
            f"Verifier request exceeds {MAX_REQUEST_BYTES} byte limit.",
        )

    with tempfile.TemporaryDirectory(prefix="jarvis-step-invoke-") as temp_dir:
        scratch = Path(temp_dir)
        request_path = scratch / "request.json"
        stdout_path = scratch / "stdout.log"
        stderr_path = scratch / "stderr.log"
        req_fd = os.open(request_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            view = memoryview(request_bytes)
            while view:
                view = view[os.write(req_fd, view):]
        finally:
            os.close(req_fd)

        try:
            with (
                request_path.open("rb") as stdin_fh,
                stdout_path.open("wb") as stdout_fh,
                stderr_path.open("wb") as stderr_fh,
            ):
                proc = subprocess.Popen(
                    [sys.executable, "-I", str(_VERIFIER_SCRIPT)],
                    stdin=stdin_fh,
                    stdout=stdout_fh,
                    stderr=stderr_fh,
                    env={},
                    start_new_session=True,
                )
                try:
                    returncode = proc.wait(timeout=float(timeout_seconds))
                except subprocess.TimeoutExpired as exc:
                    _kill_process_group(proc)
                    raise FluidMeasurementError(
                        "worker_timeout", f"STEP verifier timed out after {timeout_seconds}s."
                    ) from exc
                except BaseException:
                    _kill_process_group(proc)
                    raise
        except OSError as exc:
            raise FluidMeasurementError("verifier_unavailable", f"Failed to launch STEP verifier: {exc}") from exc

        stdout_bytes, stdout_size, stdout_exceeded = _read_bounded_regular_file(
            stdout_path, max_bytes=MAX_VERIFIER_RESPONSE_BYTES
        )
        if stdout_exceeded:
            raise FluidMeasurementError(
                "worker_output_limit",
                f"STEP verifier stdout exceeded {MAX_VERIFIER_RESPONSE_BYTES} byte limit; refusing truncated output.",
                detail={
                    "exit_code": returncode,
                    "limit": "stdout_bytes",
                    "limit_value": MAX_VERIFIER_RESPONSE_BYTES,
                    "actual_bytes": stdout_size,
                },
            )
        try:
            stdout = stdout_bytes.decode("utf-8").strip()
        except UnicodeDecodeError as exc:
            raise FluidMeasurementError("worker_failed", "STEP verifier returned invalid UTF-8 on stdout.") from exc

        if not stdout:
            stderr_bytes, stderr_size, stderr_exceeded = _read_bounded_regular_file(
                stderr_path, max_bytes=MAX_VERIFIER_STDERR_BYTES
            )
            stderr_text = "" if stderr_exceeded else stderr_bytes.decode("utf-8", errors="replace").strip()
            limit_err = _verifier_limit_error(returncode, stderr_text)
            if limit_err is not None:
                if stderr_exceeded:
                    limit_err.detail["stderr_exceeded_limit"] = True
                    limit_err.detail["stderr_limit_value"] = MAX_VERIFIER_STDERR_BYTES
                    limit_err.detail["stderr_actual_bytes"] = stderr_size
                raise limit_err
            if stderr_exceeded:
                raise FluidMeasurementError(
                    "worker_output_limit",
                    f"STEP verifier produced no output (exit {returncode}) and stderr exceeded "
                    f"{MAX_VERIFIER_STDERR_BYTES} byte limit; refusing truncated error output.",
                    detail={
                        "exit_code": returncode,
                        "limit": "stderr_bytes",
                        "limit_value": MAX_VERIFIER_STDERR_BYTES,
                        "actual_bytes": stderr_size,
                    },
                )
            message = (
                f"STEP verifier produced no output (exit {returncode}): {stderr_text}"
                if stderr_text
                else f"STEP verifier produced no output (exit {returncode})."
            )
            detail: dict[str, Any] = {"exit_code": returncode}
            if stderr_text:
                detail["stderr"] = stderr_text
            raise FluidMeasurementError("worker_failed", message, detail=detail)

        try:
            response = json.loads(stdout, parse_constant=lambda _: float("nan"))
        except (ValueError, RecursionError) as exc:
            stderr_bytes, stderr_size, stderr_exceeded = _read_bounded_regular_file(
                stderr_path, max_bytes=MAX_VERIFIER_STDERR_BYTES
            )
            stderr_text = "" if stderr_exceeded else stderr_bytes.decode("utf-8", errors="replace").strip()
            limit_err = _verifier_limit_error(returncode, stderr_text)
            if limit_err is not None:
                raise limit_err from exc
            raise FluidMeasurementError("worker_failed", "STEP verifier returned malformed JSON.") from exc

    if not isinstance(response, dict) or not _check_all_finite(response):
        raise FluidMeasurementError("non_finite_value", "STEP verifier returned non-finite or non-object JSON.")

    if not response.get("ok"):
        err = response.get("error") if isinstance(response.get("error"), dict) else {}
        code = str(err.get("code") or "worker_failed")
        message = str(err.get("message") or f"STEP verifier failed with exit code {returncode}.")
        identities = err.get("identities") if isinstance(err.get("identities"), list) else []
        detail = err.get("detail") if isinstance(err.get("detail"), dict) else {}
        raise FluidMeasurementError(code, message, identities=identities, detail=detail)

    if returncode != 0:
        limit_err = _verifier_limit_error(returncode)
        if limit_err is not None:
            raise limit_err
        raise FluidMeasurementError("worker_failed", f"STEP verifier exited with status {returncode}.")
    return response


def list_step_faces(
    step_path: Path,
    *,
    expected_step_sha256: str,
    expected_unit: Literal["mm", "m"],
    domain_id: str = "fluid",
    root_dir: Path | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Inspect a hash-pinned STEP file in an isolated process and return its face catalogue."""
    _require_expected_unit(expected_unit)
    pinned_sha = _hash_pinned_step_file(step_path, expected_step_sha256, root_dir=root_dir)
    request: dict[str, Any] = {
        "mode": "inspect",
        "step_path": str(step_path),
        "expected_step_sha256": pinned_sha,
        "expected_unit": expected_unit,
        "domain_id": domain_id,
    }
    if root_dir is not None:
        request["root_dir"] = str(root_dir)
    return _invoke_step_verifier(request, timeout_seconds=timeout_seconds)


def _build_face_section(face: FaceGeometryDetail) -> FaceSectionMeasure:
    assert face.role in ("inlet", "outlet")
    if face.is_planar and face.plane_origin_m is not None and face.outward_normal is not None:
        return FaceSectionMeasure(
            face_id=face.face_id,
            role=face.role,
            surface_type=face.surface_type,
            status="verified",
            value=face.area_m2,
            plane_origin_m=face.plane_origin_m,
            outward_normal=face.outward_normal,
        )
    return FaceSectionMeasure(
        face_id=face.face_id,
        role=face.role,
        surface_type=face.surface_type,
        status="unavailable",
        value=None,
        unavailable_code="non_planar_section",
        unavailable_reason=(
            f"Assigned {face.role} face {face.face_id!r} has non-planar surface type "
            f"{face.surface_type!r}; curved surface area is not reported as a cross-sectional area."
        ),
    )


def _build_role_section_measure(
    *,
    role: Literal["inlet", "outlet"],
    face_details: list[FaceGeometryDetail],
    assigned_ids: tuple[str, ...],
    common: dict[str, Any],
) -> TypedFluidMeasure:
    measure_id: Literal["inlet_area", "outlet_area"] = "inlet_area" if role == "inlet" else "outlet_area"
    if len(face_details) != 1:
        return TypedFluidMeasure(
            measure_id=measure_id,
            quantity_kind="cross_sectional_area",
            role=role,
            status="unavailable",
            value=None,
            unit="m2",
            unavailable_code="multi_face_section",
            unavailable_reason=(
                f"Multiple faces ({len(face_details)}) are assigned to {role}; cross-sectional area is "
                "reported per planar face in face_sections, never summed across multiple faces."
            ),
            face_identities=assigned_ids,
            measurement_basis=(
                f"Single-face planar cross-sectional area unavailable because {len(face_details)} faces "
                f"are assigned to {role}; inspect individual entries in face_sections."
            ),
            **common,
        )
    face = face_details[0]
    if not face.is_planar or face.plane_origin_m is None or face.outward_normal is None:
        return TypedFluidMeasure(
            measure_id=measure_id,
            quantity_kind="cross_sectional_area",
            role=role,
            status="unavailable",
            value=None,
            unit="m2",
            unavailable_code="non_planar_section",
            unavailable_reason=(
                f"Assigned {role} face {face.face_id!r} has non-planar surface type "
                f"{face.surface_type!r}; curved surface area is not reported as a cross-sectional area."
            ),
            face_identities=(face.face_id,),
            measurement_basis=(
                f"Cross-sectional area requires a single planar {role} face with a host-verified plane "
                "origin and outward normal; non-planar surface area is never substituted."
            ),
            **common,
        )
    return TypedFluidMeasure(
        measure_id=measure_id,
        quantity_kind="cross_sectional_area",
        role=role,
        status="verified",
        value=face.area_m2,
        unit="m2",
        plane_origin_m=face.plane_origin_m,
        outward_normal=face.outward_normal,
        face_identities=(face.face_id,),
        measurement_basis=(
            f"3D B-Rep cross-sectional area of the single planar {role} face in SI m2, "
            "with host-verified plane origin and outward normal."
        ),
        **common,
    )


def verify_studio_geometry_generation(
    workspace_id: str,
    simulation_run_id: str,
    *,
    connection: sqlite3.Connection | None = None,
    require_current_version: bool = False,
    require_linked_inputs: bool = False,
) -> VerifiedGeometryGeneration:
    """Verify a persisted published Studio geometry generation and all pinned files/inputs."""
    if not isinstance(workspace_id, str) or not workspace_id.strip():
        raise FluidMeasurementError("studio_generation_unavailable", "workspace_id must be a non-empty string.")
    if not isinstance(simulation_run_id, str) or not simulation_run_id.strip():
        raise FluidMeasurementError("studio_generation_unavailable", "simulation_run_id must be a non-empty string.")

    with _db_connection(connection) as conn:
        row = conn.execute(
            """SELECT sr.rowid AS run_rowid, sr.id, sr.model_version_id, sr.input_payload, sr.status,
                      mv.model_spec_id, mv.version_label, sp.source_sha256, sp.contract_sha256,
                      sp.contract_json, a.stored_path AS source_path, a.sha256 AS source_artifact_sha256,
                      a.status AS source_artifact_status
               FROM simulation_runs sr
               JOIN model_versions mv ON mv.id = sr.model_version_id AND mv.workspace_id = sr.workspace_id
               JOIN studio_published_versions sp ON sp.version_id = mv.id AND sp.model_spec_id = mv.model_spec_id
               JOIN artifacts a ON a.id = mv.implementation_artifact_id AND a.workspace_id = sr.workspace_id
               WHERE sr.id = ? AND sr.workspace_id = ? AND mv.implementation_kind = ?""",
            (simulation_run_id, workspace_id, _GEOMETRY_IMPLEMENTATION_KIND),
        ).fetchone()
        if row is None or row["status"] != "succeeded":
            raise FluidMeasurementError(
                "studio_generation_unavailable",
                "A succeeded published Studio geometry generation is required in this workspace.",
            )
        if row["source_artifact_status"] != "registered":
            raise FluidMeasurementError("studio_source_invalid", "The pinned Studio source artifact is not registered.")
        if row["source_artifact_sha256"] != row["source_sha256"]:
            raise FluidMeasurementError(
                "studio_source_invalid",
                "The pinned Studio source artifact hash disagrees with the published version record.",
            )

        trusted_root = _trusted_root_for_workspace_paths()
        expected_source_path = model_implementation_root(workspace_id) / row["model_version_id"] / "studio_geometry.py"
        source_path = Path(row["source_path"])
        if source_path != expected_source_path:
            raise FluidMeasurementError("studio_source_invalid", "The pinned Studio source path is invalid.")
        _sha256_pinned_regular_file(
            source_path,
            row["source_sha256"],
            root_dir=trusted_root,
            mismatch_code="studio_source_invalid",
            invalid_code="studio_source_invalid",
            label="Studio source",
            max_bytes=MAX_SOURCE_BYTES,
        )

        try:
            contract = _strict_json_loads(row["contract_json"])
            input_payload = _strict_json_loads(row["input_payload"])
        except (TypeError, ValueError) as exc:
            raise FluidMeasurementError(
                "studio_contract_invalid",
                "The published Studio contract or generation inputs are invalid JSON.",
            ) from exc

        if (
            not isinstance(contract, dict)
            or hashlib.sha256(_canonical_json(contract).encode("utf-8")).hexdigest() != row["contract_sha256"]
            or contract.get("category") != "geometry"
        ):
            raise FluidMeasurementError("studio_contract_invalid", "The published Studio geometry contract is invalid.")

        try:
            raw_inputs = contract["inputs"]
            if not isinstance(raw_inputs, list):
                raise TypeError("inputs must be a list")
            expected_units = {item["name"]: item["unit"] for item in raw_inputs}
        except (KeyError, TypeError) as exc:
            raise FluidMeasurementError("studio_contract_invalid", "The published Studio contract inputs are invalid.") from exc

        if (
            not isinstance(input_payload, dict)
            or set(input_payload) != set(expected_units)
            or any(
                not isinstance(input_payload[name], dict)
                or input_payload[name].get("unit") != unit
                or not _is_finite_number(input_payload[name].get("value"))
                for name, unit in expected_units.items()
            )
        ):
            raise FluidMeasurementError(
                "studio_inputs_invalid",
                "Generation inputs do not match the published geometry contract.",
            )

        artifacts: dict[str, tuple[Path, str]] = {}
        expected_run_dir = run_root(workspace_id, simulation_run_id) / "geometry"
        for artifact in conn.execute(
            """SELECT a.filename, a.stored_path, a.sha256, a.status
               FROM run_artifacts ra
               JOIN artifacts a ON a.id = ra.artifact_id AND a.workspace_id = ra.workspace_id
               WHERE ra.workspace_id = ? AND ra.simulation_run_id = ?
                 AND a.artifact_type = 'studio_geometry' AND a.source_ref = ?""",
            (workspace_id, simulation_run_id, f"simulation_run:{simulation_run_id}"),
        ):
            name = artifact["filename"]
            if name not in _REQUIRED_GEOMETRY_ARTIFACTS:
                continue
            if name in artifacts:
                raise FluidMeasurementError(
                    "studio_artifact_ambiguous",
                    f"Generation {simulation_run_id!r} registers multiple {name!r} artifacts.",
                )
            if artifact["status"] != "registered":
                raise FluidMeasurementError(
                    "studio_artifact_invalid",
                    f"Generated Studio artifact {name!r} is not registered.",
                )
            path = Path(artifact["stored_path"])
            if path != expected_run_dir / name:
                raise FluidMeasurementError(
                    "studio_artifact_invalid",
                    f"Generated Studio artifact {name!r} path is invalid.",
                )
            _sha256_pinned_regular_file(
                path,
                artifact["sha256"],
                root_dir=trusted_root,
                mismatch_code="studio_artifact_invalid",
                invalid_code="studio_artifact_invalid",
                label=f"Studio artifact {name}",
                max_bytes=MAX_STEP_BYTES,
            )
            artifacts[name] = (path, artifact["sha256"])

        missing = sorted(_REQUIRED_GEOMETRY_ARTIFACTS - set(artifacts))
        if missing:
            raise FluidMeasurementError(
                "studio_artifact_missing",
                f"The geometry generation lacks required artifact(s): {', '.join(missing)}.",
            )

        superseded = (
            conn.execute(
                """SELECT 1
                   FROM studio_published_versions newer
                   JOIN studio_published_versions pinned ON pinned.version_id = ?
                   WHERE newer.model_spec_id = pinned.model_spec_id AND newer.rowid > pinned.rowid
                   LIMIT 1""",
                (row["model_version_id"],),
            ).fetchone()
            is not None
        )

        linked_usable = True
        linked_reason: str | None = None
        try:
            require_linked_parameters_usable(conn, workspace_id, input_payload, studio_pint=True)
        except RunnerSafetyError as exc:
            linked_usable = False
            linked_reason = f"{exc.code}: {exc.message}"

        newer_run_ids: list[str] = []
        for other in conn.execute(
            """SELECT id, input_payload
               FROM simulation_runs
               WHERE workspace_id = ? AND model_version_id = ?
                 AND status = 'succeeded' AND id != ? AND rowid > ?
               ORDER BY rowid""",
            (workspace_id, row["model_version_id"], simulation_run_id, row["run_rowid"]),
        ):
            try:
                other_inputs = _strict_json_loads(other["input_payload"])
            except (TypeError, ValueError):
                continue
            if other_inputs != input_payload:
                newer_run_ids.append(str(other["id"]))

    if require_current_version and superseded:
        raise FluidMeasurementError(
            "source_version_superseded",
            "A newer published version of this Studio geometry model exists; select the current version.",
            detail={"model_spec_id": row["model_spec_id"], "model_version_id": row["model_version_id"]},
        )
    if require_linked_inputs and not linked_usable:
        raise FluidMeasurementError(
            "linked_parameter_unusable",
            linked_reason or "A linked Parameter for this Studio geometry generation is no longer usable.",
        )

    step_path, step_sha256 = artifacts["model.step"]
    return VerifiedGeometryGeneration(
        workspace_id=workspace_id,
        simulation_run_id=simulation_run_id,
        model_spec_id=str(row["model_spec_id"]),
        model_version_id=str(row["model_version_id"]),
        version_label=str(row["version_label"]),
        source_path=source_path,
        source_sha256=str(row["source_sha256"]),
        contract=contract,
        contract_sha256=str(row["contract_sha256"]),
        input_payload=input_payload,
        input_digest=compute_input_digest(input_payload),
        step_path=step_path,
        step_sha256=str(step_sha256),
        glb_sha256=str(artifacts["model.glb"][1]),
        stl_sha256=str(artifacts["model.stl"][1]),
        superseded=superseded,
        linked_inputs_usable=linked_usable,
        linked_inputs_reason=linked_reason,
        newer_run_ids=tuple(newer_run_ids),
        trusted_root=trusted_root,
    )


def inspect_generation_faces(
    workspace_id: str,
    simulation_run_id: str,
    *,
    expected_unit: Literal["mm", "m"],
    domain_id: str = "fluid",
    connection: sqlite3.Connection | None = None,
    require_current_version: bool = False,
    require_linked_inputs: bool = True,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Verify a persisted Studio geometry generation and inspect its STEP faces in isolation."""
    _require_expected_unit(expected_unit)
    generation = verify_studio_geometry_generation(
        workspace_id,
        simulation_run_id,
        connection=connection,
        require_current_version=require_current_version,
        require_linked_inputs=require_linked_inputs,
    )
    inspected = list_step_faces(
        generation.step_path,
        expected_step_sha256=generation.step_sha256,
        expected_unit=expected_unit,
        domain_id=domain_id,
        root_dir=generation.trusted_root,
        timeout_seconds=timeout_seconds,
    )
    return {**inspected, "generation": generation.summary()}


def _measure_verified_step_file(
    step_path: Path,
    *,
    selection: FluidDomainSelection,
    provenance: MeasurementProvenance,
    root_dir: Path | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> FluidMeasurementRecord:
    expected_length_m_factor = _require_expected_unit(selection.expected_unit)
    if provenance.selection_digest != selection.digest():
        raise FluidMeasurementError(
            "selection_digest_mismatch",
            "Provenance selection_digest does not match the explicit fluid domain selection.",
        )
    pinned_sha = _hash_pinned_step_file(step_path, provenance.step_sha256, root_dir=root_dir)

    request: dict[str, Any] = {
        "mode": "measure",
        "step_path": str(step_path),
        "expected_step_sha256": pinned_sha,
        "expected_unit": selection.expected_unit,
        "domain_id": selection.domain_id,
        "inlet_faces": list(selection.inlet_faces),
        "outlet_faces": list(selection.outlet_faces),
        "wall_faces": list(selection.wall_faces),
    }
    if root_dir is not None:
        request["root_dir"] = str(root_dir)
    response = _invoke_step_verifier(request, timeout_seconds=timeout_seconds)

    try:
        unit_conv = UnitConversionEvidence.model_validate(response["unit_conversion"])
        bore = StraightCircularBoreCheck.model_validate(response["straight_circular_bore"])
        summary = response["summary"]
        raw_faces = response["faces"]
        raw_measurements = response["measurements"]
    except (KeyError, ValidationError, TypeError) as exc:
        raise FluidMeasurementError("invalid_measurement", f"Verifier output violated typed contract: {exc}") from exc

    if unit_conv.expected_unit != selection.expected_unit or not math.isclose(
        unit_conv.length_to_m_factor, expected_length_m_factor, rel_tol=1e-12, abs_tol=0.0
    ):
        raise FluidMeasurementError("step_unit_mismatch", "Verifier unit conversion does not match expected unit.")

    role_of: dict[str, Literal["inlet", "outlet", "wall"]] = {}
    for fid in selection.inlet_faces:
        role_of[fid] = "inlet"
    for fid in selection.outlet_faces:
        role_of[fid] = "outlet"
    for fid in selection.wall_faces:
        role_of[fid] = "wall"

    face_details: list[FaceGeometryDetail] = []
    for item in raw_faces:
        fid = item.get("face_id")
        if fid not in role_of:
            raise FluidMeasurementError("missing_assignment", f"Verifier returned unassigned face {fid!r}.")
        try:
            face_details.append(FaceGeometryDetail(role=role_of[fid], **item))
        except (ValidationError, TypeError) as exc:
            raise FluidMeasurementError("invalid_measurement", f"Invalid face detail from verifier: {exc}") from exc

    if {f.face_id for f in face_details} != set(role_of):
        raise FluidMeasurementError("missing_assignment", "Verifier face set does not match the explicit face assignment.")

    # Independently re-sum raw face areas on the host for partition conservation only.
    inlet_details = [f for f in face_details if f.role == "inlet"]
    outlet_details = [f for f in face_details if f.role == "outlet"]
    wall_details = [f for f in face_details if f.role == "wall"]

    inlet_surface_area = sum(f.area_m2 for f in inlet_details)
    outlet_surface_area = sum(f.area_m2 for f in outlet_details)
    wetted_wall_area = sum(f.area_m2 for f in wall_details)
    total_surface = float(summary["total_surface_area_m2"])
    volume_m3 = float(summary["volume_m3"])

    for label, host_val, reported_val in (
        ("inlet_surface_area_m2", inlet_surface_area, raw_measurements.get("inlet_surface_area_m2")),
        ("outlet_surface_area_m2", outlet_surface_area, raw_measurements.get("outlet_surface_area_m2")),
        ("wetted_wall_area_m2", wetted_wall_area, raw_measurements.get("wetted_wall_area_m2")),
        ("fluid_volume_m3", volume_m3, raw_measurements.get("fluid_volume_m3")),
    ):
        if not _is_finite_number(reported_val) or not math.isclose(
            float(reported_val), host_val, rel_tol=1e-9, abs_tol=1e-15
        ):
            raise FluidMeasurementError("invalid_measurement", f"Host reconciliation failed for {label}.")

    expected_inlet_section = (
        inlet_details[0].area_m2 if len(inlet_details) == 1 and inlet_details[0].is_planar else None
    )
    expected_outlet_section = (
        outlet_details[0].area_m2 if len(outlet_details) == 1 and outlet_details[0].is_planar else None
    )
    for label, host_sec, reported_sec in (
        ("inlet_section_area_m2", expected_inlet_section, raw_measurements.get("inlet_section_area_m2")),
        ("outlet_section_area_m2", expected_outlet_section, raw_measurements.get("outlet_section_area_m2")),
    ):
        if host_sec is None:
            if reported_sec is not None:
                raise FluidMeasurementError("invalid_measurement", f"Host reconciliation failed for {label}.")
        elif not _is_finite_number(reported_sec) or not math.isclose(
            float(reported_sec), host_sec, rel_tol=1e-9, abs_tol=1e-15
        ):
            raise FluidMeasurementError("invalid_measurement", f"Host reconciliation failed for {label}.")

    if not math.isclose(
        inlet_surface_area + outlet_surface_area + wetted_wall_area,
        total_surface,
        rel_tol=DEFAULT_AREA_REL_TOL,
        abs_tol=1e-15,
    ):
        raise FluidMeasurementError("invalid_measurement", "Assigned face areas do not sum to total solid surface area.")

    geom_id = str(response["geometry_identity"])
    kernel_version = str(response["kernel_version"])
    common = {
        "method": STEP_VERIFICATION_METHOD,
        "geometry_identity": geom_id,
        "selected_domain": selection.domain_id,
        "provenance": provenance,
        "unit_conversion": unit_conv,
    }

    inlet_measure = _build_role_section_measure(
        role="inlet",
        face_details=inlet_details,
        assigned_ids=selection.inlet_faces,
        common=common,
    )
    outlet_measure = _build_role_section_measure(
        role="outlet",
        face_details=outlet_details,
        assigned_ids=selection.outlet_faces,
        common=common,
    )
    face_sections = sorted(
        (_build_face_section(f) for f in (*inlet_details, *outlet_details)),
        key=lambda s: (s.role, s.face_id),
    )
    wall_measure = TypedFluidMeasure(
        measure_id="wetted_wall_area",
        quantity_kind="wetted_wall_area",
        role="wall",
        status="verified",
        value=wetted_wall_area,
        unit="m2",
        face_identities=selection.wall_faces,
        measurement_basis=(
            "3D B-Rep surface area of explicitly assigned wall face(s) under the "
            "fully enclosed, fully wetted assumption; excludes inlet and outlet caps."
        ),
        **common,
    )
    volume_measure = TypedFluidMeasure(
        measure_id="fluid_volume",
        quantity_kind="fluid_volume",
        role="domain",
        status="verified",
        value=volume_m3,
        unit="m3",
        face_identities=tuple(sorted(role_of)),
        measurement_basis="Closed single-solid B-Rep volume of the declared fluid domain in SI m3.",
        **common,
    )
    if bore.verified:
        assert bore.radius_m is not None and bore.length_m is not None and bore.diameter_m is not None
        if inlet_measure.status != "verified" or outlet_measure.status != "verified":
            raise FluidMeasurementError(
                "invalid_measurement",
                "Verified straight circular bore requires verified single-face planar inlet and outlet sections.",
            )
        assert inlet_measure.value is not None and outlet_measure.value is not None
        reported_length = raw_measurements.get("flow_path_length_m")
        if not _is_finite_number(reported_length) or not math.isclose(
            float(reported_length), float(bore.length_m), rel_tol=1e-12, abs_tol=1e-15
        ):
            raise FluidMeasurementError("invalid_measurement", "Flow-path length disagreed with straight bore check.")
        expected_cap = math.pi * (bore.radius_m ** 2)
        expected_wall = 2.0 * math.pi * bore.radius_m * bore.length_m
        expected_vol = expected_cap * bore.length_m
        if (
            not math.isclose(inlet_measure.value, expected_cap, rel_tol=DEFAULT_AREA_REL_TOL, abs_tol=1e-15)
            or not math.isclose(outlet_measure.value, expected_cap, rel_tol=DEFAULT_AREA_REL_TOL, abs_tol=1e-15)
            or not math.isclose(wetted_wall_area, expected_wall, rel_tol=DEFAULT_AREA_REL_TOL, abs_tol=1e-15)
            or not math.isclose(volume_m3, expected_vol, rel_tol=DEFAULT_VOLUME_REL_TOL, abs_tol=1e-15)
            or not math.isclose(bore.diameter_m, 2.0 * bore.radius_m, rel_tol=1e-12, abs_tol=1e-15)
        ):
            raise FluidMeasurementError("invalid_measurement", "Host reconciliation failed for straight circular bore.")
        length_measure = TypedFluidMeasure(
            measure_id="flow_path_length",
            quantity_kind="flow_path_length",
            role="flow_path",
            status="verified",
            value=bore.length_m,
            unit="m",
            plane_origin_m=bore.axis_origin_m,
            outward_normal=bore.axis_direction,
            face_identities=tuple(sorted((*selection.inlet_faces, *selection.outlet_faces, *selection.wall_faces))),
            measurement_basis=(
                "Center-to-center distance between verified parallel circular inlet and outlet caps "
                "connected by a coaxial constant-radius cylindrical wall."
            ),
            **common,
        )
    else:
        length_measure = TypedFluidMeasure(
            measure_id="flow_path_length",
            quantity_kind="flow_path_length",
            role="flow_path",
            status="unavailable",
            value=None,
            unit="m",
            unavailable_code=bore.code,
            unavailable_reason=bore.reason,
            face_identities=tuple(sorted((*selection.inlet_faces, *selection.outlet_faces))),
            measurement_basis=(
                "Flow-path length is reported only for a host-verified straight constant circular bore; "
                "bounding-box extent is never substituted."
            ),
            **common,
        )

    tolerances = {
        "linear_rel_tol": DEFAULT_LINEAR_REL_TOL,
        "area_rel_tol": DEFAULT_AREA_REL_TOL,
        "volume_rel_tol": DEFAULT_VOLUME_REL_TOL,
        "normal_tol": DEFAULT_NORMAL_TOL,
        "abs_length_tol_m": DEFAULT_ABS_LENGTH_TOL_M,
    }
    assumptions = (
        "Single closed solid explicitly declared as a fully enclosed, fully wetted fluid domain.",
        "Every solid face is explicitly assigned to inlet, outlet, or wall; no free surfaces.",
        "Cross-sectional area is reported per single planar face with verified plane origin and outward normal.",
        "Provenance was verified against a persisted published Studio geometry generation and linked inputs.",
        "STEP bytes were verified in a separate process without executing authored source.",
        "Worker-reported facts and ports are excluded from accepted measurements.",
    )
    partial = {
        "schema_version": MEASUREMENT_SCHEMA_VERSION,
        "method": STEP_VERIFICATION_METHOD,
        "geometry_identity": geom_id,
        "kernel_version": kernel_version,
        "selected_domain": selection.model_dump(mode="json"),
        "provenance": provenance.model_dump(mode="json"),
        "unit_conversion": unit_conv.model_dump(mode="json"),
        "solid_count": 1,
        "shell_count": 1,
        "total_surface_area_m2": total_surface,
        "bbox_min_m": list(summary["bbox_min_m"]),
        "bbox_max_m": list(summary["bbox_max_m"]),
        "faces": [item.model_dump(mode="json") for item in sorted(face_details, key=lambda f: f.face_id)],
        "face_sections": [item.model_dump(mode="json") for item in face_sections],
        "straight_circular_bore": bore.model_dump(mode="json"),
        "inlet_area": inlet_measure.model_dump(mode="json"),
        "outlet_area": outlet_measure.model_dump(mode="json"),
        "wetted_wall_area": wall_measure.model_dump(mode="json"),
        "fluid_volume": volume_measure.model_dump(mode="json"),
        "flow_path_length": length_measure.model_dump(mode="json"),
        "assumptions": list(assumptions),
        "tolerances": tolerances,
    }
    return FluidMeasurementRecord.model_validate({**partial, "record_digest": _sha256_json(partial)})


def measure_generation_fluid(
    workspace_id: str,
    simulation_run_id: str,
    *,
    selection: FluidDomainSelection | dict[str, Any],
    connection: sqlite3.Connection | None = None,
    require_current_version: bool = True,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> FluidMeasurementRecord:
    """Measure a persisted published Studio geometry generation with host-derived provenance."""
    validated_selection = validate_domain_selection(selection)
    generation = verify_studio_geometry_generation(
        workspace_id,
        simulation_run_id,
        connection=connection,
        require_current_version=require_current_version,
        require_linked_inputs=True,
    )
    provenance = generation.to_provenance(validated_selection.digest())
    return _measure_verified_step_file(
        generation.step_path,
        selection=validated_selection,
        provenance=provenance,
        root_dir=generation.trusted_root,
        timeout_seconds=timeout_seconds,
    )


def measure_fluid_step(
    step_path: Path,
    *,
    selection: FluidDomainSelection | dict[str, Any],
    provenance: MeasurementProvenance,
    connection: sqlite3.Connection | None = None,
    require_current_version: bool = True,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> FluidMeasurementRecord:
    """Verify caller provenance and STEP path against persisted Studio state, then measure."""
    validated_selection = validate_domain_selection(selection)
    _require_expected_unit(validated_selection.expected_unit)
    if provenance.selection_digest != validated_selection.digest():
        raise FluidMeasurementError(
            "selection_digest_mismatch",
            "Provenance selection_digest does not match the explicit fluid domain selection.",
        )
    generation = verify_studio_geometry_generation(
        provenance.source_workspace_id,
        provenance.source_run_id,
        connection=connection,
        require_current_version=require_current_version,
        require_linked_inputs=True,
    )
    if step_path != generation.step_path:
        raise FluidMeasurementError(
            "step_path_mismatch",
            "Supplied STEP path does not belong to the verified Studio geometry generation.",
        )
    expected_provenance = generation.to_provenance(validated_selection.digest())
    if provenance != expected_provenance:
        raise FluidMeasurementError(
            "provenance_mismatch",
            "Supplied provenance does not match the persisted published Studio geometry generation.",
        )
    return _measure_verified_step_file(
        generation.step_path,
        selection=validated_selection,
        provenance=expected_provenance,
        root_dir=generation.trusted_root,
        timeout_seconds=timeout_seconds,
    )


def check_measurement_currency(
    workspace_id: str,
    record: FluidMeasurementRecord,
    *,
    connection: sqlite3.Connection | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> GenerationMeasurementCurrency:
    """Recompute reference integrity, pinned STEP measurements, linked inputs, and version currency."""
    if not record.digest_valid():
        return GenerationMeasurementCurrency(
            valid=False,
            current=False,
            stale=True,
            superseded=False,
            rebind_available=False,
            reasons=("record_digest_mismatch",),
        )
    if record.provenance.selection_digest != record.selected_domain.digest():
        return GenerationMeasurementCurrency(
            valid=False,
            current=False,
            stale=True,
            superseded=False,
            rebind_available=False,
            reasons=("selection_digest_mismatch",),
        )
    if record.provenance.source_workspace_id != workspace_id:
        return GenerationMeasurementCurrency(
            valid=False,
            current=False,
            stale=True,
            superseded=False,
            rebind_available=False,
            reasons=("workspace_mismatch",),
        )
    try:
        generation = verify_studio_geometry_generation(
            workspace_id,
            record.provenance.source_run_id,
            connection=connection,
            require_current_version=False,
            require_linked_inputs=False,
        )
    except FluidMeasurementError as exc:
        return GenerationMeasurementCurrency(
            valid=False,
            current=False,
            stale=True,
            superseded=False,
            rebind_available=False,
            reasons=(exc.code,),
            detail={"message": exc.message, **exc.detail},
        )
    expected_provenance = generation.to_provenance(record.selected_domain.digest())
    if record.provenance != expected_provenance:
        return GenerationMeasurementCurrency(
            valid=False,
            current=False,
            stale=True,
            superseded=generation.superseded,
            rebind_available=bool(generation.newer_run_ids),
            newer_run_ids=generation.newer_run_ids,
            reasons=("provenance_mismatch",),
        )
    try:
        fresh_selection = validate_domain_selection(record.selected_domain.model_dump(mode="json"))
        fresh = _measure_verified_step_file(
            generation.step_path,
            selection=fresh_selection,
            provenance=expected_provenance,
            root_dir=generation.trusted_root,
            timeout_seconds=timeout_seconds,
        )
    except FluidMeasurementError as exc:
        return GenerationMeasurementCurrency(
            valid=False,
            current=False,
            stale=True,
            superseded=generation.superseded,
            rebind_available=bool(generation.newer_run_ids),
            newer_run_ids=generation.newer_run_ids,
            reasons=(exc.code,),
            detail={"message": exc.message, **exc.detail},
        )
    record_dump = record.model_dump(mode="json")
    fresh_dump = fresh.model_dump(mode="json")
    if record_dump != fresh_dump or record.record_digest != fresh.record_digest:
        mismatched_fields = sorted(
            key for key in set(record_dump) | set(fresh_dump) if record_dump.get(key) != fresh_dump.get(key)
        )
        if record.record_digest != fresh.record_digest and "record_digest" not in mismatched_fields:
            mismatched_fields.append("record_digest")
            mismatched_fields.sort()
        return GenerationMeasurementCurrency(
            valid=False,
            current=False,
            stale=True,
            superseded=generation.superseded,
            rebind_available=bool(generation.newer_run_ids),
            newer_run_ids=generation.newer_run_ids,
            reasons=("measurement_mismatch",),
            detail={"mismatched_fields": mismatched_fields},
        )
    reasons: list[str] = []
    detail: dict[str, Any] = {}
    if generation.superseded:
        reasons.append("source_version_superseded")
    if not generation.linked_inputs_usable:
        reasons.append("linked_parameter_unusable")
        if generation.linked_inputs_reason:
            detail["linked_inputs_reason"] = generation.linked_inputs_reason
    stale = bool(reasons)
    return GenerationMeasurementCurrency(
        valid=True,
        current=not stale,
        stale=stale,
        superseded=generation.superseded,
        rebind_available=bool(generation.newer_run_ids),
        newer_run_ids=generation.newer_run_ids,
        reasons=tuple(reasons),
        detail=detail,
    )


def verify_pipe_inner_diameter(
    workspace_id: str,
    record: FluidMeasurementRecord,
    inner_diameter_m: float,
    *,
    connection: sqlite3.Connection | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> GenerationMeasurementCurrency:
    """Confirm a consumer's circular inner diameter matches a pinned, fresh bore measurement.

    Always re-verifies the record against persisted Studio state and the pinned STEP file via
    ``check_measurement_currency``, uses the fixed trusted ``DEFAULT_AREA_REL_TOL``, and never
    substitutes an equivalent or hydraulic diameter for a non-circular or tapered domain.
    """
    if not record.digest_valid():
        raise FluidMeasurementError(
            "record_digest_mismatch",
            "Measurement record digest is invalid; refusing consumer verification.",
        )
    if not _is_finite_number(inner_diameter_m):
        raise FluidMeasurementError("non_finite_value", "inner_diameter_m must be a finite positive number.")
    diameter = float(inner_diameter_m)
    if diameter <= 0.0:
        raise FluidMeasurementError("non_finite_value", "inner_diameter_m must be a finite positive number.")
    try:
        expected_area = math.pi * (diameter * diameter) / 4.0
    except OverflowError as exc:
        raise FluidMeasurementError(
            "non_finite_value",
            "Computed circular cross-sectional area overflowed for inner_diameter_m.",
        ) from exc
    if not math.isfinite(expected_area) or expected_area <= 0.0:
        raise FluidMeasurementError(
            "non_finite_value",
            "Computed circular cross-sectional area is not finite and positive for inner_diameter_m.",
        )

    currency = check_measurement_currency(
        workspace_id,
        record,
        connection=connection,
        timeout_seconds=timeout_seconds,
    )
    if not currency.valid or not currency.current or currency.stale:
        code = currency.reasons[0] if currency.reasons else "measurement_not_current"
        reason_text = ", ".join(currency.reasons) or "not current"
        raise FluidMeasurementError(
            code,
            f"Measurement record is not valid and current for workspace {workspace_id!r}: {reason_text}.",
            detail={
                "valid": currency.valid,
                "current": currency.current,
                "stale": currency.stale,
                "superseded": currency.superseded,
                "reasons": list(currency.reasons),
                **currency.detail,
            },
        )

    if (
        not record.straight_circular_bore.verified
        or record.flow_path_length.status != "verified"
        or record.inlet_area.status != "verified"
        or record.outlet_area.status != "verified"
    ):
        raise FluidMeasurementError(
            "straight_bore_required",
            "Straight constant circular bore verification is required before matching inner_diameter.",
        )

    area_rel_tol = DEFAULT_AREA_REL_TOL
    for measure in (record.inlet_area, record.outlet_area):
        if measure.value is None or not _is_finite_number(measure.value) or float(measure.value) <= 0.0:
            raise FluidMeasurementError(
                "non_finite_value",
                f"Verified {measure.measure_id} area must be a finite positive number.",
            )
        actual_area = float(measure.value)
        diff = abs(actual_area - expected_area)
        allowed = area_rel_tol * max(expected_area, actual_area)
        if not math.isfinite(diff) or not math.isfinite(allowed):
            raise FluidMeasurementError(
                "non_finite_value",
                f"Tolerance check overflowed for {measure.measure_id}.",
            )
        if diff > allowed:
            raise FluidMeasurementError(
                "diameter_mismatch",
                f"Consumer inner_diameter ({diameter:.6g} m, area {expected_area:.6g} m2) "
                f"disagrees with verified {measure.measure_id} ({actual_area:.6g} m2).",
                detail={
                    "measure_id": measure.measure_id,
                    "expected_area_m2": expected_area,
                    "actual_area_m2": actual_area,
                    "area_rel_tol": area_rel_tol,
                },
            )
    return currency
