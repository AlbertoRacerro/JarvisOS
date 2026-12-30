"""Spec 519 host measurement slice: independent STEP verification, typed provenance, and adversarial tests."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import build123d as bd
import pytest
from pydantic import ValidationError

from app.core.bootstrap import initialize_storage
from app.core.config import get_settings
from app.core.database import open_sqlite_connection
from app.modules.runner.safety import model_implementation_root, run_root
from app.modules.studio import fluid_measurements as fm
from app.modules.studio import geometry as studio_geometry
from app.modules.studio import service as studio_service
from app.modules.studio_runtime import runtime


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass
class _SeededGeneration:
    workspace_id: str
    run_id: str
    model_spec_id: str
    version_id: str
    source_path: Path
    source_sha256: str
    contract: dict[str, Any]
    contract_sha256: str
    input_payload: dict[str, Any]
    input_digest: str
    step_path: Path
    step_sha256: str
    glb_path: Path
    stl_path: Path
    parameter_id: str | None = None

    def make_provenance(self, selection: fm.FluidDomainSelection) -> fm.MeasurementProvenance:
        return fm.MeasurementProvenance(
            source_workspace_id=self.workspace_id,
            source_run_id=self.run_id,
            source_version_id=self.version_id,
            source_model_spec_id=self.model_spec_id,
            step_sha256=self.step_sha256,
            input_digest=self.input_digest,
            selection_digest=selection.digest(),
            source_contract_sha256=self.contract_sha256,
            source_code_sha256=self.source_sha256,
        )


def _ensure_storage(workspace_id: str = "main") -> None:
    initialize_storage(seed_default=True)
    if workspace_id != "main":
        with open_sqlite_connection() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO workspaces (id, name, slug, status, created_at, updated_at)
                   VALUES (?, ?, ?, 'active', '2026-10-15T00:00:00Z', '2026-10-15T00:00:00Z')""",
                (workspace_id, workspace_id, workspace_id),
            )
            conn.commit()


def _seed_generation(
    step_bytes: bytes,
    *,
    workspace_id: str = "main",
    unit: str = "mm",
    radius: float = 10.0,
    length: float = 100.0,
    status: str = "succeeded",
    model_spec_id: str | None = None,
    version_id: str | None = None,
    link_parameter: bool = False,
) -> _SeededGeneration:
    _ensure_storage(workspace_id)
    now = "2026-10-15T00:00:00Z"
    model_spec_id = model_spec_id or str(uuid4())
    version_id = version_id or str(uuid4())
    run_id = str(uuid4())
    source_artifact_id = str(uuid4())
    param_id: str | None = str(uuid4()) if link_parameter else None

    contract: dict[str, Any] = {
        "category": "geometry",
        "inputs": [
            {"name": "radius", "label": "Radius", "unit": unit, "description": "Domain radius"},
            {"name": "length", "label": "Length", "unit": unit, "description": "Domain length"},
        ],
    }
    contract_json = json.dumps(contract, sort_keys=True, separators=(",", ":"))
    contract_sha = _sha256_bytes(contract_json.encode("utf-8"))

    source = b"import build123d as bd\ndef main(inputs): return bd.Cylinder(inputs['radius'], inputs['length'])\n"
    source_sha = _sha256_bytes(source)
    source_path = model_implementation_root(workspace_id) / version_id / "studio_geometry.py"
    source_path.parent.mkdir(parents=True, exist_ok=True)
    source_path.write_bytes(source)

    radius_entry: dict[str, Any] = {"value": radius, "unit": unit}
    if param_id is not None:
        radius_entry["source_parameter_id"] = param_id
        radius_entry["source_parameter_updated_at"] = now
    input_payload: dict[str, Any] = {
        "radius": radius_entry,
        "length": {"value": length, "unit": unit},
    }
    input_json = json.dumps(input_payload, sort_keys=True, separators=(",", ":"))
    input_digest = fm.compute_input_digest(input_payload)

    geom_dir = run_root(workspace_id, run_id) / "geometry"
    geom_dir.mkdir(parents=True, exist_ok=True)
    artifact_bytes = {
        "model.step": step_bytes,
        "model.glb": b"glTF" + b"\x02\x00\x00\x00" + b"\x0c\x00\x00\x00",
        "model.stl": b"solid test\nendsolid test\n",
    }
    paths: dict[str, Path] = {}
    for name, data in artifact_bytes.items():
        p = geom_dir / name
        p.write_bytes(data)
        paths[name] = p

    with open_sqlite_connection() as conn:
        if param_id is not None:
            conn.execute(
                """INSERT INTO parameters
                   (id, workspace_id, name, value, unit, status, lifecycle_state, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, 'canonical', 'active', ?, ?)""",
                (param_id, workspace_id, f"r_{param_id[:6]}", radius, unit, now, now),
            )
        conn.execute(
            """INSERT OR IGNORE INTO model_specs
               (id, workspace_id, title, engineering_question, status, created_at, updated_at)
               VALUES (?, ?, 'Fluid Bore', 'Measure bore?', 'published', ?, ?)""",
            (model_spec_id, workspace_id, now, now),
        )
        conn.execute(
            """INSERT OR IGNORE INTO studio_drafts
               (model_spec_id, workspace_id, contract_json, source, source_sha256, contract_sha256, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (model_spec_id, workspace_id, contract_json, source.decode("utf-8"), source_sha, contract_sha, now, now),
        )
        conn.execute(
            """INSERT INTO artifacts
               (id, workspace_id, filename, stored_path, artifact_type, sha256, source_ref, status, created_at)
               VALUES (?, ?, 'studio_geometry.py', ?, 'python_script', ?, ?, 'registered', ?)""",
            (source_artifact_id, workspace_id, str(source_path), source_sha, f"model_spec:{model_spec_id}", now),
        )
        conn.execute(
            """INSERT INTO model_versions
               (id, workspace_id, model_spec_id, version_label, implementation_artifact_id, implementation_kind, status, created_at)
               VALUES (?, ?, ?, 'Fluid Bore v1', ?, 'studio_geometry_v1', 'published', ?)""",
            (version_id, workspace_id, model_spec_id, source_artifact_id, now),
        )
        conn.execute(
            """INSERT INTO studio_published_versions
               (version_id, model_spec_id, contract_json, source_sha256, contract_sha256, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (version_id, model_spec_id, contract_json, source_sha, contract_sha, now),
        )
        conn.execute(
            """INSERT INTO simulation_runs
               (id, workspace_id, model_version_id, status, input_payload, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (run_id, workspace_id, version_id, status, input_json, now),
        )
        for name, data in artifact_bytes.items():
            art_id = str(uuid4())
            conn.execute(
                """INSERT INTO artifacts
                   (id, workspace_id, filename, stored_path, artifact_type, sha256, source_ref, status, created_at)
                   VALUES (?, ?, ?, ?, 'studio_geometry', ?, ?, 'registered', ?)""",
                (art_id, workspace_id, name, str(paths[name]), _sha256_bytes(data), f"simulation_run:{run_id}", now),
            )
            conn.execute(
                """INSERT INTO run_artifacts
                   (id, workspace_id, simulation_run_id, artifact_id, role, created_at)
                   VALUES (?, ?, ?, ?, 'studio_geometry', ?)""",
                (str(uuid4()), workspace_id, run_id, art_id, now),
            )
        conn.commit()

    return _SeededGeneration(
        workspace_id=workspace_id,
        run_id=run_id,
        model_spec_id=model_spec_id,
        version_id=version_id,
        source_path=source_path,
        source_sha256=source_sha,
        contract=contract,
        contract_sha256=contract_sha,
        input_payload=input_payload,
        input_digest=input_digest,
        step_path=paths["model.step"],
        step_sha256=_sha256_bytes(artifact_bytes["model.step"]),
        glb_path=paths["model.glb"],
        stl_path=paths["model.stl"],
        parameter_id=param_id,
    )


def _export_step(shape: Any, path: Path) -> tuple[Path, str]:
    ok = bd.export_step(shape, str(path))
    assert ok, "STEP export failed"
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def _measure_via_studio(step_path: Path, selection: fm.FluidDomainSelection, *, unit: str | None = None) -> fm.FluidMeasurementRecord:
    gen = _seed_generation(step_path.read_bytes(), unit=unit or selection.expected_unit)
    return studio_service.measure_geometry_fluid(gen.workspace_id, gen.run_id, selection=selection)


def _select_cylinder_faces(inspected: dict[str, Any], *, expected_unit: str = "mm", domain_id: str = "bore") -> fm.FluidDomainSelection:
    faces = inspected["faces"]
    caps = sorted(
        (f for f in faces if f["is_planar"] and f["is_single_circle"]),
        key=lambda f: tuple(f["center_m"]),
    )
    walls = [f["face_id"] for f in faces if f["face_id"] not in {c["face_id"] for c in caps}]
    assert len(caps) == 2 and len(walls) >= 1, f"Unexpected cylinder face layout: {faces}"
    return fm.FluidDomainSelection(
        domain_id=domain_id,
        flow_model="fully_enclosed_fully_wetted",
        expected_unit=expected_unit,
        inlet_faces=(caps[0]["face_id"],),
        outlet_faces=(caps[1]["face_id"],),
        wall_faces=tuple(walls),
    )


def _replace_step_length_unit(text: str, replacement_block: str) -> str:
    """Replace the single LENGTH_UNIT entity line in a build123d STEP export."""
    pattern = re.compile(r"#(\d+)\s*=\s*\(\s*LENGTH_UNIT\(\)\s*NAMED_UNIT\(\*\)\s*SI_UNIT\(\.MILLI\.,\.METRE\.\)\s*\);")
    match = pattern.search(text)
    assert match is not None, "Expected build123d mm LENGTH_UNIT line not found"
    ent_num = match.group(1)
    return text[: match.start()] + replacement_block.format(n=ent_num) + text[match.end() :]


# --- Analytical verification tests ---------------------------------------------------------------


def test_straight_circular_bore_mm_analytical_and_provenance(tmp_path: Path) -> None:
    radius_mm = 10.0
    length_mm = 100.0
    step_path, sha = _export_step(bd.Cylinder(radius=radius_mm, height=length_mm), tmp_path / "bore.step")

    # Precomputed independently in SI metres.
    r_m = 0.010
    l_m = 0.100
    expected_section = math.pi * r_m * r_m
    expected_wall = 2.0 * math.pi * r_m * l_m
    expected_volume = expected_section * l_m

    gen = _seed_generation(step_path.read_bytes(), unit="mm", radius=radius_mm, length=length_mm)
    inspected = studio_service.inspect_geometry_faces(gen.workspace_id, gen.run_id, expected_unit="mm", domain_id="bore")
    assert inspected["unit_conversion"]["parsed_step_unit"] == "mm"
    assert inspected["unit_conversion"]["length_to_m_factor"] == pytest.approx(1e-3, rel=0, abs=0)
    assert inspected["unit_conversion"]["area_to_m2_factor"] == pytest.approx(1e-6, rel=0, abs=0)
    assert inspected["unit_conversion"]["volume_to_m3_factor"] == pytest.approx(1e-9, rel=0, abs=0)
    assert inspected["generation"]["simulation_run_id"] == gen.run_id
    assert inspected["generation"]["step_sha256"] == sha

    selection = _select_cylinder_faces(inspected, expected_unit="mm", domain_id="bore")
    prov = gen.make_provenance(selection)
    record = studio_service.measure_geometry_fluid(gen.workspace_id, gen.run_id, selection=selection)
    assert record == fm.measure_fluid_step(gen.step_path, selection=selection, provenance=prov)

    assert record.digest_valid() is True
    assert record.provenance.worker_hints_used is False
    assert record.provenance == prov
    assert record.method == fm.STEP_VERIFICATION_METHOD
    assert record.solid_count == 1 and record.shell_count == 1
    assert record.straight_circular_bore.verified is True
    assert record.straight_circular_bore.diameter_m == pytest.approx(2.0 * r_m, rel=1e-9)
    assert record.straight_circular_bore.length_m == pytest.approx(l_m, rel=1e-9)

    # Distinct per-face inlet and outlet areas, excluding each other and wall.
    assert record.inlet_area.status == "verified"
    assert record.outlet_area.status == "verified"
    assert record.inlet_area.face_identities != record.outlet_area.face_identities
    assert record.inlet_area.value == pytest.approx(expected_section, rel=1e-9)
    assert record.outlet_area.value == pytest.approx(expected_section, rel=1e-9)
    assert record.inlet_area.unit == "m2" and record.outlet_area.unit == "m2"
    assert record.inlet_area.outward_normal == pytest.approx((0.0, 0.0, -1.0), abs=1e-9)
    assert record.outlet_area.outward_normal == pytest.approx((0.0, 0.0, 1.0), abs=1e-9)

    # Wetted wall area excludes inlet/outlet caps.
    assert record.wetted_wall_area.status == "verified"
    assert record.wetted_wall_area.value == pytest.approx(expected_wall, rel=1e-9)
    assert record.wetted_wall_area.unit == "m2"
    assert set(record.wetted_wall_area.face_identities).isdisjoint(record.inlet_area.face_identities)
    assert set(record.wetted_wall_area.face_identities).isdisjoint(record.outlet_area.face_identities)
    assert record.total_surface_area_m2 == pytest.approx(expected_wall + 2.0 * expected_section, rel=1e-9)
    assert record.wetted_wall_area.value < record.total_surface_area_m2

    # Fluid volume & flow-path length.
    assert record.fluid_volume.status == "verified"
    assert record.fluid_volume.value == pytest.approx(expected_volume, rel=1e-9)
    assert record.fluid_volume.unit == "m3"
    assert record.flow_path_length.status == "verified"
    assert record.flow_path_length.value == pytest.approx(l_m, rel=1e-9)
    assert record.flow_path_length.unit == "m"

    # Pipe inner_diameter check helper.
    curr = fm.verify_pipe_inner_diameter("main", record, 0.020)
    assert curr.valid is True and curr.current is True and curr.stale is False
    with pytest.raises(fm.FluidMeasurementError) as exc_info:
        fm.verify_pipe_inner_diameter("main", record, 0.021)
    assert exc_info.value.code == "diameter_mismatch"
    with pytest.raises(fm.FluidMeasurementError) as exc_nan:
        fm.verify_pipe_inner_diameter("main", record, float("nan"))
    assert exc_nan.value.code == "non_finite_value"

    # Frozen & canonical JSON round-trip preserves digest.
    with pytest.raises(ValidationError):
        record.total_surface_area_m2 = 999.0  # type: ignore[misc]
    reloaded = fm.FluidMeasurementRecord.model_validate_json(record.model_dump_json())
    assert reloaded.digest_valid() is True
    assert reloaded.record_digest == record.record_digest


def test_rotated_translated_bore_uses_true_axis_length_not_bbox(tmp_path: Path) -> None:
    radius_mm = 8.0
    length_mm = 120.0
    shape = bd.Rot(37.0, 52.0, 19.0) * bd.Pos(250.0, -140.0, 90.0) * bd.Cylinder(radius=radius_mm, height=length_mm)
    step_path, sha = _export_step(shape, tmp_path / "rot_bore.step")
    inspected = fm.list_step_faces(step_path, expected_step_sha256=sha, expected_unit="mm", domain_id="rot")
    selection = _select_cylinder_faces(inspected, expected_unit="mm", domain_id="rot")
    record = _measure_via_studio(step_path, selection)

    expected_l_m = 0.120
    expected_r_m = 0.008
    assert record.straight_circular_bore.verified is True
    assert record.flow_path_length.value == pytest.approx(expected_l_m, rel=1e-7)
    assert record.fluid_volume.value == pytest.approx(math.pi * expected_r_m**2 * expected_l_m, rel=1e-7)
    assert record.wetted_wall_area.value == pytest.approx(2.0 * math.pi * expected_r_m * expected_l_m, rel=1e-7)

    # Confirm the bounding-box extents differ significantly from true flow-path length.
    extents = [hi - lo for lo, hi in zip(record.bbox_min_m, record.bbox_max_m, strict=True)]
    assert all(abs(ext - expected_l_m) > 0.01 for ext in extents)

    # Swapping inlet and outlet keeps straight circular bore valid and flips axis direction.
    swapped = fm.FluidDomainSelection(
        domain_id="rot",
        flow_model="fully_enclosed_fully_wetted",
        expected_unit="mm",
        inlet_faces=selection.outlet_faces,
        outlet_faces=selection.inlet_faces,
        wall_faces=selection.wall_faces,
    )
    record_swapped = _measure_via_studio(step_path, swapped)
    assert record_swapped.straight_circular_bore.verified is True
    assert record_swapped.flow_path_length.value == pytest.approx(expected_l_m, rel=1e-7)
    d1 = record.straight_circular_bore.axis_direction
    d2 = record_swapped.straight_circular_bore.axis_direction
    assert d1 is not None and d2 is not None
    assert sum(a * b for a, b in zip(d1, d2, strict=True)) == pytest.approx(-1.0, abs=1e-9)


def test_split_wall_straight_circular_bore_verified(tmp_path: Path) -> None:
    radius_mm = 10.0
    length_mm = 60.0
    # Union of two semicylinders produces a straight bore with 2 split cylindrical wall faces.
    half_a = bd.revolve(bd.Face(bd.Wire.make_rect(radius_mm, length_mm, plane=bd.Plane.XZ.offset(0))).translate((radius_mm / 2, 0, 0)), axis=bd.Axis.Z, revolution_arc=180)
    half_b = bd.Rot(0, 0, 180) * half_a
    split_cyl = half_a + half_b
    # Ensure split seam faces remain distinct after boolean union.
    step_path, sha = _export_step(split_cyl, tmp_path / "split.step")
    inspected = fm.list_step_faces(step_path, expected_step_sha256=sha, expected_unit="mm", domain_id="split")
    caps = sorted((f for f in inspected["faces"] if f["is_planar"] and f["is_single_circle"]), key=lambda f: f["center_m"][2])
    # If OCCT unified caps and wall, at least verify the measurement stays exact either way.
    assert len(caps) == 2
    walls = [f["face_id"] for f in inspected["faces"] if f["face_id"] not in {c["face_id"] for c in caps}]
    selection = fm.FluidDomainSelection(
        domain_id="split",
        flow_model="fully_enclosed_fully_wetted",
        expected_unit="mm",
        inlet_faces=(caps[0]["face_id"],),
        outlet_faces=(caps[1]["face_id"],),
        wall_faces=tuple(walls),
    )
    record = _measure_via_studio(step_path, selection)
    assert record.straight_circular_bore.verified is True
    assert record.flow_path_length.value == pytest.approx(0.060, rel=1e-7)
    assert record.wetted_wall_area.value == pytest.approx(2.0 * math.pi * 0.010 * 0.060, rel=1e-7)


def test_metre_unit_step_scales_accurately_to_si(tmp_path: Path) -> None:
    # Raw STEP coordinates in metres (r = 0.01 m, L = 0.05 m) with SI_UNIT($,.METRE.).
    base_path, _ = _export_step(bd.Cylinder(radius=0.01, height=0.05), tmp_path / "raw_m.step")
    txt = _replace_step_length_unit(
        base_path.read_text(encoding="utf-8"),
        "#{n} = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT($,.METRE.) );",
    )
    metre_path = tmp_path / "cyl_m.step"
    metre_path.write_text(txt, encoding="utf-8")
    sha = hashlib.sha256(metre_path.read_bytes()).hexdigest()

    inspected = fm.list_step_faces(metre_path, expected_step_sha256=sha, expected_unit="m", domain_id="bore_m")
    assert inspected["unit_conversion"]["parsed_step_unit"] == "m"
    assert inspected["unit_conversion"]["length_to_m_factor"] == 1.0
    assert inspected["unit_conversion"]["area_to_m2_factor"] == 1.0
    assert inspected["unit_conversion"]["volume_to_m3_factor"] == 1.0

    selection = _select_cylinder_faces(inspected, expected_unit="m", domain_id="bore_m")
    record = _measure_via_studio(metre_path, selection, unit="m")
    assert record.flow_path_length.value == pytest.approx(0.05, rel=1e-9)
    assert record.inlet_area.value == pytest.approx(math.pi * 0.01**2, rel=1e-9)
    assert record.wetted_wall_area.value == pytest.approx(2.0 * math.pi * 0.01 * 0.05, rel=1e-9)
    assert record.fluid_volume.value == pytest.approx(math.pi * 0.01**2 * 0.05, rel=1e-9)

    # Same file with mismatched expected_unit="mm" MUST be refused!
    with pytest.raises(fm.FluidMeasurementError) as exc_info:
        fm.list_step_faces(metre_path, expected_step_sha256=sha, expected_unit="mm", domain_id="bore_m")
    assert exc_info.value.code == "step_unit_mismatch"


# --- Adversarial STEP unit header attacks ---------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected_unit", "replacement", "expected_code"),
    [
        (
            "forged_metre_header_for_mm",
            "mm",
            "#{n} = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT($,.METRE.) );",
            "step_unit_mismatch",
        ),
        (
            "forged_cm_header_for_mm",
            "mm",
            "#{n} = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.CENTI.,.METRE.) );",
            "step_unit_mismatch",
        ),
        (
            "conversion_based_inch",
            "mm",
            (
                "#{n} = ( CONVERSION_BASED_UNIT('INCH',#9001) LENGTH_UNIT() NAMED_UNIT(#9002) );\n"
                "#9001 = LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#9003);\n"
                "#9002 = DIMENSIONAL_EXPONENTS(1.,0.,0.,0.,0.,0.,0.);\n"
                "#9003 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );"
            ),
            "step_unit_mismatch",
        ),
        (
            "spoofed_inch_factor",
            "mm",
            (
                "#{n} = ( CONVERSION_BASED_UNIT('INCH',#9001) LENGTH_UNIT() NAMED_UNIT(#9002) );\n"
                "#9001 = LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(10.0),#9003);\n"
                "#9002 = DIMENSIONAL_EXPONENTS(1.,0.,0.,0.,0.,0.,0.);\n"
                "#9003 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );"
            ),
            "step_unit_inconsistent",
        ),
        (
            "zero_conversion_factor",
            "mm",
            (
                "#{n} = ( CONVERSION_BASED_UNIT('CUSTOM',#9001) LENGTH_UNIT() NAMED_UNIT(#9002) );\n"
                "#9001 = LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(0.0),#9003);\n"
                "#9002 = DIMENSIONAL_EXPONENTS(1.,0.,0.,0.,0.,0.,0.);\n"
                "#9003 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );"
            ),
            "step_unit_invalid",
        ),
        (
            "wrong_dimensional_exponents",
            "mm",
            (
                "#{n} = ( CONVERSION_BASED_UNIT('AREA_SPOOF',#9001) LENGTH_UNIT() NAMED_UNIT(#9002) );\n"
                "#9001 = LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.0),#9003);\n"
                "#9002 = DIMENSIONAL_EXPONENTS(2.,0.,0.,0.,0.,0.,0.);\n"
                "#9003 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );"
            ),
            "step_unit_unsupported",
        ),
        (
            "wrong_si_unit_gram",
            "mm",
            "#{n} = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.GRAM.) );",
            "step_unit_unsupported",
        ),
        (
            "unsupported_si_prefix_exa",
            "mm",
            "#{n} = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.EXA.,.METRE.) );",
            "step_unit_unsupported",
        ),
    ],
)
def test_adversarial_step_unit_headers_refused(
    tmp_path: Path, name: str, expected_unit: str, replacement: str, expected_code: str
) -> None:
    base_path, _ = _export_step(bd.Cylinder(radius=10.0, height=50.0), tmp_path / f"{name}_base.step")
    forged = tmp_path / f"{name}.step"
    forged.write_text(_replace_step_length_unit(base_path.read_text(encoding="utf-8"), replacement), encoding="utf-8")
    sha = hashlib.sha256(forged.read_bytes()).hexdigest()

    with pytest.raises(fm.FluidMeasurementError) as exc_info:
        fm.list_step_faces(forged, expected_step_sha256=sha, expected_unit=expected_unit, domain_id="bore")
    assert exc_info.value.code == expected_code, f"{name}: got {exc_info.value.code} ({exc_info.value.message})"


def test_missing_conflicting_and_stray_step_units_refused(tmp_path: Path) -> None:
    base_path, _ = _export_step(bd.Cylinder(radius=10.0, height=50.0), tmp_path / "base.step")
    txt = base_path.read_text(encoding="utf-8")

    # 1. Missing LENGTH_UNIT from GLOBAL_UNIT_ASSIGNED_CONTEXT.
    no_len = tmp_path / "no_len.step"
    no_len.write_text(re.sub(r"GLOBAL_UNIT_ASSIGNED_CONTEXT\s*\(\(#\d+,(#\d+,#\d+)\)\)", r"GLOBAL_UNIT_ASSIGNED_CONTEXT((\1))", txt), encoding="utf-8")
    with pytest.raises(fm.FluidMeasurementError) as e1:
        fm.list_step_faces(no_len, expected_step_sha256=hashlib.sha256(no_len.read_bytes()).hexdigest(), expected_unit="mm")
    assert e1.value.code == "step_unit_missing"

    # 2. Duplicate conflicting GLOBAL_UNIT_ASSIGNED_CONTEXT.
    idx = txt.rfind("ENDSEC;")
    dup_ctx = tmp_path / "dup_ctx.step"
    dup_ctx.write_text(
        txt[:idx]
        + "#9100 = ( GEOMETRIC_REPRESENTATION_CONTEXT(3) GLOBAL_UNIT_ASSIGNED_CONTEXT((#9101)) REPRESENTATION_CONTEXT('Dup','3D') );\n"
        + "#9101 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT($,.METRE.) );\n"
        + txt[idx:],
        encoding="utf-8",
    )
    with pytest.raises(fm.FluidMeasurementError) as e2:
        fm.list_step_faces(dup_ctx, expected_step_sha256=hashlib.sha256(dup_ctx.read_bytes()).hexdigest(), expected_unit="mm")
    assert e2.value.code == "step_unit_ambiguous"

    # 3. Stray conflicting LENGTH_UNIT entity.
    stray = tmp_path / "stray.step"
    stray.write_text(
        txt[:idx] + "#9200 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT($,.METRE.) );\n" + txt[idx:],
        encoding="utf-8",
    )
    with pytest.raises(fm.FluidMeasurementError) as e3:
        fm.list_step_faces(stray, expected_step_sha256=hashlib.sha256(stray.read_bytes()).hexdigest(), expected_unit="mm")
    assert e3.value.code == "step_unit_ambiguous"

    # 4. Unsupported expected_unit.
    sha = hashlib.sha256(base_path.read_bytes()).hexdigest()
    for bad_unit in ("cm", "ft", "", "MM"):
        with pytest.raises(fm.FluidMeasurementError) as e4:
            fm.list_step_faces(base_path, expected_step_sha256=sha, expected_unit=bad_unit)  # type: ignore[arg-type]
        assert e4.value.code == "unit_unverified"


def test_file_integrity_hash_mismatch_corrupt_and_symlink_refused(tmp_path: Path) -> None:
    step_path, sha = _export_step(bd.Cylinder(radius=10.0, height=50.0), tmp_path / "good.step")

    # Wrong hash pin.
    with pytest.raises(fm.FluidMeasurementError) as e_hash:
        fm.list_step_faces(step_path, expected_step_sha256="0" * 64, expected_unit="mm")
    assert e_hash.value.code == "step_hash_mismatch"

    # Symlink rejected.
    link = tmp_path / "link.step"
    link.symlink_to(step_path)
    with pytest.raises(fm.FluidMeasurementError) as e_sym:
        fm.list_step_faces(link, expected_step_sha256=sha, expected_unit="mm")
    assert e_sym.value.code == "step_file_invalid"

    # Corrupt non-STEP bytes with matching hash.
    corrupt = tmp_path / "corrupt.step"
    corrupt.write_bytes(b"NOT_A_STEP_FILE_AT_ALL")
    with pytest.raises(fm.FluidMeasurementError) as e_corrupt:
        fm.list_step_faces(corrupt, expected_step_sha256=hashlib.sha256(corrupt.read_bytes()).hexdigest(), expected_unit="mm")
    assert e_corrupt.value.code == "step_parse_failed"

    # Comment containing malicious Python payload is never executed.
    canary = tmp_path / "should_not_exist"
    injected = tmp_path / "injected.step"
    raw = step_path.read_text(encoding="utf-8")
    injected.write_text(
        raw.replace("END-ISO-10303-21;", f"/* __import__('pathlib').Path({str(canary)!r}).write_text('pwn') */\nEND-ISO-10303-21;"),
        encoding="utf-8",
    )
    inj_sha = hashlib.sha256(injected.read_bytes()).hexdigest()
    inspected = fm.list_step_faces(injected, expected_step_sha256=inj_sha, expected_unit="mm")
    assert inspected["ok"] is True
    assert not canary.exists()


# --- Unknown geometry outcomes & non-circular/tapered/invalid bores -------------------------------


def test_non_circular_rectangular_duct_inspected_but_path_length_unavailable(tmp_path: Path) -> None:
    step_path, sha = _export_step(bd.Box(20.0, 30.0, 100.0), tmp_path / "duct.step")
    inspected = fm.list_step_faces(step_path, expected_step_sha256=sha, expected_unit="mm", domain_id="duct")
    z_caps = sorted(inspected["faces"], key=lambda f: f["center_m"][2])
    inlet_f, outlet_f = z_caps[0], z_caps[-1]
    walls = [f["face_id"] for f in inspected["faces"] if f["face_id"] not in {inlet_f["face_id"], outlet_f["face_id"]}]
    selection = fm.FluidDomainSelection(
        domain_id="duct",
        flow_model="fully_enclosed_fully_wetted",
        expected_unit="mm",
        inlet_faces=(inlet_f["face_id"],),
        outlet_faces=(outlet_f["face_id"],),
        wall_faces=tuple(walls),
    )
    record = _measure_via_studio(step_path, selection)

    assert record.inlet_area.status == "verified"
    assert record.outlet_area.status == "verified"
    assert record.inlet_area.value == pytest.approx(0.02 * 0.03, rel=1e-9)
    assert record.outlet_area.value == pytest.approx(0.02 * 0.03, rel=1e-9)
    assert record.wetted_wall_area.value == pytest.approx(2.0 * (0.02 + 0.03) * 0.1, rel=1e-9)
    assert record.fluid_volume.value == pytest.approx(0.02 * 0.03 * 0.1, rel=1e-9)

    assert record.straight_circular_bore.verified is False
    assert record.straight_circular_bore.code == "non_circular_section"
    assert record.flow_path_length.status == "unavailable"
    assert record.flow_path_length.value is None
    assert record.flow_path_length.unavailable_reason

    with pytest.raises(fm.FluidMeasurementError) as exc_info:
        fm.verify_pipe_inner_diameter("main", record, 0.024)
    assert exc_info.value.code == "straight_bore_required"


def test_tapered_frustum_reports_distinct_areas_without_averaging(tmp_path: Path) -> None:
    r1_mm, r2_mm, h_mm = 12.0, 8.0, 50.0
    step_path, sha = _export_step(bd.Cone(bottom_radius=r1_mm, top_radius=r2_mm, height=h_mm), tmp_path / "frustum.step")
    inspected = fm.list_step_faces(step_path, expected_step_sha256=sha, expected_unit="mm", domain_id="taper")
    selection = _select_cylinder_faces(inspected, expected_unit="mm", domain_id="taper")
    record = _measure_via_studio(step_path, selection)

    r1, r2, h = 0.012, 0.008, 0.050
    expected_slant = math.sqrt((r1 - r2) ** 2 + h**2)
    expected_wall = math.pi * (r1 + r2) * expected_slant
    expected_vol = math.pi * h * (r1**2 + r1 * r2 + r2**2) / 3.0

    # Both per-face areas are distinct and exact (never averaged!).
    assert record.inlet_area.value == pytest.approx(math.pi * r1**2, rel=1e-9)
    assert record.outlet_area.value == pytest.approx(math.pi * r2**2, rel=1e-9)
    assert record.inlet_area.value != pytest.approx(record.outlet_area.value, rel=1e-2)
    assert record.wetted_wall_area.value == pytest.approx(expected_wall, rel=1e-8)
    assert record.fluid_volume.value == pytest.approx(expected_vol, rel=1e-8)

    assert record.straight_circular_bore.verified is False
    assert record.straight_circular_bore.code == "section_radius_mismatch"
    assert record.flow_path_length.status == "unavailable"
    assert record.flow_path_length.value is None

    with pytest.raises(fm.FluidMeasurementError) as exc_info:
        fm.verify_pipe_inner_diameter("main", record, 0.020)
    assert exc_info.value.code == "straight_bore_required"


def test_bulged_hollow_notched_and_swapped_wall_refuse_straight_bore(tmp_path: Path) -> None:
    # 1. Bulged chamber with identical circular inlet/outlet end caps.
    end1 = bd.Cylinder(radius=10.0, height=10.0)
    mid = bd.Pos(0, 0, 20.0) * bd.Cylinder(radius=18.0, height=30.0)
    end2 = bd.Pos(0, 0, 40.0) * bd.Cylinder(radius=10.0, height=10.0)
    bulged = end1 + mid + end2
    b_path, b_sha = _export_step(bulged, tmp_path / "bulged.step")
    b_insp = fm.list_step_faces(b_path, expected_step_sha256=b_sha, expected_unit="mm", domain_id="bulge")
    b_caps = sorted((f for f in b_insp["faces"] if f["is_planar"] and f["is_single_circle"]), key=lambda f: f["center_m"][2])
    b_walls = [f["face_id"] for f in b_insp["faces"] if f["face_id"] not in {b_caps[0]["face_id"], b_caps[-1]["face_id"]}]
    b_sel = fm.FluidDomainSelection(
        domain_id="bulge",
        flow_model="fully_enclosed_fully_wetted",
        expected_unit="mm",
        inlet_faces=(b_caps[0]["face_id"],),
        outlet_faces=(b_caps[-1]["face_id"],),
        wall_faces=tuple(b_walls),
    )
    b_rec = _measure_via_studio(b_path, b_sel)
    assert b_rec.inlet_area.value == pytest.approx(math.pi * 0.01**2, rel=1e-8)
    assert b_rec.outlet_area.value == pytest.approx(math.pi * 0.01**2, rel=1e-8)
    assert b_rec.straight_circular_bore.verified is False
    assert b_rec.flow_path_length.status == "unavailable"

    # 2. Hollow pipe (annular caps, 2 wires).
    hollow = bd.Cylinder(12.0, 50.0) - bd.Cylinder(10.0, 50.0)
    h_path, h_sha = _export_step(hollow, tmp_path / "hollow.step")
    h_insp = fm.list_step_faces(h_path, expected_step_sha256=h_sha, expected_unit="mm", domain_id="hollow")
    h_caps = sorted((f for f in h_insp["faces"] if f["is_planar"]), key=lambda f: f["center_m"][2])
    h_walls = [f["face_id"] for f in h_insp["faces"] if not f["is_planar"]]
    h_sel = fm.FluidDomainSelection(
        domain_id="hollow",
        flow_model="fully_enclosed_fully_wetted",
        expected_unit="mm",
        inlet_faces=(h_caps[0]["face_id"],),
        outlet_faces=(h_caps[1]["face_id"],),
        wall_faces=tuple(h_walls),
    )
    h_rec = _measure_via_studio(h_path, h_sel)
    assert h_rec.straight_circular_bore.verified is False
    assert h_rec.straight_circular_bore.code == "non_circular_section"
    assert h_rec.flow_path_length.status == "unavailable"

    # 3. Notched cylinder (small groove cut into wall).
    notched = bd.Cylinder(10.0, 50.0) - (bd.Pos(10.0, 0.0, 0.0) * bd.Box(2.0, 2.0, 10.0))
    n_path, n_sha = _export_step(notched, tmp_path / "notched.step")
    n_insp = fm.list_step_faces(n_path, expected_step_sha256=n_sha, expected_unit="mm", domain_id="notch")
    n_caps = sorted((f for f in n_insp["faces"] if f["is_planar"] and f["is_single_circle"]), key=lambda f: f["center_m"][2])
    n_walls = [f["face_id"] for f in n_insp["faces"] if f["face_id"] not in {n_caps[0]["face_id"], n_caps[-1]["face_id"]}]
    n_sel = fm.FluidDomainSelection(
        domain_id="notch",
        flow_model="fully_enclosed_fully_wetted",
        expected_unit="mm",
        inlet_faces=(n_caps[0]["face_id"],),
        outlet_faces=(n_caps[-1]["face_id"],),
        wall_faces=tuple(n_walls),
    )
    n_rec = _measure_via_studio(n_path, n_sel)
    assert n_rec.straight_circular_bore.verified is False
    assert n_rec.flow_path_length.status == "unavailable"

    # 4. Valid cylinder with inlet and wall intentionally swapped.
    c_path, c_sha = _export_step(bd.Cylinder(10.0, 50.0), tmp_path / "cyl_swap.step")
    c_insp = fm.list_step_faces(c_path, expected_step_sha256=c_sha, expected_unit="mm", domain_id="swap")
    c_sel = _select_cylinder_faces(c_insp, expected_unit="mm", domain_id="swap")
    swapped_wall = fm.FluidDomainSelection(
        domain_id="swap",
        flow_model="fully_enclosed_fully_wetted",
        expected_unit="mm",
        inlet_faces=c_sel.wall_faces,
        outlet_faces=c_sel.outlet_faces,
        wall_faces=c_sel.inlet_faces,
    )
    sw_rec = _measure_via_studio(c_path, swapped_wall)
    assert sw_rec.inlet_area.status == "unavailable"
    assert sw_rec.inlet_area.value is None
    assert sw_rec.inlet_area.unavailable_code == "non_planar_section"
    assert sw_rec.inlet_area.plane_origin_m is None
    assert sw_rec.inlet_area.outward_normal is None
    assert sw_rec.outlet_area.status == "verified"
    assert sw_rec.outlet_area.plane_origin_m is not None
    assert sw_rec.outlet_area.outward_normal is not None
    assert sw_rec.straight_circular_bore.verified is False
    assert sw_rec.straight_circular_bore.code == "non_planar_end_cap"
    assert sw_rec.flow_path_length.status == "unavailable"
    inlet_sec = [s for s in sw_rec.face_sections if s.role == "inlet"]
    assert len(inlet_sec) == 1 and inlet_sec[0].status == "unavailable"
    assert inlet_sec[0].unavailable_code == "non_planar_section" and inlet_sec[0].value is None


# --- Free surface, topology, assignment & host-reconciliation refusals ----------------------------


@pytest.mark.parametrize("bad_flow_model", ["free_surface", "open", "partially_wetted", "free_surface_open"])
def test_free_surface_and_open_flow_models_refused(tmp_path: Path, bad_flow_model: str) -> None:
    step_path, sha = _export_step(bd.Cylinder(10.0, 50.0), tmp_path / "cyl.step")
    raw_sel = {
        "domain_id": "tank",
        "flow_model": bad_flow_model,
        "expected_unit": "mm",
        "inlet_faces": ["a"],
        "outlet_faces": ["b"],
        "wall_faces": ["c"],
    }
    with pytest.raises(fm.FluidMeasurementError) as exc_info:
        fm.validate_domain_selection(raw_sel)
    assert exc_info.value.code == "free_surface_unsupported"

    with pytest.raises(fm.FluidMeasurementError) as exc_measure:
        fm.measure_fluid_step(
            step_path,
            selection=raw_sel,
            provenance=fm.MeasurementProvenance(
                source_workspace_id="ws",
                source_run_id="r",
                source_version_id="v",
                source_model_spec_id="m",
                step_sha256=sha,
                input_digest="sha256:" + "a" * 64,
                selection_digest="sha256:" + "b" * 64,
                source_contract_sha256="c" * 64,
                source_code_sha256="d" * 64,
            ),
        )
    assert exc_measure.value.code == "free_surface_unsupported"


def test_multi_solid_open_shell_and_cavity_solids_refused(tmp_path: Path) -> None:
    # 1. Multiple solids.
    ms_path, ms_sha = _export_step(bd.Compound([bd.Box(5, 5, 5), bd.Pos(20, 0, 0) * bd.Box(5, 5, 5)]), tmp_path / "ms.step")
    with pytest.raises(fm.FluidMeasurementError) as e_ms:
        fm.list_step_faces(ms_path, expected_step_sha256=ms_sha, expected_unit="mm")
    assert e_ms.value.code == "multiple_solids"

    # 2. Solid with internal cavity (2 shells).
    cavity = bd.Box(20, 20, 20) - bd.Box(5, 5, 5)
    cav_path, cav_sha = _export_step(cavity, tmp_path / "cav.step")
    with pytest.raises(fm.FluidMeasurementError) as e_cav:
        fm.list_step_faces(cav_path, expected_step_sha256=cav_sha, expected_unit="mm")
    assert e_cav.value.code == "invalid_solid"

    # 3. Open shell (5 faces of a box).
    box_faces = list(bd.Box(10, 10, 10).faces())[:-1]
    open_shell = bd.Shell(box_faces)
    op_path, op_sha = _export_step(open_shell, tmp_path / "open.step")
    with pytest.raises(fm.FluidMeasurementError) as e_op:
        fm.list_step_faces(op_path, expected_step_sha256=op_sha, expected_unit="mm")
    assert e_op.value.code in {"invalid_solid", "open_domain"}


def test_assignment_errors_and_selection_digest_mismatch_refused(tmp_path: Path) -> None:
    step_path, sha = _export_step(bd.Box(10, 10, 10), tmp_path / "box.step")
    gen = _seed_generation(step_path.read_bytes(), unit="mm")
    insp = studio_geometry.inspect_generation(gen.workspace_id, gen.run_id, expected_unit="mm", domain_id="box")
    fids = [f["face_id"] for f in insp["faces"]]

    # Missing unassigned faces.
    incomplete = fm.FluidDomainSelection(
        domain_id="box",
        flow_model="fully_enclosed_fully_wetted",
        expected_unit="mm",
        inlet_faces=(fids[0],),
        outlet_faces=(fids[1],),
        wall_faces=(fids[2],),
    )
    with pytest.raises(fm.FluidMeasurementError) as e_miss:
        studio_geometry.measure_generation(gen.workspace_id, gen.run_id, selection=incomplete)
    assert e_miss.value.code == "missing_assignment"
    assert set(e_miss.value.identities) == set(fids[3:])

    # Unknown face identity.
    unknown = fm.FluidDomainSelection(
        domain_id="box",
        flow_model="fully_enclosed_fully_wetted",
        expected_unit="mm",
        inlet_faces=("box:face:doesnotexist00000000",),
        outlet_faces=(fids[1],),
        wall_faces=tuple(fids[2:]),
    )
    with pytest.raises(fm.FluidMeasurementError) as e_unk:
        studio_geometry.measure_generation(gen.workspace_id, gen.run_id, selection=unknown)
    assert e_unk.value.code == "wrong_or_unknown_face"

    # Overlapping assignment.
    with pytest.raises(fm.FluidMeasurementError) as e_ov:
        fm.validate_domain_selection({
            "domain_id": "box",
            "flow_model": "fully_enclosed_fully_wetted",
            "expected_unit": "mm",
            "inlet_faces": [fids[0]],
            "outlet_faces": [fids[0]],
            "wall_faces": fids[1:],
        })
    assert e_ov.value.code == "overlapping_assignment"

    # Tampered selection_digest in provenance.
    good_sel = fm.FluidDomainSelection(
        domain_id="box",
        flow_model="fully_enclosed_fully_wetted",
        expected_unit="mm",
        inlet_faces=(fids[0],),
        outlet_faces=(fids[1],),
        wall_faces=tuple(fids[2:]),
    )
    bad_prov = fm.MeasurementProvenance(
        source_workspace_id=gen.workspace_id,
        source_run_id=gen.run_id,
        source_version_id=gen.version_id,
        source_model_spec_id=gen.model_spec_id,
        step_sha256=sha,
        input_digest=gen.input_digest,
        selection_digest="sha256:" + "f" * 64,
        source_contract_sha256=gen.contract_sha256,
        source_code_sha256=gen.source_sha256,
    )
    with pytest.raises(fm.FluidMeasurementError) as e_dig:
        fm.measure_fluid_step(gen.step_path, selection=good_sel, provenance=bad_prov)
    assert e_dig.value.code == "selection_digest_mismatch"


def test_host_rejects_nonfinite_and_tampered_verifier_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    step_path, sha = _export_step(bd.Cylinder(10.0, 50.0), tmp_path / "cyl.step")
    gen = _seed_generation(step_path.read_bytes(), unit="mm")
    insp = studio_geometry.inspect_generation(gen.workspace_id, gen.run_id, expected_unit="mm", domain_id="bore")
    sel = _select_cylinder_faces(insp, expected_unit="mm", domain_id="bore")
    prov = gen.make_provenance(sel)

    # Fetch real verifier response before monkeypatching subprocess.Popen.
    real_resp = fm._invoke_step_verifier(
        {
            "mode": "measure",
            "step_path": str(gen.step_path),
            "expected_step_sha256": sha,
            "expected_unit": "mm",
            "domain_id": "bore",
            "inlet_faces": list(sel.inlet_faces),
            "outlet_faces": list(sel.outlet_faces),
            "wall_faces": list(sel.wall_faces),
        },
        timeout_seconds=30.0,
    )

    def _patch_verifier_output(stdout_text: str, stderr_text: str = "", returncode: int = 0) -> None:
        class _FakePopen:
            def __init__(self, _args, *, stdout=None, stderr=None, **_kwargs):
                self.pid = 0
                if stdout is not None:
                    stdout.write(stdout_text.encode("utf-8"))
                    stdout.flush()
                if stderr is not None:
                    stderr.write(stderr_text.encode("utf-8"))
                    stderr.flush()
                self.returncode = returncode

            def wait(self, timeout=None):
                return self.returncode

        monkeypatch.setattr(subprocess, "Popen", _FakePopen)

    # 1. Verifier emits NaN -> host rejects with non_finite_value.
    _patch_verifier_output('{"ok": true, "x": NaN}')
    with pytest.raises(fm.FluidMeasurementError) as e_nan:
        fm.measure_fluid_step(gen.step_path, selection=sel, provenance=prov)
    assert e_nan.value.code == "non_finite_value"

    # 2. Verifier tampers with reported fluid volume -> host reconciliation rejects.
    tampered_vol = json.loads(json.dumps(real_resp))
    tampered_vol["measurements"]["fluid_volume_m3"] = real_resp["measurements"]["fluid_volume_m3"] * 10.0

    _patch_verifier_output(json.dumps(tampered_vol))
    with pytest.raises(fm.FluidMeasurementError) as e_tamp:
        fm.measure_fluid_step(gen.step_path, selection=sel, provenance=prov)
    assert e_tamp.value.code == "invalid_measurement"

    # 3. Verifier tampers with claimed straight bore length -> host analytical reconciliation rejects.
    tampered_len = json.loads(json.dumps(real_resp))
    tampered_len["straight_circular_bore"]["length_m"] = real_resp["straight_circular_bore"]["length_m"] * 2.0
    tampered_len["measurements"]["flow_path_length_m"] = tampered_len["straight_circular_bore"]["length_m"]

    _patch_verifier_output(json.dumps(tampered_len))
    with pytest.raises(fm.FluidMeasurementError) as e_len:
        fm.measure_fluid_step(gen.step_path, selection=sel, provenance=prov)
    assert e_len.value.code == "invalid_measurement"

    # 4. Verifier tampers with inlet_section_area_m2 for a curved swapped inlet -> host rejects.
    swapped = fm.FluidDomainSelection(
        domain_id="bore",
        flow_model="fully_enclosed_fully_wetted",
        expected_unit="mm",
        inlet_faces=sel.wall_faces,
        outlet_faces=sel.outlet_faces,
        wall_faces=sel.inlet_faces,
    )
    swapped_resp = json.loads(json.dumps(real_resp))
    swapped_resp["measurements"]["inlet_section_area_m2"] = 0.00314
    swapped_resp["measurements"]["inlet_surface_area_m2"] = real_resp["measurements"]["wetted_wall_area_m2"]
    swapped_resp["measurements"]["wetted_wall_area_m2"] = real_resp["measurements"]["inlet_surface_area_m2"]
    swapped_resp["straight_circular_bore"] = {
        "verified": False,
        "code": "non_planar_end_cap",
        "reason": "Curved inlet.",
    }

    _patch_verifier_output(json.dumps(swapped_resp))
    with pytest.raises(fm.FluidMeasurementError) as e_sec:
        fm.measure_fluid_step(gen.step_path, selection=swapped, provenance=gen.make_provenance(swapped))
    assert e_sec.value.code == "invalid_measurement"


def test_sheared_cylinder_and_curved_elbow_refuse_straight_bore(tmp_path: Path) -> None:
    # 1. Oblique / sheared cylinder: equal parallel circular end caps offset laterally.
    c1 = bd.Plane.XY * bd.Circle(10.0)
    c2 = bd.Plane.XY.offset(50.0) * bd.Pos(15.0, 0.0, 0.0) * bd.Circle(10.0)
    sheared = bd.loft([c1, c2])
    s_path, s_sha = _export_step(sheared, tmp_path / "sheared.step")
    s_insp = fm.list_step_faces(s_path, expected_step_sha256=s_sha, expected_unit="mm", domain_id="shear")
    s_caps = sorted((f for f in s_insp["faces"] if f["is_planar"] and f["is_single_circle"]), key=lambda f: f["center_m"][2])
    s_walls = [f["face_id"] for f in s_insp["faces"] if f["face_id"] not in {c["face_id"] for c in s_caps}]
    s_sel = fm.FluidDomainSelection(
        domain_id="shear",
        flow_model="fully_enclosed_fully_wetted",
        expected_unit="mm",
        inlet_faces=(s_caps[0]["face_id"],),
        outlet_faces=(s_caps[1]["face_id"],),
        wall_faces=tuple(s_walls),
    )
    s_rec = _measure_via_studio(s_path, s_sel)
    assert s_rec.inlet_area.value == pytest.approx(math.pi * 0.01**2, rel=1e-8)
    assert s_rec.outlet_area.value == pytest.approx(math.pi * 0.01**2, rel=1e-8)
    assert s_rec.straight_circular_bore.verified is False
    assert s_rec.straight_circular_bore.code == "skewed_end_planes"
    assert s_rec.flow_path_length.status == "unavailable"

    # 2. Curved 90-degree elbow with equal circular inlet/outlet caps.
    bend_path = bd.CenterArc((30.0, 0.0), 30.0, 180.0, -90.0)
    section = bd.Plane(origin=bend_path @ 0, z_dir=bend_path % 0) * bd.Circle(10.0)
    elbow = bd.sweep(section, path=bend_path)
    e_path, e_sha = _export_step(elbow, tmp_path / "elbow.step")
    e_insp = fm.list_step_faces(e_path, expected_step_sha256=e_sha, expected_unit="mm", domain_id="elbow")
    e_caps = sorted((f for f in e_insp["faces"] if f["is_planar"] and f["is_single_circle"]), key=lambda f: tuple(f["center_m"]))
    e_walls = [f["face_id"] for f in e_insp["faces"] if f["face_id"] not in {c["face_id"] for c in e_caps}]
    e_sel = fm.FluidDomainSelection(
        domain_id="elbow",
        flow_model="fully_enclosed_fully_wetted",
        expected_unit="mm",
        inlet_faces=(e_caps[0]["face_id"],),
        outlet_faces=(e_caps[1]["face_id"],),
        wall_faces=tuple(e_walls),
    )
    e_rec = _measure_via_studio(e_path, e_sel)
    assert e_rec.inlet_area.value == pytest.approx(math.pi * 0.01**2, rel=1e-8)
    assert e_rec.outlet_area.value == pytest.approx(math.pi * 0.01**2, rel=1e-8)
    assert e_rec.straight_circular_bore.verified is False
    assert e_rec.straight_circular_bore.code == "unaligned_end_planes"
    assert e_rec.flow_path_length.status == "unavailable"


def test_real_studio_runtime_cylinder_verified_independently_of_worker_facts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if os.getenv("JARVISOS_STUDIO_CI_SANDBOX_UNAVAILABLE") == "1":
        pytest.skip("CI runner does not permit bubblewrap user namespaces")
    monkeypatch.setenv("JARVISOS_STUDIO_USER_CODE_ENABLED", "1")
    get_settings.cache_clear()
    try:
        if not runtime.status()["available"]:
            pytest.skip("bubblewrap unavailable in this environment")
        source = (
            "import build123d as bd\n"
            "def main(inputs):\n"
            "    return bd.Cylinder(radius=inputs['r'], height=inputs['h'])\n"
        )
        rec = runtime.run(
            runtime.RunRequest(source=source, inputs={"r": 12.5, "h": 80.0}),
            profile="geometry",
            artifact_dir=tmp_path / "artifacts",
        )
        assert rec.classification == "ok", rec.stderr
        step_artifact = next(a for a in rec.artifacts if a.name == "model.step")
        step_path = tmp_path / "artifacts" / "model.step"

        # Pretend worker reported bogus facts; host measurement does not accept or use them.
        rec.result["volume"] = 999_999_999.0
        gen = _seed_generation(step_path.read_bytes(), unit="mm", radius=12.5, length=80.0)
        assert gen.step_sha256 == step_artifact.sha256
        insp = studio_service.inspect_geometry_faces(gen.workspace_id, gen.run_id, expected_unit="mm", domain_id="studio_bore")
        sel = _select_cylinder_faces(insp, expected_unit="mm", domain_id="studio_bore")
        measured = studio_service.measure_geometry_fluid(gen.workspace_id, gen.run_id, selection=sel)

        r_m, h_m = 0.0125, 0.080
        assert measured.provenance.worker_hints_used is False
        assert measured.fluid_volume.value == pytest.approx(math.pi * r_m**2 * h_m, rel=1e-8)
        assert measured.wetted_wall_area.value == pytest.approx(2.0 * math.pi * r_m * h_m, rel=1e-8)
        assert measured.inlet_area.value == pytest.approx(math.pi * r_m**2, rel=1e-8)
        assert measured.outlet_area.value == pytest.approx(math.pi * r_m**2, rel=1e-8)
        assert measured.flow_path_length.value == pytest.approx(h_m, rel=1e-8)
        fm.verify_pipe_inner_diameter(gen.workspace_id, measured, 0.025)
    finally:
        get_settings.cache_clear()


# --- Regression tests for spec 519 review findings (section semantics & trusted provenance) ------


def test_multi_face_inlet_reports_per_face_sections_never_sum(tmp_path: Path) -> None:
    step_path, _sha = _export_step(bd.Box(20.0, 30.0, 40.0), tmp_path / "box_multi.step")
    gen = _seed_generation(step_path.read_bytes(), unit="mm")
    insp = studio_service.inspect_geometry_faces(gen.workspace_id, gen.run_id, expected_unit="mm", domain_id="box")
    fids = [f["face_id"] for f in insp["faces"]]
    area_by_id = {f["face_id"]: f["area_m2"] for f in insp["faces"]}

    selection = fm.FluidDomainSelection(
        domain_id="box",
        flow_model="fully_enclosed_fully_wetted",
        expected_unit="mm",
        inlet_faces=(fids[0], fids[1]),
        outlet_faces=(fids[2],),
        wall_faces=tuple(fids[3:]),
    )
    record = studio_service.measure_geometry_fluid(gen.workspace_id, gen.run_id, selection=selection)

    assert record.inlet_area.status == "unavailable"
    assert record.inlet_area.value is None
    assert record.inlet_area.unavailable_code == "multi_face_section"
    assert record.inlet_area.plane_origin_m is None
    assert record.inlet_area.outward_normal is None
    assert record.inlet_area.face_identities == tuple(sorted((fids[0], fids[1])))

    # Single planar outlet stays verified with plane and unit normal.
    assert record.outlet_area.status == "verified"
    assert record.outlet_area.value == pytest.approx(area_by_id[fids[2]], rel=1e-9)
    assert record.outlet_area.plane_origin_m is not None
    assert record.outlet_area.outward_normal is not None

    # Every assigned inlet/outlet face has its own per-face section entry.
    inlet_sections = [s for s in record.face_sections if s.role == "inlet"]
    assert len(inlet_sections) == 2
    for sec in inlet_sections:
        assert sec.status == "verified"
        assert sec.value == pytest.approx(area_by_id[sec.face_id], rel=1e-9)
        assert sec.plane_origin_m is not None
        assert sec.outward_normal is not None
        assert math.isclose(math.sqrt(sum(c * c for c in sec.outward_normal)), 1.0, abs_tol=1e-6)

    assert record.wetted_wall_area.status == "verified"
    assert record.fluid_volume.status == "verified"
    assert record.straight_circular_bore.verified is False
    assert record.straight_circular_bore.code == "multi_face_end_cap"
    assert record.flow_path_length.status == "unavailable"


def test_section_and_provenance_model_invariants_enforced(tmp_path: Path) -> None:
    step_path, sha = _export_step(bd.Cylinder(10.0, 50.0), tmp_path / "inv.step")
    gen = _seed_generation(step_path.read_bytes(), unit="mm")
    insp = studio_service.inspect_geometry_faces(gen.workspace_id, gen.run_id, expected_unit="mm", domain_id="bore")
    sel = _select_cylinder_faces(insp, expected_unit="mm", domain_id="bore")
    prov = gen.make_provenance(sel)
    unit_conv = fm.UnitConversionEvidence.model_validate(insp["unit_conversion"])

    # Optional/omitted provenance fields are now refused.
    for missing_field in ("source_model_spec_id", "source_contract_sha256", "source_code_sha256"):
        payload = prov.model_dump()
        del payload[missing_field]
        with pytest.raises(ValidationError):
            fm.MeasurementProvenance.model_validate(payload)

    # Verified cross_sectional_area cannot span multiple faces.
    with pytest.raises(ValidationError):
        fm.TypedFluidMeasure(
            measure_id="inlet_area",
            quantity_kind="cross_sectional_area",
            role="inlet",
            status="verified",
            value=0.001,
            unit="m2",
            plane_origin_m=(0.0, 0.0, 0.0),
            outward_normal=(0.0, 0.0, -1.0),
            face_identities=("f1", "f2"),
            measurement_basis="bad",
            method=fm.STEP_VERIFICATION_METHOD,
            geometry_identity="g",
            selected_domain="bore",
            provenance=prov,
            unit_conversion=unit_conv,
        )

    # Verified cross_sectional_area requires plane_origin_m and unit outward_normal.
    with pytest.raises(ValidationError):
        fm.TypedFluidMeasure(
            measure_id="inlet_area",
            quantity_kind="cross_sectional_area",
            role="inlet",
            status="verified",
            value=0.001,
            unit="m2",
            plane_origin_m=None,
            outward_normal=None,
            face_identities=("f1",),
            measurement_basis="bad",
            method=fm.STEP_VERIFICATION_METHOD,
            geometry_identity="g",
            selected_domain="bore",
            provenance=prov,
            unit_conversion=unit_conv,
        )

    # Verified cross_sectional_area rejects non-unit normal.
    with pytest.raises(ValidationError):
        fm.TypedFluidMeasure(
            measure_id="inlet_area",
            quantity_kind="cross_sectional_area",
            role="inlet",
            status="verified",
            value=0.001,
            unit="m2",
            plane_origin_m=(0.0, 0.0, 0.0),
            outward_normal=(0.0, 0.0, 2.0),
            face_identities=("f1",),
            measurement_basis="bad",
            method=fm.STEP_VERIFICATION_METHOD,
            geometry_identity="g",
            selected_domain="bore",
            provenance=prov,
            unit_conversion=unit_conv,
        )

    # Non-planar FaceGeometryDetail must not carry plane metadata.
    with pytest.raises(ValidationError):
        fm.FaceGeometryDetail(
            face_id="wall",
            role="wall",
            surface_type="CYLINDER",
            area_m2=0.003,
            center_m=(0.0, 0.0, 0.0),
            plane_origin_m=(0.0, 0.0, 0.0),
            outward_normal=(1.0, 0.0, 0.0),
            is_planar=False,
            wire_count=1,
        )
    assert sha == gen.step_sha256


def test_measure_fluid_step_refuses_caller_asserted_or_mismatched_provenance(tmp_path: Path) -> None:
    step_path, sha = _export_step(bd.Cylinder(10.0, 50.0), tmp_path / "real.step")
    gen = _seed_generation(step_path.read_bytes(), unit="mm")
    insp = studio_service.inspect_geometry_faces(gen.workspace_id, gen.run_id, expected_unit="mm", domain_id="bore")
    sel = _select_cylinder_faces(insp, expected_unit="mm", domain_id="bore")
    good_prov = gen.make_provenance(sel)

    # 1. Completely fabricated workspace/run provenance is refused even for valid STEP bytes.
    fake_prov = good_prov.model_copy(update={"source_workspace_id": "ws-fake", "source_run_id": "run-fake"})
    with pytest.raises(fm.FluidMeasurementError) as e_fake:
        fm.measure_fluid_step(step_path, selection=sel, provenance=fake_prov)
    assert e_fake.value.code == "studio_generation_unavailable"

    # 2. Valid STEP bytes at an unrelated path (copy outside run_root) refused for real provenance.
    with pytest.raises(fm.FluidMeasurementError) as e_path:
        fm.measure_fluid_step(step_path, selection=sel, provenance=good_prov)
    assert e_path.value.code == "step_path_mismatch"

    # 3. Mismatched provenance fields (model_spec_id, version_id, input_digest, code/contract hash) refused.
    for field_name, bad_val in (
        ("source_version_id", "wrong-version"),
        ("source_model_spec_id", "wrong-spec"),
        ("input_digest", "sha256:" + "0" * 64),
        ("source_contract_sha256", "1" * 64),
        ("source_code_sha256", "2" * 64),
    ):
        bad_prov = good_prov.model_copy(update={field_name: bad_val})
        with pytest.raises(fm.FluidMeasurementError) as e_mis:
            fm.measure_fluid_step(gen.step_path, selection=sel, provenance=bad_prov)
        assert e_mis.value.code == "provenance_mismatch", f"{field_name}: got {e_mis.value.code}"

    # 4. Real persisted generation path with matching provenance succeeds and equals Studio service output.
    record = fm.measure_fluid_step(gen.step_path, selection=sel, provenance=good_prov)
    assert record.provenance == good_prov
    assert record.provenance.step_sha256 == sha


def test_studio_generation_reference_integrity_failures_refused(tmp_path: Path) -> None:
    step_path, _sha = _export_step(bd.Cylinder(10.0, 50.0), tmp_path / "integrity.step")
    step_bytes = step_path.read_bytes()

    # Wrong workspace.
    g_ws = _seed_generation(step_bytes, workspace_id="ws-owner")
    with pytest.raises(fm.FluidMeasurementError) as e_ws:
        studio_service.inspect_geometry_faces("other-ws", g_ws.run_id, expected_unit="mm")
    assert e_ws.value.code == "studio_generation_unavailable"

    # Failed run.
    g_fail = _seed_generation(step_bytes, status="failed")
    with pytest.raises(fm.FluidMeasurementError) as e_fail:
        studio_service.inspect_geometry_faces(g_fail.workspace_id, g_fail.run_id, expected_unit="mm")
    assert e_fail.value.code == "studio_generation_unavailable"

    # Tampered model.step bytes.
    g_step = _seed_generation(step_bytes)
    g_step.step_path.write_bytes(b"corrupted")
    with pytest.raises(fm.FluidMeasurementError) as e_step:
        studio_service.inspect_geometry_faces(g_step.workspace_id, g_step.run_id, expected_unit="mm")
    assert e_step.value.code == "studio_artifact_invalid"

    # Tampered model.glb bytes.
    g_glb = _seed_generation(step_bytes)
    g_glb.glb_path.write_bytes(b"tampered-glb")
    with pytest.raises(fm.FluidMeasurementError) as e_glb:
        studio_service.inspect_geometry_faces(g_glb.workspace_id, g_glb.run_id, expected_unit="mm")
    assert e_glb.value.code == "studio_artifact_invalid"

    # Missing model.stl artifact row.
    g_stl = _seed_generation(step_bytes)
    with open_sqlite_connection() as conn:
        conn.execute(
            """DELETE FROM run_artifacts WHERE simulation_run_id = ? AND artifact_id IN (
                   SELECT id FROM artifacts WHERE source_ref = ? AND filename = 'model.stl'
               )""",
            (g_stl.run_id, f"simulation_run:{g_stl.run_id}"),
        )
        conn.commit()
    with pytest.raises(fm.FluidMeasurementError) as e_stl:
        studio_service.inspect_geometry_faces(g_stl.workspace_id, g_stl.run_id, expected_unit="mm")
    assert e_stl.value.code == "studio_artifact_missing"

    # Duplicate model.step artifact row -> ambiguous refusal.
    g_dup = _seed_generation(step_bytes)
    with open_sqlite_connection() as conn:
        dup_id = str(uuid4())
        conn.execute(
            """INSERT INTO artifacts
               (id, workspace_id, filename, stored_path, artifact_type, sha256, source_ref, status, created_at)
               VALUES (?, ?, 'model.step', ?, 'studio_geometry', ?, ?, 'registered', '2026-10-15T00:00:00Z')""",
            (dup_id, g_dup.workspace_id, str(g_dup.step_path), g_dup.step_sha256, f"simulation_run:{g_dup.run_id}"),
        )
        conn.execute(
            """INSERT INTO run_artifacts
               (id, workspace_id, simulation_run_id, artifact_id, role, created_at)
               VALUES (?, ?, ?, ?, 'studio_geometry', '2026-10-15T00:00:00Z')""",
            (str(uuid4()), g_dup.workspace_id, g_dup.run_id, dup_id),
        )
        conn.commit()
    with pytest.raises(fm.FluidMeasurementError) as e_dup:
        studio_service.inspect_geometry_faces(g_dup.workspace_id, g_dup.run_id, expected_unit="mm")
    assert e_dup.value.code == "studio_artifact_ambiguous"

    # Tampered studio_geometry.py source file.
    g_src = _seed_generation(step_bytes)
    g_src.source_path.write_bytes(b"def main(inputs): return None # tampered\n")
    with pytest.raises(fm.FluidMeasurementError) as e_src:
        studio_service.inspect_geometry_faces(g_src.workspace_id, g_src.run_id, expected_unit="mm")
    assert e_src.value.code == "studio_source_invalid"

    # Tampered contract_sha256.
    g_con = _seed_generation(step_bytes)
    with open_sqlite_connection() as conn:
        conn.execute(
            "UPDATE studio_published_versions SET contract_sha256 = ? WHERE version_id = ?",
            ("f" * 64, g_con.version_id),
        )
        conn.commit()
    with pytest.raises(fm.FluidMeasurementError) as e_con:
        studio_service.inspect_geometry_faces(g_con.workspace_id, g_con.run_id, expected_unit="mm")
    assert e_con.value.code == "studio_contract_invalid"

    # Boolean value in input_payload refused.
    g_bool = _seed_generation(step_bytes)
    with open_sqlite_connection() as conn:
        conn.execute(
            "UPDATE simulation_runs SET input_payload = ? WHERE id = ?",
            (json.dumps({"radius": {"value": True, "unit": "mm"}, "length": {"value": 50.0, "unit": "mm"}}), g_bool.run_id),
        )
        conn.commit()
    with pytest.raises(fm.FluidMeasurementError) as e_bool:
        studio_service.inspect_geometry_faces(g_bool.workspace_id, g_bool.run_id, expected_unit="mm")
    assert e_bool.value.code == "studio_inputs_invalid"

    # Symlinked model.step refused.
    g_sym = _seed_generation(step_bytes)
    g_sym.step_path.unlink()
    g_sym.step_path.symlink_to(step_path)
    with pytest.raises(fm.FluidMeasurementError) as e_sym:
        studio_service.inspect_geometry_faces(g_sym.workspace_id, g_sym.run_id, expected_unit="mm")
    assert e_sym.value.code == "studio_artifact_invalid"


def test_linked_parameter_staleness_and_refusal(tmp_path: Path) -> None:
    step_path, _sha = _export_step(bd.Cylinder(10.0, 50.0), tmp_path / "linked.step")
    gen = _seed_generation(step_path.read_bytes(), unit="mm", radius=10.0, length=50.0, link_parameter=True)
    assert gen.parameter_id is not None

    insp = studio_service.inspect_geometry_faces(gen.workspace_id, gen.run_id, expected_unit="mm", domain_id="bore")
    sel = _select_cylinder_faces(insp, expected_unit="mm", domain_id="bore")
    record = studio_service.measure_geometry_fluid(gen.workspace_id, gen.run_id, selection=sel)
    initial_currency = studio_service.geometry_measurement_currency(gen.workspace_id, record)
    assert initial_currency.valid is True and initial_currency.current is True and initial_currency.stale is False

    # 1. Changed value + updated_at -> stale and refused on re-measure.
    with open_sqlite_connection() as conn:
        conn.execute(
            "UPDATE parameters SET value = 12.0, updated_at = '2026-10-16T00:00:00Z' WHERE id = ?",
            (gen.parameter_id,),
        )
        conn.commit()
    c_val = studio_service.geometry_measurement_currency(gen.workspace_id, record)
    assert c_val.valid is True and c_val.current is False and c_val.stale is True
    assert "linked_parameter_unusable" in c_val.reasons
    with pytest.raises(fm.FluidMeasurementError) as e_val:
        studio_service.measure_geometry_fluid(gen.workspace_id, gen.run_id, selection=sel)
    assert e_val.value.code == "linked_parameter_unusable"

    # 2. Same value, changed revision (updated_at) -> stale.
    with open_sqlite_connection() as conn:
        conn.execute(
            "UPDATE parameters SET value = 10.0, updated_at = '2026-10-16T01:00:00Z' WHERE id = ?",
            (gen.parameter_id,),
        )
        conn.commit()
    assert "linked_parameter_unusable" in studio_service.geometry_measurement_currency(gen.workspace_id, record).reasons

    # 3. Changed unit (incompatible) -> stale.
    with open_sqlite_connection() as conn:
        conn.execute(
            "UPDATE parameters SET unit = 'kg', updated_at = '2026-10-15T00:00:00Z' WHERE id = ?",
            (gen.parameter_id,),
        )
        conn.commit()
    assert "linked_parameter_unusable" in studio_service.geometry_measurement_currency(gen.workspace_id, record).reasons

    # 4. Restored parameter marked stale via freshness_marks -> stale.
    inv_id = str(uuid4())
    sup_id = str(uuid4())
    rep_id = str(uuid4())
    with open_sqlite_connection() as conn:
        conn.execute(
            "UPDATE parameters SET unit = 'mm', value = 10.0, updated_at = '2026-10-15T00:00:00Z' WHERE id = ?",
            (gen.parameter_id,),
        )
        conn.execute(
            """INSERT INTO parameters
               (id, workspace_id, name, value, unit, status, lifecycle_state, created_at, updated_at)
               VALUES (?, ?, ?, 1.0, 'mm', 'superseded', 'superseded', '2026-10-15T00:00:00Z', '2026-10-15T00:00:00Z')""",
            (sup_id, gen.workspace_id, f"sup_{sup_id[:6]}"),
        )
        conn.execute(
            """INSERT INTO parameters
               (id, workspace_id, name, value, unit, status, lifecycle_state, created_at, updated_at)
               VALUES (?, ?, ?, 2.0, 'mm', 'canonical', 'active', '2026-10-16T02:00:00Z', '2026-10-16T02:00:00Z')""",
            (rep_id, gen.workspace_id, f"rep_{rep_id[:6]}"),
        )
        conn.execute(
            """INSERT INTO freshness_invalidations
               (id, workspace_id, superseded_parameter_id, replacement_parameter_id,
                source_graph_digest, affected_count, unresolved_diagnostic_count, cycle_count, created_at)
               VALUES (?, ?, ?, ?, 'sha256:0', 1, 0, 0, '2026-10-16T02:00:00Z')""",
            (inv_id, gen.workspace_id, sup_id, rep_id),
        )
        conn.execute(
            """INSERT INTO freshness_marks
               (id, workspace_id, invalidation_id, record_ref, record_kind, record_id,
                reason_code, path_json, path_digest, created_at)
               VALUES (?, ?, ?, ?, 'parameter', ?, 'upstream_superseded', '[]', 'sha256:0', '2026-10-16T02:00:00Z')""",
            (str(uuid4()), gen.workspace_id, inv_id, f"parameter:{gen.parameter_id}", gen.parameter_id),
        )
        conn.commit()
    assert "linked_parameter_unusable" in studio_service.geometry_measurement_currency(gen.workspace_id, record).reasons

    # 5. Deleted parameter -> stale.
    with open_sqlite_connection() as conn:
        conn.execute("DELETE FROM freshness_marks WHERE record_ref = ?", (f"parameter:{gen.parameter_id}",))
        conn.execute("DELETE FROM parameters WHERE id = ?", (gen.parameter_id,))
        conn.commit()
    assert "linked_parameter_unusable" in studio_service.geometry_measurement_currency(gen.workspace_id, record).reasons


def test_superseded_version_newer_run_and_unpublished_draft_edit(tmp_path: Path) -> None:
    step_path, _sha = _export_step(bd.Cylinder(10.0, 50.0), tmp_path / "curr.step")
    gen = _seed_generation(step_path.read_bytes(), unit="mm", radius=10.0, length=50.0)
    insp = studio_service.inspect_geometry_faces(gen.workspace_id, gen.run_id, expected_unit="mm", domain_id="bore")
    sel = _select_cylinder_faces(insp, expected_unit="mm", domain_id="bore")
    record = studio_service.measure_geometry_fluid(gen.workspace_id, gen.run_id, selection=sel)

    # 1. Unpublished edit to studio_drafts does NOT affect a published pin.
    with open_sqlite_connection() as conn:
        conn.execute(
            "UPDATE studio_drafts SET source = '# unpublished edit', source_sha256 = ? WHERE model_spec_id = ?",
            ("a" * 64, gen.model_spec_id),
        )
        conn.commit()
    c_draft = studio_service.geometry_measurement_currency(gen.workspace_id, record)
    assert c_draft.valid is True and c_draft.current is True and c_draft.stale is False

    # 2. Newer succeeded run of the SAME published version with different inputs offers rebind, NOT stale.
    newer_run_id = str(uuid4())
    with open_sqlite_connection() as conn:
        conn.execute(
            """INSERT INTO simulation_runs (id, workspace_id, model_version_id, status, input_payload, created_at)
               VALUES (?, ?, ?, 'succeeded', ?, '2026-10-16T00:00:00Z')""",
            (
                newer_run_id,
                gen.workspace_id,
                gen.version_id,
                json.dumps({"radius": {"value": 10.0, "unit": "mm"}, "length": {"value": 75.0, "unit": "mm"}}),
            ),
        )
        conn.commit()
    c_run = studio_service.geometry_measurement_currency(gen.workspace_id, record)
    assert c_run.valid is True and c_run.current is True and c_run.stale is False
    assert c_run.rebind_available is True and c_run.newer_run_ids == (newer_run_id,)

    # 3. Newer published version of the same model_spec_id stales the pin and blocks fresh measurement.
    v2_id = str(uuid4())
    v2_art = str(uuid4())
    with open_sqlite_connection() as conn:
        conn.execute(
            """INSERT INTO artifacts
               (id, workspace_id, filename, stored_path, artifact_type, sha256, source_ref, status, created_at)
               VALUES (?, ?, 'studio_geometry.py', ?, 'python_script', ?, ?, 'registered', '2026-10-17T00:00:00Z')""",
            (v2_art, gen.workspace_id, str(gen.source_path), gen.source_sha256, f"model_spec:{gen.model_spec_id}"),
        )
        conn.execute(
            """INSERT INTO model_versions
               (id, workspace_id, model_spec_id, version_label, implementation_artifact_id, implementation_kind, status, created_at)
               VALUES (?, ?, ?, 'Fluid Bore v2', ?, 'studio_geometry_v1', 'published', '2026-10-17T00:00:00Z')""",
            (v2_id, gen.workspace_id, gen.model_spec_id, v2_art),
        )
        conn.execute(
            """INSERT INTO studio_published_versions
               (version_id, model_spec_id, contract_json, source_sha256, contract_sha256, created_at)
               VALUES (?, ?, ?, ?, ?, '2026-10-17T00:00:00Z')""",
            (
                v2_id,
                gen.model_spec_id,
                json.dumps(gen.contract, sort_keys=True, separators=(",", ":")),
                gen.source_sha256,
                gen.contract_sha256,
            ),
        )
        conn.commit()
    c_sup = studio_service.geometry_measurement_currency(gen.workspace_id, record)
    assert c_sup.valid is True and c_sup.current is False and c_sup.stale is True and c_sup.superseded is True
    assert "source_version_superseded" in c_sup.reasons
    with pytest.raises(fm.FluidMeasurementError) as e_sup:
        studio_service.measure_geometry_fluid(gen.workspace_id, gen.run_id, selection=sel)
    assert e_sup.value.code == "source_version_superseded"


def test_record_digest_tampering_caught_by_currency_and_pipe_check(tmp_path: Path) -> None:
    step_path, _sha = _export_step(bd.Cylinder(10.0, 50.0), tmp_path / "tamper.step")
    gen = _seed_generation(step_path.read_bytes(), unit="mm")
    insp = studio_service.inspect_geometry_faces(gen.workspace_id, gen.run_id, expected_unit="mm", domain_id="bore")
    sel = _select_cylinder_faces(insp, expected_unit="mm", domain_id="bore")
    record = studio_service.measure_geometry_fluid(gen.workspace_id, gen.run_id, selection=sel)

    tampered = record.model_copy(update={"total_surface_area_m2": record.total_surface_area_m2 * 2.0})
    curr = studio_service.geometry_measurement_currency(gen.workspace_id, tampered)
    assert curr.valid is False and curr.current is False and curr.stale is True
    assert curr.reasons == ("record_digest_mismatch",)
    with pytest.raises(fm.FluidMeasurementError) as e_pipe:
        fm.verify_pipe_inner_diameter(gen.workspace_id, tampered, 0.020)
    assert e_pipe.value.code == "record_digest_mismatch"


def _forge_with_recomputed_digest(record: fm.FluidMeasurementRecord, **updates: Any) -> fm.FluidMeasurementRecord:
    data = record.model_dump(mode="json")
    data.update(updates)
    data.pop("record_digest", None)
    digest = fm._sha256_json(data)
    data["record_digest"] = digest
    forged = fm.FluidMeasurementRecord.model_validate(data)
    assert forged.digest_valid() is True
    return forged


def test_check_measurement_currency_rejects_forged_recomputed_digest_and_bore(tmp_path: Path) -> None:
    step_path, _sha = _export_step(bd.Cylinder(10.0, 50.0), tmp_path / "forge_cyl.step")
    gen = _seed_generation(step_path.read_bytes(), unit="mm", radius=10.0, length=50.0)
    insp = studio_service.inspect_geometry_faces(gen.workspace_id, gen.run_id, expected_unit="mm", domain_id="bore")
    sel = _select_cylinder_faces(insp, expected_unit="mm", domain_id="bore")
    record = studio_service.measure_geometry_fluid(gen.workspace_id, gen.run_id, selection=sel)

    # Genuine unmodified record passes fresh pinned STEP verification.
    ok_curr = studio_service.geometry_measurement_currency(gen.workspace_id, record)
    assert ok_curr.valid is True and ok_curr.current is True and ok_curr.stale is False

    # 1. Forged top-level surface area with recomputed digest.
    forged_total = _forge_with_recomputed_digest(record, total_surface_area_m2=record.total_surface_area_m2 * 2.0)
    c_total = studio_service.geometry_measurement_currency(gen.workspace_id, forged_total)
    assert c_total.valid is False and c_total.current is False and c_total.stale is True
    assert c_total.reasons == ("measurement_mismatch",)
    assert "total_surface_area_m2" in c_total.detail["mismatched_fields"]

    # 2. Forged individual typed measures with recomputed digest.
    for field_name in ("inlet_area", "outlet_area", "wetted_wall_area", "fluid_volume", "flow_path_length"):
        orig_measure = getattr(record, field_name).model_dump(mode="json")
        orig_measure["value"] = orig_measure["value"] * 1.25
        forged = _forge_with_recomputed_digest(record, **{field_name: orig_measure})
        curr = studio_service.geometry_measurement_currency(gen.workspace_id, forged)
        assert curr.valid is False and curr.current is False and curr.stale is True
        assert curr.reasons == ("measurement_mismatch",)
        assert field_name in curr.detail["mismatched_fields"]

    # 3. Forged straight_circular_bore fields with recomputed digest.
    forged_bore_data = record.straight_circular_bore.model_dump(mode="json")
    forged_bore_data["length_m"] = forged_bore_data["length_m"] * 3.0
    forged_bore = _forge_with_recomputed_digest(record, straight_circular_bore=forged_bore_data)
    c_bore = studio_service.geometry_measurement_currency(gen.workspace_id, forged_bore)
    assert c_bore.valid is False and c_bore.current is False and c_bore.stale is True
    assert c_bore.reasons == ("measurement_mismatch",)
    assert "straight_circular_bore" in c_bore.detail["mismatched_fields"]

    # 4. Forged tolerances (attempt to loosen trusted settings) with recomputed digest.
    forged_tol = dict(record.tolerances)
    forged_tol["area_rel_tol"] = 0.5
    forged_tols = _forge_with_recomputed_digest(record, tolerances=forged_tol)
    c_tols = studio_service.geometry_measurement_currency(gen.workspace_id, forged_tols)
    assert c_tols.valid is False and c_tols.current is False and c_tols.stale is True
    assert c_tols.reasons == ("measurement_mismatch",)
    assert "tolerances" in c_tols.detail["mismatched_fields"]

    # 5. Flip straight_circular_bore.verified=True on a non-circular rectangular duct with recomputed digest.
    rect_path, _rect_sha = _export_step(bd.Box(20.0, 30.0, 40.0), tmp_path / "forge_rect.step")
    rect_gen = _seed_generation(rect_path.read_bytes(), unit="mm", radius=20.0, length=40.0)
    rect_insp = studio_service.inspect_geometry_faces(rect_gen.workspace_id, rect_gen.run_id, expected_unit="mm", domain_id="duct")
    z_faces = sorted(rect_insp["faces"], key=lambda f: f["center_m"][2])
    inlet_f = [z_faces[0]["face_id"]]
    outlet_f = [z_faces[-1]["face_id"]]
    wall_f = [f["face_id"] for f in rect_insp["faces"] if f["face_id"] not in inlet_f + outlet_f]
    rect_sel = fm.FluidDomainSelection(
        domain_id="duct",
        flow_model="fully_enclosed_fully_wetted",
        expected_unit="mm",
        inlet_faces=tuple(inlet_f),
        outlet_faces=tuple(outlet_f),
        wall_faces=tuple(wall_f),
    )
    rect_rec = studio_service.measure_geometry_fluid(rect_gen.workspace_id, rect_gen.run_id, selection=rect_sel)
    assert rect_rec.straight_circular_bore.verified is False
    fake_bore = {
        "verified": True,
        "code": None,
        "reason": None,
        "diameter_m": 0.02,
        "radius_m": 0.01,
        "length_m": 0.04,
        "axis_origin_m": [0.0, 0.0, 0.0],
        "axis_direction": [0.0, 0.0, 1.0],
        "inlet_normal_dot_axis": -1.0,
        "outlet_normal_dot_axis": 1.0,
        "inlet_outlet_normal_dot": -1.0,
        "inlet_outlet_area_rel_diff": 0.0,
        "wall_area_rel_error": 0.0,
        "volume_rel_error": 0.0,
    }
    forged_rect = _forge_with_recomputed_digest(rect_rec, straight_circular_bore=fake_bore)
    c_rect = studio_service.geometry_measurement_currency(rect_gen.workspace_id, forged_rect)
    assert c_rect.valid is False and c_rect.current is False and c_rect.stale is True
    assert c_rect.reasons == ("measurement_mismatch",)
    assert "straight_circular_bore" in c_rect.detail["mismatched_fields"]

    # 6. Forged record against a superseded generation must still be invalid (not merely stale).
    v2_id, v2_art = str(uuid4()), str(uuid4())
    with open_sqlite_connection() as conn:
        conn.execute(
            """INSERT INTO artifacts
               (id, workspace_id, filename, stored_path, artifact_type, sha256, source_ref, status, created_at)
               VALUES (?, ?, 'studio_geometry.py', ?, 'python_script', ?, ?, 'registered', '2026-10-18T00:00:00Z')""",
            (v2_art, gen.workspace_id, str(gen.source_path), gen.source_sha256, f"model_spec:{gen.model_spec_id}"),
        )
        conn.execute(
            """INSERT INTO model_versions
               (id, workspace_id, model_spec_id, version_label, implementation_artifact_id, implementation_kind, status, created_at)
               VALUES (?, ?, ?, 'Fluid Bore v2', ?, 'studio_geometry_v1', 'published', '2026-10-18T00:00:00Z')""",
            (v2_id, gen.workspace_id, gen.model_spec_id, v2_art),
        )
        conn.execute(
            """INSERT INTO studio_published_versions
               (version_id, model_spec_id, contract_json, source_sha256, contract_sha256, created_at)
               VALUES (?, ?, ?, ?, ?, '2026-10-18T00:00:00Z')""",
            (
                v2_id,
                gen.model_spec_id,
                json.dumps(gen.contract, sort_keys=True, separators=(",", ":")),
                gen.source_sha256,
                gen.contract_sha256,
            ),
        )
        conn.commit()
    c_sup_forged = studio_service.geometry_measurement_currency(gen.workspace_id, forged_total)
    assert c_sup_forged.valid is False and c_sup_forged.superseded is True
    assert c_sup_forged.reasons == ("measurement_mismatch",)


def test_pinned_reads_reject_parent_directory_symlink_swaps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil

    step_path, sha = _export_step(bd.Cylinder(10.0, 50.0), tmp_path / "sym_base.step")

    # 1. Direct list_step_faces & step_verifier.py reject a symlinked parent dir holding identical bytes.
    real_parent = tmp_path / "real_parent"
    real_parent.mkdir()
    (real_parent / "model.step").write_bytes(step_path.read_bytes())
    sym_parent = tmp_path / "sym_parent"
    sym_parent.symlink_to(real_parent)
    with pytest.raises(fm.FluidMeasurementError) as e_dir:
        fm.list_step_faces(sym_parent / "model.step", expected_step_sha256=sha, expected_unit="mm")
    assert e_dir.value.code == "step_file_invalid"
    with pytest.raises(fm.FluidMeasurementError) as e_ver:
        fm._invoke_step_verifier(
            {
                "mode": "inspect",
                "step_path": str(sym_parent / "model.step"),
                "expected_step_sha256": sha,
                "expected_unit": "mm",
                "domain_id": "bore",
            },
            timeout_seconds=30.0,
        )
    assert e_ver.value.code == "step_file_invalid"
    with pytest.raises(fm.FluidMeasurementError) as e_ver_root:
        fm._invoke_step_verifier(
            {
                "mode": "inspect",
                "step_path": str(sym_parent / "model.step"),
                "root_dir": str(tmp_path),
                "expected_step_sha256": sha,
                "expected_unit": "mm",
                "domain_id": "bore",
            },
            timeout_seconds=30.0,
        )
    assert e_ver_root.value.code == "step_file_invalid"

    # 2. Generation reads reject swapped geometry/, runs/<run_id>/, model_implementations/<ver_id>/, and workspaces/.
    gen = _seed_generation(step_path.read_bytes(), unit="mm", radius=10.0, length=50.0)
    insp = studio_service.inspect_geometry_faces(gen.workspace_id, gen.run_id, expected_unit="mm", domain_id="bore")
    sel = _select_cylinder_faces(insp, expected_unit="mm", domain_id="bore")
    record = studio_service.measure_geometry_fluid(gen.workspace_id, gen.run_id, selection=sel)

    # 2a. Swap runs/<run_id>/geometry -> symlink to identical copy.
    geom_dir = gen.step_path.parent
    geom_backup = tmp_path / "geom_backup"
    shutil.move(str(geom_dir), str(geom_backup))
    geom_dir.symlink_to(geom_backup)
    try:
        with pytest.raises(fm.FluidMeasurementError) as e_geom_sym:
            studio_service.inspect_geometry_faces(gen.workspace_id, gen.run_id, expected_unit="mm", domain_id="bore")
        assert e_geom_sym.value.code == "studio_artifact_invalid"
        with pytest.raises(fm.FluidMeasurementError) as e_meas_sym:
            studio_service.measure_geometry_fluid(gen.workspace_id, gen.run_id, selection=sel)
        assert e_meas_sym.value.code == "studio_artifact_invalid"
        curr_sym = studio_service.geometry_measurement_currency(gen.workspace_id, record)
        assert curr_sym.valid is False and curr_sym.current is False and curr_sym.stale is True
        assert curr_sym.reasons == ("studio_artifact_invalid",)
        # Also reject a symlinked alias path passed to measure_fluid_step.
        with pytest.raises(fm.FluidMeasurementError) as e_alias:
            fm.measure_fluid_step(geom_backup / "model.step", selection=sel, provenance=gen.make_provenance(sel))
        assert e_alias.value.code == "studio_artifact_invalid"
    finally:
        geom_dir.unlink()
        shutil.move(str(geom_backup), str(geom_dir))

    # 2b. Swap runs/<run_id> (grandparent) -> symlink to identical copy.
    r_dir = geom_dir.parent
    r_backup = tmp_path / "run_backup"
    shutil.move(str(r_dir), str(r_backup))
    r_dir.symlink_to(r_backup)
    try:
        with pytest.raises(fm.FluidMeasurementError) as e_run_sym:
            fm.verify_studio_geometry_generation(gen.workspace_id, gen.run_id)
        assert e_run_sym.value.code == "studio_artifact_invalid"
    finally:
        r_dir.unlink()
        shutil.move(str(r_backup), str(r_dir))

    # 2c. Swap model_implementations/<version_id> (source parent) -> symlink to identical copy.
    src_dir = gen.source_path.parent
    src_backup = tmp_path / "src_backup"
    shutil.move(str(src_dir), str(src_backup))
    src_dir.symlink_to(src_backup)
    try:
        with pytest.raises(fm.FluidMeasurementError) as e_src_sym:
            fm.verify_studio_geometry_generation(gen.workspace_id, gen.run_id)
        assert e_src_sym.value.code == "studio_source_invalid"
    finally:
        src_dir.unlink()
        shutil.move(str(src_backup), str(src_dir))

    # 2d. Swap data_root/workspaces -> symlink to identical copy.
    from app.core.paths import build_paths

    ws_root = build_paths().workspaces_dir
    ws_backup = tmp_path / "ws_backup"
    shutil.move(str(ws_root), str(ws_backup))
    ws_root.symlink_to(ws_backup)
    try:
        with pytest.raises(fm.FluidMeasurementError) as e_ws_sym:
            fm.verify_studio_geometry_generation(gen.workspace_id, gen.run_id)
        assert e_ws_sym.value.code == "studio_source_invalid"
    finally:
        ws_root.unlink()
        shutil.move(str(ws_backup), str(ws_root))

    # 2e. measure_fluid_step rejects a symlinked alias path even when the pinned dir is real.
    alias_dir = tmp_path / "alias_geom"
    alias_dir.symlink_to(geom_dir)
    with pytest.raises(fm.FluidMeasurementError) as e_step_alias:
        fm.measure_fluid_step(alias_dir / "model.step", selection=sel, provenance=gen.make_provenance(sel))
    assert e_step_alias.value.code == "step_path_mismatch"

    # 2f. TOCTOU swap right after host verification returns and before step_verifier opens the file.
    orig_invoke = fm._invoke_step_verifier

    def swap_then_invoke(request: dict[str, Any], *, timeout_seconds: float) -> dict[str, Any]:
        toctou_backup = tmp_path / "toctou_geom_backup"
        shutil.move(str(geom_dir), str(toctou_backup))
        geom_dir.symlink_to(toctou_backup)
        try:
            return orig_invoke(request, timeout_seconds=timeout_seconds)
        finally:
            geom_dir.unlink()
            shutil.move(str(toctou_backup), str(geom_dir))

    monkeypatch.setattr(fm, "_invoke_step_verifier", swap_then_invoke)
    with pytest.raises(fm.FluidMeasurementError) as e_toctou:
        studio_service.measure_geometry_fluid(gen.workspace_id, gen.run_id, selection=sel)
    assert e_toctou.value.code == "step_file_invalid"


def test_runner_registration_admits_optional_ports_as_hints_and_rejects_unknown_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.runner import guarded_service
    from app.modules.runner import service as runner_service
    from app.modules.runner.models import RunnerJobCreate
    from app.modules.studio_runtime import worker as studio_worker

    _ensure_storage("main")
    monkeypatch.setenv("JARVISOS_STUDIO_USER_CODE_ENABLED", "1")
    get_settings.cache_clear()
    try:
        monkeypatch.setattr(runtime, "status", lambda: {"enabled": True, "available": True, "reason": None})

        def _publish_geom_version(source_text: str) -> str:
            model_spec_id = str(uuid4())
            version_id = str(uuid4())
            source_artifact_id = str(uuid4())
            contract = {
                "category": "geometry",
                "inputs": [
                    {"name": "radius", "label": "Radius", "unit": "mm", "description": "Bore radius"},
                    {"name": "length", "label": "Length", "unit": "mm", "description": "Bore length"},
                ],
            }
            contract_json = json.dumps(contract, sort_keys=True, separators=(",", ":"))
            contract_sha = _sha256_bytes(contract_json.encode("utf-8"))
            input_contract_payload, input_contract_sha = studio_service._input_contract(contract)
            source_bytes = source_text.encode("utf-8")
            source_sha = _sha256_bytes(source_bytes)
            source_path = model_implementation_root("main") / version_id / "studio_geometry.py"
            source_path.parent.mkdir(parents=True, exist_ok=True)
            source_path.write_bytes(source_bytes)
            now = "2026-10-15T00:00:00Z"
            with open_sqlite_connection() as conn:
                conn.execute(
                    """INSERT INTO model_specs (id, workspace_id, title, engineering_question, status, created_at, updated_at)
                       VALUES (?, 'main', 'Runner Ports Bore', 'Measure bore?', 'published', ?, ?)""",
                    (model_spec_id, now, now),
                )
                conn.execute(
                    """INSERT INTO artifacts
                       (id, workspace_id, filename, stored_path, artifact_type, sha256, source_ref, status, created_at)
                       VALUES (?, 'main', 'studio_geometry.py', ?, 'python_script', ?, ?, 'registered', ?)""",
                    (source_artifact_id, str(source_path), source_sha, f"model_spec:{model_spec_id}", now),
                )
                conn.execute(
                    """INSERT INTO model_versions
                       (id, workspace_id, model_spec_id, version_label, implementation_artifact_id,
                        implementation_kind, status, input_contract_payload, input_contract_sha256, created_at)
                       VALUES (?, 'main', ?, 'v1', ?, 'studio_geometry_v1', 'published', ?, ?, ?)""",
                    (version_id, model_spec_id, source_artifact_id, input_contract_payload, input_contract_sha, now),
                )
                conn.execute(
                    """INSERT INTO studio_published_versions
                       (version_id, model_spec_id, contract_json, source_sha256, contract_sha256, created_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (version_id, model_spec_id, contract_json, source_sha, contract_sha, now),
                )
                conn.commit()
            return version_id

        def _make_fake_run(shape_result: Any, *, facts_override: Any = None):
            def _fake_run(request: runtime.RunRequest, *, profile: str = "calculation", artifact_dir: Path | None = None):
                assert profile == "geometry" and artifact_dir is not None
                artifact_dir.mkdir(parents=True, exist_ok=True)
                facts = studio_worker._geometry(shape_result, artifact_dir=str(artifact_dir))
                if facts_override is not None:
                    facts = facts_override(facts)
                artifacts = []
                for name in runtime.ARTIFACT_NAMES:
                    p = artifact_dir / name
                    data = p.read_bytes()
                    artifacts.append(
                        runtime.Artifact(name=name, sha256=_sha256_bytes(data), size_bytes=len(data))
                    )
                return runtime.RunRecord(
                    source_sha256=_sha256_bytes(request.source.encode("utf-8")),
                    limits=runtime.AppliedLimits(
                        wall_seconds=120,
                        cpu_seconds=480,
                        memory_bytes=4 * 1024**3,
                        processes=32,
                        file_bytes=64 * 1024**2,
                    ),
                    mechanism="test-worker-geometry",
                    duration_seconds=0.1,
                    classification="ok",
                    result=facts,
                    profile="geometry",
                    artifacts=artifacts,
                )

            return _fake_run

        cyl_shape = bd.Cylinder(12.5, 80.0)
        ports_payload = {
            "inlet": {
                "origin": [999.0, 0.0, 0.0],
                "direction": [0, 0, -1],
                "interface": "tube",
                "outer_d": 500.0,
                "wall_t": 0.0,
            },
            "sensor_pad": {
                "origin": [0, 12.5, 0],
                "direction": [0.0, 1.0, 0.0],
                "interface": "pad",
                "pad_d": 6,
            },
        }
        v_ports = _publish_geom_version("# cylinder with forged port hints\n")
        input_set = {"radius": {"value": 12.5, "unit": "mm"}, "length": {"value": 80.0, "unit": "mm"}}

        # 1. Valid optional ports survive production runner registration as worker hints only.
        monkeypatch.setattr(runtime, "run", _make_fake_run({"shape": cyl_shape, "ports": ports_payload}))
        created = guarded_service.create_runner_job(
            "main", RunnerJobCreate(model_version_id=v_ports, input_set=input_set)
        )
        ran = runner_service.run_runner_job(created.runner_job.id)
        assert ran.runner_job.status == "succeeded", ran.error
        assert ran.output is not None
        assert ran.output["facts_schema_version"] == runner_service.STUDIO_GEOMETRY_FACTS_SCHEMA_VERSION
        assert ran.output["worker_hints_only"] is True
        assert ran.output["geometry"]["ports"] == {
            "inlet": {
                "origin": [999.0, 0.0, 0.0],
                "direction": [0.0, 0.0, -1.0],
                "interface": "tube",
                "outer_d": 500.0,
                "wall_t": 0.0,
            },
            "sensor_pad": {
                "origin": [0.0, 12.5, 0.0],
                "direction": [0.0, 1.0, 0.0],
                "interface": "pad",
                "pad_d": 6.0,
            },
        }
        with open_sqlite_connection() as conn:
            facts_row = conn.execute(
                """SELECT a.stored_path FROM run_artifacts ra
                   JOIN artifacts a ON a.id = ra.artifact_id
                   WHERE ra.simulation_run_id = ? AND a.filename = 'result.json'""",
                (ran.simulation_run.id,),
            ).fetchone()
        assert facts_row is not None
        persisted = json.loads(Path(facts_row["stored_path"]).read_text(encoding="utf-8"))
        assert persisted["facts_schema_version"] == runner_service.STUDIO_GEOMETRY_FACTS_SCHEMA_VERSION
        assert persisted["worker_hints_only"] is True
        assert persisted["geometry"]["ports"] == ran.output["geometry"]["ports"]

        # Host STEP measurement ignores the forged port hints completely.
        insp = studio_service.inspect_geometry_faces("main", ran.simulation_run.id, expected_unit="mm", domain_id="bore")
        sel = _select_cylinder_faces(insp, expected_unit="mm", domain_id="bore")
        measured = studio_service.measure_geometry_fluid("main", ran.simulation_run.id, selection=sel)
        assert measured.provenance.worker_hints_used is False
        assert measured.flow_path_length.value == pytest.approx(0.080, rel=1e-8)
        assert measured.inlet_area.value == pytest.approx(math.pi * 0.0125**2, rel=1e-8)
        assert measured.outlet_area.value == pytest.approx(math.pi * 0.0125**2, rel=1e-8)
        fm.verify_pipe_inner_diameter("main", measured, 0.025)

        # 2. Without ports, registration omits the 'ports' key while keeping schema metadata.
        v_plain = _publish_geom_version("# plain cylinder without ports\n")
        monkeypatch.setattr(runtime, "run", _make_fake_run(cyl_shape))
        created_plain = guarded_service.create_runner_job(
            "main", RunnerJobCreate(model_version_id=v_plain, input_set=input_set)
        )
        ran_plain = runner_service.run_runner_job(created_plain.runner_job.id)
        assert ran_plain.runner_job.status == "succeeded", ran_plain.error
        assert ran_plain.output is not None
        assert ran_plain.output["facts_schema_version"] == runner_service.STUDIO_GEOMETRY_FACTS_SCHEMA_VERSION
        assert ran_plain.output["worker_hints_only"] is True
        assert "ports" not in ran_plain.output["geometry"]

        # 3. Empty ports dict is preserved.
        v_empty = _publish_geom_version("# cylinder with empty ports\n")
        monkeypatch.setattr(runtime, "run", _make_fake_run({"shape": cyl_shape, "ports": {}}))
        created_empty = guarded_service.create_runner_job(
            "main", RunnerJobCreate(model_version_id=v_empty, input_set=input_set)
        )
        ran_empty = runner_service.run_runner_job(created_empty.runner_job.id)
        assert ran_empty.runner_job.status == "succeeded", ran_empty.error
        assert ran_empty.output is not None and ran_empty.output["geometry"]["ports"] == {}

        # 4. Unknown keys and malformed port/fact payloads fail production registration with no artifacts.
        bad_cases = [
            lambda f: {**f, "extra": 123},
            lambda f: {**f, "flow_path_length": 0.05},
            lambda f: {**f, "worker_hints_only": False},
            lambda f: {**f, "facts_schema_version": "other"},
            lambda f: {**f, "valid": "true"},
            lambda f: {**f, "solids": True},
            lambda f: {**f, "volume": float("nan")},
            lambda f: {**f, "ports": None},
            lambda f: {**f, "ports": ["inlet"]},
            lambda f: {**f, "ports": {"in-let": {"origin": [0, 0, 0], "direction": [1, 0, 0], "interface": "pad", "pad_d": 5}}},
            lambda f: {**f, "ports": {"inlet": {"origin": [0, 0, 0], "direction": [1, 0, 0], "interface": "tube", "outer_d": 10, "wall_t": 1, "pad_d": 5}}},
            lambda f: {**f, "ports": {"pad1": {"origin": [0, 0, 0], "direction": [1, 0, 0], "interface": "pad", "pad_d": 5, "outer_d": 10}}},
            lambda f: {**f, "ports": {"inlet": {"origin": [True, 0, 0], "direction": [1, 0, 0], "interface": "pad", "pad_d": 5}}},
            lambda f: {**f, "ports": {"inlet": {"origin": [0, 0, 0], "direction": [0, 0, 0], "interface": "pad", "pad_d": 5}}},
            lambda f: {**f, "ports": {"inlet": {"origin": [0, 0, 0], "direction": [1, 0, 0], "interface": "tube", "outer_d": 10, "wall_t": 5}}},
            lambda f: {**f, "ports": {"inlet": {"origin": [0, 0, 0], "direction": [1, 0, 0]}}},
        ]
        for idx, mutate in enumerate(bad_cases):
            v_bad = _publish_geom_version(f"# bad facts case {idx}\n")
            monkeypatch.setattr(runtime, "run", _make_fake_run(cyl_shape, facts_override=mutate))
            created_bad = guarded_service.create_runner_job(
                "main", RunnerJobCreate(model_version_id=v_bad, input_set=input_set)
            )
            ran_bad = runner_service.run_runner_job(created_bad.runner_job.id)
            assert ran_bad.runner_job.status == "failed", f"Case {idx} unexpectedly succeeded"
            assert ran_bad.error is not None and ran_bad.error["code"] == "runner_result_invalid_json", f"Case {idx}: {ran_bad.error}"
            with open_sqlite_connection() as conn:
                count = conn.execute(
                    "SELECT COUNT(*) FROM run_artifacts WHERE simulation_run_id = ?",
                    (ran_bad.simulation_run.id,),
                ).fetchone()[0]
            assert count == 0, f"Case {idx} registered artifacts despite refusal"
    finally:
        get_settings.cache_clear()


def test_verify_pipe_inner_diameter_requires_pinned_fresh_currency_fixed_tol_and_finite_math(
    tmp_path: Path,
) -> None:
    step_path, _sha = _export_step(bd.Cylinder(10.0, 50.0), tmp_path / "pipe_guard.step")
    gen = _seed_generation(step_path.read_bytes(), unit="mm", radius=10.0, length=50.0, link_parameter=True)
    insp = studio_service.inspect_geometry_faces(gen.workspace_id, gen.run_id, expected_unit="mm", domain_id="bore")
    sel = _select_cylinder_faces(insp, expected_unit="mm", domain_id="bore")
    record = studio_service.measure_geometry_fluid(gen.workspace_id, gen.run_id, selection=sel)

    # Genuine fresh record passes and returns currency evidence.
    curr = fm.verify_pipe_inner_diameter(gen.workspace_id, record, 0.020)
    assert curr.valid is True and curr.current is True and curr.stale is False

    # 1. Caller cannot loosen tolerance via area_rel_tol.
    with pytest.raises(TypeError):
        fm.verify_pipe_inner_diameter(gen.workspace_id, record, 0.050, area_rel_tol=1.0)  # type: ignore[call-arg]

    # 2. Forged record with recomputed valid digest is rejected via fresh check_measurement_currency.
    forged_inlet = record.inlet_area.model_dump(mode="json")
    forged_inlet["value"] = math.pi * (0.050**2) / 4.0
    forged_outlet = record.outlet_area.model_dump(mode="json")
    forged_outlet["value"] = math.pi * (0.050**2) / 4.0
    forged_tol = dict(record.tolerances)
    forged_tol["area_rel_tol"] = 0.99
    forged_rehashed = _forge_with_recomputed_digest(
        record,
        inlet_area=forged_inlet,
        outlet_area=forged_outlet,
        tolerances=forged_tol,
    )
    assert forged_rehashed.digest_valid() is True
    with pytest.raises(fm.FluidMeasurementError) as e_forged:
        fm.verify_pipe_inner_diameter(gen.workspace_id, forged_rehashed, 0.050)
    assert e_forged.value.code == "measurement_mismatch"

    # 3. Forged straight_circular_bore.verified=True on a non-circular box is rejected before bore check.
    box_path, _box_sha = _export_step(bd.Box(20.0, 30.0, 40.0), tmp_path / "pipe_guard_box.step")
    box_gen = _seed_generation(box_path.read_bytes(), unit="mm", radius=20.0, length=40.0)
    box_insp = studio_service.inspect_geometry_faces(box_gen.workspace_id, box_gen.run_id, expected_unit="mm", domain_id="duct")
    z_faces = sorted(box_insp["faces"], key=lambda f: f["center_m"][2])
    box_sel = fm.FluidDomainSelection(
        domain_id="duct",
        flow_model="fully_enclosed_fully_wetted",
        expected_unit="mm",
        inlet_faces=(z_faces[0]["face_id"],),
        outlet_faces=(z_faces[-1]["face_id"],),
        wall_faces=tuple(f["face_id"] for f in box_insp["faces"] if f["face_id"] not in {z_faces[0]["face_id"], z_faces[-1]["face_id"]}),
    )
    box_rec = studio_service.measure_geometry_fluid(box_gen.workspace_id, box_gen.run_id, selection=box_sel)
    forged_box = _forge_with_recomputed_digest(
        box_rec,
        straight_circular_bore={
            "verified": True,
            "code": None,
            "reason": None,
            "diameter_m": 0.02,
            "radius_m": 0.01,
            "length_m": 0.04,
            "axis_origin_m": [0.0, 0.0, 0.0],
            "axis_direction": [0.0, 0.0, 1.0],
            "inlet_normal_dot_axis": -1.0,
            "outlet_normal_dot_axis": 1.0,
            "inlet_outlet_normal_dot": -1.0,
            "inlet_outlet_area_rel_diff": 0.0,
            "wall_area_rel_error": 0.0,
            "volume_rel_error": 0.0,
        },
    )
    with pytest.raises(fm.FluidMeasurementError) as e_box:
        fm.verify_pipe_inner_diameter(box_gen.workspace_id, forged_box, 0.02)
    assert e_box.value.code == "measurement_mismatch"

    # 4. Wrong workspace is rejected.
    with pytest.raises(fm.FluidMeasurementError) as e_ws:
        fm.verify_pipe_inner_diameter("other-workspace", record, 0.020)
    assert e_ws.value.code == "workspace_mismatch"

    # 5. Numerical overflow, underflow, non-finite, non-positive, boolean, and huge int are rejected cleanly.
    for bad_d in (
        float("nan"),
        float("inf"),
        float("-inf"),
        0.0,
        -0.02,
        True,
        1e154,
        1e155,
        1e200,
        1e308,
        10**400,
        1e-200,
    ):
        with pytest.raises(fm.FluidMeasurementError) as e_num:
            fm.verify_pipe_inner_diameter(gen.workspace_id, record, bad_d)  # type: ignore[arg-type]
        assert e_num.value.code == "non_finite_value", f"Expected non_finite_value for {bad_d!r}"

    # 6. Overflow guards in helpers never raise raw OverflowError.
    assert fm._is_finite_number(10**400) is False
    assert fm._is_unit_vector((1e200, 0.0, 0.0)) is False

    # 7. Unusable linked parameter makes verify_pipe_inner_diameter refuse.
    assert gen.parameter_id is not None
    with open_sqlite_connection() as conn:
        conn.execute(
            "UPDATE parameters SET value = value + 1.0 WHERE id = ?",
            (gen.parameter_id,),
        )
        conn.commit()
    with pytest.raises(fm.FluidMeasurementError) as e_link:
        fm.verify_pipe_inner_diameter(gen.workspace_id, record, 0.020)
    assert e_link.value.code == "linked_parameter_unusable"

    # 8. Superseded published version makes verify_pipe_inner_diameter refuse.
    step2_path, _sha2 = _export_step(bd.Cylinder(10.0, 50.0), tmp_path / "pipe_guard_v2.step")
    gen_v2 = _seed_generation(step2_path.read_bytes(), unit="mm", radius=10.0, length=50.0)
    insp_v2 = studio_service.inspect_geometry_faces(gen_v2.workspace_id, gen_v2.run_id, expected_unit="mm", domain_id="bore")
    sel_v2 = _select_cylinder_faces(insp_v2, expected_unit="mm", domain_id="bore")
    rec_v2 = studio_service.measure_geometry_fluid(gen_v2.workspace_id, gen_v2.run_id, selection=sel_v2)
    v2_id, v2_art = str(uuid4()), str(uuid4())
    with open_sqlite_connection() as conn:
        conn.execute(
            """INSERT INTO artifacts
               (id, workspace_id, filename, stored_path, artifact_type, sha256, source_ref, status, created_at)
               VALUES (?, ?, 'studio_geometry.py', ?, 'python_script', ?, ?, 'registered', '2026-10-18T00:00:00Z')""",
            (v2_art, gen_v2.workspace_id, str(gen_v2.source_path), gen_v2.source_sha256, f"model_spec:{gen_v2.model_spec_id}"),
        )
        conn.execute(
            """INSERT INTO model_versions
               (id, workspace_id, model_spec_id, version_label, implementation_artifact_id, implementation_kind, status, created_at)
               VALUES (?, ?, ?, 'Pipe Guard v2', ?, 'studio_geometry_v1', 'published', '2026-10-18T00:00:00Z')""",
            (v2_id, gen_v2.workspace_id, gen_v2.model_spec_id, v2_art),
        )
        conn.execute(
            """INSERT INTO studio_published_versions
               (version_id, model_spec_id, contract_json, source_sha256, contract_sha256, created_at)
               VALUES (?, ?, ?, ?, ?, '2026-10-18T00:00:00Z')""",
            (
                v2_id,
                gen_v2.model_spec_id,
                json.dumps(gen_v2.contract, sort_keys=True, separators=(",", ":")),
                gen_v2.source_sha256,
                gen_v2.contract_sha256,
            ),
        )
        conn.commit()
    with pytest.raises(fm.FluidMeasurementError) as e_sup:
        fm.verify_pipe_inner_diameter(gen_v2.workspace_id, rec_v2, 0.020)
    assert e_sup.value.code == "source_version_superseded"


def test_invoke_step_verifier_bounded_io_preserves_complete_results_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import signal

    def _run_fake_script(code: str) -> Path:
        script = tmp_path / f"fake_verifier_{uuid4().hex}.py"
        script.write_text(code, encoding="utf-8")
        return script

    # 1. Complete legitimate large stdout JSON (> 64 KiB) is preserved without truncation.
    large_payload = "A" * 100_000
    script_ok = _run_fake_script(
        f'import json, sys; sys.stdout.buffer.write(json.dumps({{"ok": True, "blob": "{large_payload}"}}).encode())\n'
    )
    monkeypatch.setattr(fm, "_VERIFIER_SCRIPT", script_ok)
    resp = fm._invoke_step_verifier({"mode": "inspect"}, timeout_seconds=10.0)
    assert resp["ok"] is True and resp["blob"] == large_payload

    # 2. Complete legitimate structured JSON error message (> 1000 chars) is preserved without truncation.
    long_msg = "E" * 2000
    long_ids = [f"face:{i}" for i in range(50)]
    script_err = _run_fake_script(
        "import json, sys\n"
        f"msg = {long_msg!r}\n"
        f"ids = {long_ids!r}\n"
        "sys.stdout.buffer.write(json.dumps({'ok': False, 'error': {'code': 'ambiguous_face', 'message': msg, 'identities': ids, 'detail': {'k': 'v'}}}).encode())\n"
        "raise SystemExit(2)\n"
    )
    monkeypatch.setattr(fm, "_VERIFIER_SCRIPT", script_err)
    with pytest.raises(fm.FluidMeasurementError) as e_struct:
        fm._invoke_step_verifier({"mode": "inspect"}, timeout_seconds=10.0)
    assert e_struct.value.code == "ambiguous_face"
    assert e_struct.value.message == long_msg
    assert list(e_struct.value.identities) == sorted(long_ids)

    # 3. Complete legitimate stderr (> 500 chars) is preserved without truncation when stdout is empty.
    long_stderr = "stderr-detail-" + ("Z" * 1500)
    script_stderr = _run_fake_script(f"import sys\nsys.stderr.write({long_stderr!r})\nraise SystemExit(1)\n")
    monkeypatch.setattr(fm, "_VERIFIER_SCRIPT", script_stderr)
    with pytest.raises(fm.FluidMeasurementError) as e_stderr:
        fm._invoke_step_verifier({"mode": "inspect"}, timeout_seconds=10.0)
    assert e_stderr.value.code == "worker_failed"
    assert long_stderr in e_stderr.value.message
    assert e_stderr.value.detail["stderr"] == long_stderr

    # 4. Oversized stdout is refused with worker_output_limit (no silent truncation).
    monkeypatch.setattr(fm, "MAX_VERIFIER_RESPONSE_BYTES", 1024)
    script_big_out = _run_fake_script("import sys\nsys.stdout.buffer.write(b'x' * 4096)\n")
    monkeypatch.setattr(fm, "_VERIFIER_SCRIPT", script_big_out)
    with pytest.raises(fm.FluidMeasurementError) as e_big_out:
        fm._invoke_step_verifier({"mode": "inspect"}, timeout_seconds=10.0)
    assert e_big_out.value.code == "worker_output_limit"
    assert e_big_out.value.detail["limit"] == "stdout_bytes"

    # 5. Oversized stderr with empty stdout is refused with worker_output_limit (no silent truncation).
    monkeypatch.setattr(fm, "MAX_VERIFIER_STDERR_BYTES", 1024)
    script_big_err = _run_fake_script("import sys\nsys.stderr.write('e' * 4096)\nraise SystemExit(1)\n")
    monkeypatch.setattr(fm, "_VERIFIER_SCRIPT", script_big_err)
    with pytest.raises(fm.FluidMeasurementError) as e_big_err:
        fm._invoke_step_verifier({"mode": "inspect"}, timeout_seconds=10.0)
    assert e_big_err.value.code == "worker_output_limit"
    assert e_big_err.value.detail["limit"] == "stderr_bytes"

    # 6. Limit exit codes and signals map cleanly to worker_limit.
    for rc, expected_limit in (
        (3, "memory_bytes"),
        (4, "file_bytes"),
        (5, "scratch_bytes"),
        (-int(signal.SIGXCPU), "cpu_seconds"),
        (-int(signal.SIGXFSZ), "file_bytes"),
        (-int(signal.SIGKILL), "killed"),
    ):
        err = fm._verifier_limit_error(rc)
        assert err is not None and err.code == "worker_limit" and err.detail["limit"] == expected_limit

    # 7. Timeout kills the child process group.
    script_sleep = _run_fake_script("import time\ntime.sleep(30)\n")
    monkeypatch.setattr(fm, "_VERIFIER_SCRIPT", script_sleep)
    with pytest.raises(fm.FluidMeasurementError) as e_to:
        fm._invoke_step_verifier({"mode": "inspect"}, timeout_seconds=0.3)
    assert e_to.value.code == "worker_timeout"

    # 8. Real _invoke_step_verifier never uses capture_output=True (file-backed Popen with start_new_session=True).
    captured_kwargs: dict[str, Any] = {}
    real_popen = subprocess.Popen

    def _spy_popen(args, **kwargs):
        captured_kwargs.update(kwargs)
        return real_popen(args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", _spy_popen)
    monkeypatch.setattr(fm, "_VERIFIER_SCRIPT", script_ok)
    monkeypatch.setattr(fm, "MAX_VERIFIER_RESPONSE_BYTES", 16 * 1024 * 1024)
    assert fm._invoke_step_verifier({"mode": "inspect"}, timeout_seconds=10.0)["ok"] is True
    assert captured_kwargs.get("start_new_session") is True
    assert captured_kwargs.get("env") == {}
    assert captured_kwargs.get("stdout") is not subprocess.PIPE
    assert captured_kwargs.get("stderr") is not subprocess.PIPE


def test_step_verifier_streaming_copy_and_overflow_guards(tmp_path: Path) -> None:
    import importlib.util

    verifier_path = Path(fm._VERIFIER_SCRIPT)
    spec = importlib.util.spec_from_file_location("test_step_verifier_mod", verifier_path)
    assert spec is not None and spec.loader is not None
    sv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sv)

    assert sv._finite(10**400) is False
    assert sv._norm_vec((1e200, 0.0, 0.0)) == pytest.approx(1e200)

    # Valid STEP streams into destination and verifies SHA-256.
    src_step, sha = _export_step(bd.Cylinder(10.0, 40.0), tmp_path / "stream_src.step")
    dst_step = tmp_path / "stream_dst.step"
    sv._copy_pinned_step(str(src_step), sha, dst_step, root_dir=str(tmp_path))
    assert dst_step.read_bytes() == src_step.read_bytes()

    # Wrong SHA-256 is refused.
    dst_bad = tmp_path / "stream_bad.step"
    with pytest.raises(sv.VerificationError) as e_sha:
        sv._copy_pinned_step(str(src_step), "0" * 64, dst_bad, root_dir=str(tmp_path))
    assert e_sha.value.code == "step_hash_mismatch"

    # Non-ISO header is refused.
    junk = tmp_path / "junk.step"
    junk.write_bytes(b"NOT-A-STEP-FILE")
    junk_sha = _sha256_bytes(junk.read_bytes())
    with pytest.raises(sv.VerificationError) as e_hdr:
        sv._copy_pinned_step(str(junk), junk_sha, tmp_path / "junk_dst.step", root_dir=str(tmp_path))
    assert e_hdr.value.code == "step_parse_failed"

    # Real step_verifier.py rejects oversized request with invalid_request.
    with pytest.raises(fm.FluidMeasurementError) as e_req:
        fm._invoke_step_verifier({"mode": "inspect", "pad": "x" * (fm.MAX_REQUEST_BYTES + 1)}, timeout_seconds=10.0)
    assert e_req.value.code == "invalid_request"
