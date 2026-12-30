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
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.modules.bluecad.cfd_pipe.region_mapping import RegionMappingError, metres_per_unit

STEP_VERIFICATION_METHOD = "studio_host_step_ocp_v1"
MEASUREMENT_SCHEMA_VERSION = "studio_fluid_measurements_v1"
DOMAIN_SELECTION_VERSION = "studio_fluid_domain_v1"
FLOW_MODEL_ENCLOSED_WETTED = "fully_enclosed_fully_wetted"

MAX_STEP_BYTES = 64 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_LINEAR_REL_TOL = 1e-6
DEFAULT_AREA_REL_TOL = 1e-5
DEFAULT_VOLUME_REL_TOL = 1e-5
DEFAULT_NORMAL_TOL = 1e-6
DEFAULT_ABS_LENGTH_TOL_M = 1e-9

_SUPPORTED_EXPECTED_UNITS = ("mm", "m")
_VERIFIER_SCRIPT = Path(__file__).with_name("step_verifier.py").resolve()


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
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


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


def _hash_pinned_step_file(step_path: Path, expected_step_sha256: str) -> str:
    if not isinstance(expected_step_sha256, str) or len(expected_step_sha256) != 64:
        raise FluidMeasurementError("step_hash_mismatch", "Expected STEP SHA-256 must be a 64-char hex digest.")
    try:
        fd = os.open(step_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise FluidMeasurementError("step_file_invalid", f"STEP file cannot be opened safely: {exc}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise FluidMeasurementError("step_file_invalid", "STEP path must be a regular file.")
        if info.st_size == 0:
            raise FluidMeasurementError("step_file_invalid", "STEP file is empty.")
        if info.st_size > MAX_STEP_BYTES:
            raise FluidMeasurementError("step_file_invalid", f"STEP file exceeds {MAX_STEP_BYTES} byte limit.")
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(fd, min(1 << 20, MAX_STEP_BYTES + 1 - total))
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
            if total > MAX_STEP_BYTES:
                raise FluidMeasurementError("step_file_invalid", f"STEP file exceeds {MAX_STEP_BYTES} byte limit.")
    finally:
        os.close(fd)
    actual = digest.hexdigest()
    if actual != expected_step_sha256:
        raise FluidMeasurementError(
            "step_hash_mismatch",
            "STEP file SHA-256 does not match the pinned digest.",
            detail={"expected_sha256": expected_step_sha256, "actual_sha256": actual},
        )
    return actual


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
    """Source identity and integrity pins bound to a host-verified measurement."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_workspace_id: str = Field(min_length=1)
    source_run_id: str = Field(min_length=1)
    source_version_id: str = Field(min_length=1)
    source_model_spec_id: str | None = None
    step_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    selection_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    source_contract_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    source_code_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    worker_hints_used: Literal[False] = False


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
        if self.circle_radius_m is not None and (not _is_finite_number(self.circle_radius_m) or self.circle_radius_m <= 0.0):
            raise ValueError("circle_radius_m must be finite and positive.")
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
        else:
            if self.value is not None:
                raise ValueError("Unavailable measure must have value=None.")
            if not self.unavailable_reason or not self.unavailable_code:
                raise ValueError("Unavailable measure must explain why it is unavailable.")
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


def _invoke_step_verifier(request: dict[str, Any], *, timeout_seconds: float) -> dict[str, Any]:
    if not _VERIFIER_SCRIPT.is_file():
        raise FluidMeasurementError("verifier_unavailable", "Standalone STEP verifier script is missing.")
    try:
        request_text = _canonical_json(request)
    except (TypeError, ValueError) as exc:
        raise FluidMeasurementError("invalid_request", f"Verifier request is not canonical JSON: {exc}") from exc
    try:
        proc = subprocess.run(
            [sys.executable, "-I", str(_VERIFIER_SCRIPT)],
            input=request_text,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            env={},
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise FluidMeasurementError("worker_timeout", f"STEP verifier timed out after {timeout_seconds}s.") from exc
    except OSError as exc:
        raise FluidMeasurementError("verifier_unavailable", f"Failed to launch STEP verifier: {exc}") from exc

    stdout = (proc.stdout or "").strip()
    if not stdout:
        stderr = (proc.stderr or "").strip()[:500]
        raise FluidMeasurementError("worker_failed", f"STEP verifier produced no output (exit {proc.returncode}): {stderr}")
    try:
        response = json.loads(stdout, parse_constant=lambda _: float("nan"))
    except (ValueError, RecursionError) as exc:
        raise FluidMeasurementError("worker_failed", "STEP verifier returned malformed JSON.") from exc
    if not isinstance(response, dict) or not _check_all_finite(response):
        raise FluidMeasurementError("non_finite_value", "STEP verifier returned non-finite or non-object JSON.")

    if not response.get("ok"):
        err = response.get("error") if isinstance(response.get("error"), dict) else {}
        code = str(err.get("code") or "worker_failed")
        message = str(err.get("message") or f"STEP verifier failed with exit code {proc.returncode}.")
        identities = err.get("identities") if isinstance(err.get("identities"), list) else []
        detail = err.get("detail") if isinstance(err.get("detail"), dict) else {}
        raise FluidMeasurementError(code, message, identities=identities, detail=detail)

    if proc.returncode != 0:
        raise FluidMeasurementError("worker_failed", f"STEP verifier exited with status {proc.returncode}.")
    return response


def list_step_faces(
    step_path: Path,
    *,
    expected_step_sha256: str,
    expected_unit: Literal["mm", "m"],
    domain_id: str = "fluid",
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Inspect a hash-pinned STEP file in an isolated process and return its face catalogue."""
    _require_expected_unit(expected_unit)
    pinned_sha = _hash_pinned_step_file(step_path, expected_step_sha256)
    return _invoke_step_verifier(
        {
            "mode": "inspect",
            "step_path": str(step_path.resolve()),
            "expected_step_sha256": pinned_sha,
            "expected_unit": expected_unit,
            "domain_id": domain_id,
        },
        timeout_seconds=timeout_seconds,
    )


def _cap_plane_metadata(face_details: list[FaceGeometryDetail]) -> tuple[tuple[float, float, float] | None, tuple[float, float, float] | None]:
    """Return plane origin and outward normal only for a single planar cap face."""
    if len(face_details) != 1 or not face_details[0].is_planar:
        return None, None
    return face_details[0].plane_origin_m, face_details[0].outward_normal


def measure_fluid_step(
    step_path: Path,
    *,
    selection: FluidDomainSelection | dict[str, Any],
    provenance: MeasurementProvenance,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> FluidMeasurementRecord:
    """Independently verify a hash-pinned STEP solid and return typed fluid measurements."""
    validated_selection = validate_domain_selection(selection)
    _require_expected_unit(validated_selection.expected_unit)
    if provenance.selection_digest != validated_selection.digest():
        raise FluidMeasurementError(
            "selection_digest_mismatch",
            "Provenance selection_digest does not match the explicit fluid domain selection.",
        )
    pinned_sha = _hash_pinned_step_file(step_path, provenance.step_sha256)

    response = _invoke_step_verifier(
        {
            "mode": "measure",
            "step_path": str(step_path.resolve()),
            "expected_step_sha256": pinned_sha,
            "expected_unit": validated_selection.expected_unit,
            "domain_id": validated_selection.domain_id,
            "inlet_faces": list(validated_selection.inlet_faces),
            "outlet_faces": list(validated_selection.outlet_faces),
            "wall_faces": list(validated_selection.wall_faces),
        },
        timeout_seconds=timeout_seconds,
    )

    try:
        unit_conv = UnitConversionEvidence.model_validate(response["unit_conversion"])
        bore = StraightCircularBoreCheck.model_validate(response["straight_circular_bore"])
        summary = response["summary"]
        raw_faces = response["faces"]
        raw_measurements = response["measurements"]
    except (KeyError, ValidationError, TypeError) as exc:
        raise FluidMeasurementError("invalid_measurement", f"Verifier output violated typed contract: {exc}") from exc

    if unit_conv.expected_unit != validated_selection.expected_unit:
        raise FluidMeasurementError("step_unit_mismatch", "Verifier unit conversion does not match expected unit.")

    role_of: dict[str, Literal["inlet", "outlet", "wall"]] = {}
    for fid in validated_selection.inlet_faces:
        role_of[fid] = "inlet"
    for fid in validated_selection.outlet_faces:
        role_of[fid] = "outlet"
    for fid in validated_selection.wall_faces:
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

    # Independently re-sum face areas on the host to reject any tampered/inconsistent verifier totals.
    inlet_details = [f for f in face_details if f.role == "inlet"]
    outlet_details = [f for f in face_details if f.role == "outlet"]
    wall_details = [f for f in face_details if f.role == "wall"]

    inlet_area = sum(f.area_m2 for f in inlet_details)
    outlet_area = sum(f.area_m2 for f in outlet_details)
    wetted_wall_area = sum(f.area_m2 for f in wall_details)
    total_surface = float(summary["total_surface_area_m2"])
    volume_m3 = float(summary["volume_m3"])

    for label, host_val, reported_val in (
        ("inlet_area_m2", inlet_area, raw_measurements.get("inlet_area_m2")),
        ("outlet_area_m2", outlet_area, raw_measurements.get("outlet_area_m2")),
        ("wetted_wall_area_m2", wetted_wall_area, raw_measurements.get("wetted_wall_area_m2")),
        ("fluid_volume_m3", volume_m3, raw_measurements.get("fluid_volume_m3")),
    ):
        if not _is_finite_number(reported_val) or not math.isclose(
            float(reported_val), host_val, rel_tol=1e-9, abs_tol=1e-15
        ):
            raise FluidMeasurementError("invalid_measurement", f"Host reconciliation failed for {label}.")

    if not math.isclose(inlet_area + outlet_area + wetted_wall_area, total_surface, rel_tol=DEFAULT_AREA_REL_TOL, abs_tol=1e-15):
        raise FluidMeasurementError("invalid_measurement", "Assigned face areas do not sum to total solid surface area.")

    geom_id = str(response["geometry_identity"])
    kernel_version = str(response["kernel_version"])
    inlet_origin, inlet_normal = _cap_plane_metadata(inlet_details)
    outlet_origin, outlet_normal = _cap_plane_metadata(outlet_details)

    common = {
        "method": STEP_VERIFICATION_METHOD,
        "geometry_identity": geom_id,
        "selected_domain": validated_selection.domain_id,
        "provenance": provenance,
        "unit_conversion": unit_conv,
    }

    inlet_measure = TypedFluidMeasure(
        measure_id="inlet_area",
        quantity_kind="cross_sectional_area",
        role="inlet",
        status="verified",
        value=inlet_area,
        unit="m2",
        plane_origin_m=inlet_origin,
        outward_normal=inlet_normal,
        face_identities=validated_selection.inlet_faces,
        measurement_basis="3D B-Rep surface area of explicitly assigned inlet face(s) in SI m2.",
        **common,
    )
    outlet_measure = TypedFluidMeasure(
        measure_id="outlet_area",
        quantity_kind="cross_sectional_area",
        role="outlet",
        status="verified",
        value=outlet_area,
        unit="m2",
        plane_origin_m=outlet_origin,
        outward_normal=outlet_normal,
        face_identities=validated_selection.outlet_faces,
        measurement_basis="3D B-Rep surface area of explicitly assigned outlet face(s) in SI m2.",
        **common,
    )
    wall_measure = TypedFluidMeasure(
        measure_id="wetted_wall_area",
        quantity_kind="wetted_wall_area",
        role="wall",
        status="verified",
        value=wetted_wall_area,
        unit="m2",
        face_identities=validated_selection.wall_faces,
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
        reported_length = raw_measurements.get("flow_path_length_m")
        if not _is_finite_number(reported_length) or not math.isclose(
            float(reported_length), float(bore.length_m), rel_tol=1e-12, abs_tol=1e-15
        ):
            raise FluidMeasurementError("invalid_measurement", "Flow-path length disagreed with straight bore check.")
        expected_cap = math.pi * (bore.radius_m ** 2)
        expected_wall = 2.0 * math.pi * bore.radius_m * bore.length_m
        expected_vol = expected_cap * bore.length_m
        if (
            not math.isclose(inlet_area, expected_cap, rel_tol=DEFAULT_AREA_REL_TOL, abs_tol=1e-15)
            or not math.isclose(outlet_area, expected_cap, rel_tol=DEFAULT_AREA_REL_TOL, abs_tol=1e-15)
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
            face_identities=tuple(sorted((*validated_selection.inlet_faces, *validated_selection.outlet_faces, *validated_selection.wall_faces))),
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
            face_identities=tuple(sorted((*validated_selection.inlet_faces, *validated_selection.outlet_faces))),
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
        "STEP bytes were verified in a separate process without executing authored source.",
        "Worker-reported facts and ports are excluded from accepted measurements.",
    )
    partial = {
        "schema_version": MEASUREMENT_SCHEMA_VERSION,
        "method": STEP_VERIFICATION_METHOD,
        "geometry_identity": geom_id,
        "kernel_version": kernel_version,
        "selected_domain": validated_selection.model_dump(mode="json"),
        "provenance": provenance.model_dump(mode="json"),
        "unit_conversion": unit_conv.model_dump(mode="json"),
        "solid_count": 1,
        "shell_count": 1,
        "total_surface_area_m2": total_surface,
        "bbox_min_m": list(summary["bbox_min_m"]),
        "bbox_max_m": list(summary["bbox_max_m"]),
        "faces": [item.model_dump(mode="json") for item in sorted(face_details, key=lambda f: f.face_id)],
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


def verify_pipe_inner_diameter(
    record: FluidMeasurementRecord,
    inner_diameter_m: float,
    *,
    area_rel_tol: float = DEFAULT_AREA_REL_TOL,
) -> None:
    """Confirm a consumer's circular inner diameter matches both verified bore end sections.

    Never substitutes an equivalent or hydraulic diameter for a non-circular or tapered domain.
    """
    if not record.straight_circular_bore.verified or record.flow_path_length.status != "verified":
        raise FluidMeasurementError(
            "straight_bore_required",
            "Straight constant circular bore verification is required before matching inner_diameter.",
        )
    if not _is_finite_number(inner_diameter_m) or float(inner_diameter_m) <= 0.0:
        raise FluidMeasurementError("non_finite_value", "inner_diameter_m must be a finite positive number.")
    expected_area = math.pi * (float(inner_diameter_m) ** 2) / 4.0
    for measure in (record.inlet_area, record.outlet_area):
        assert measure.value is not None
        allowed = area_rel_tol * max(expected_area, measure.value)
        if abs(measure.value - expected_area) > allowed:
            raise FluidMeasurementError(
                "diameter_mismatch",
                f"Consumer inner_diameter ({inner_diameter_m:.6g} m, area {expected_area:.6g} m2) "
                f"disagrees with verified {measure.measure_id} ({measure.value:.6g} m2).",
                detail={
                    "measure_id": measure.measure_id,
                    "expected_area_m2": expected_area,
                    "actual_area_m2": measure.value,
                    "area_rel_tol": area_rel_tol,
                },
            )
