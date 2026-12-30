"""Spec 519 host measurement slice: independent STEP verification, typed provenance, and adversarial tests."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import build123d as bd
import pytest
from pydantic import ValidationError

from app.core.config import get_settings
from app.modules.studio import fluid_measurements as fm
from app.modules.studio_runtime import runtime


def _export_step(shape: Any, path: Path) -> tuple[Path, str]:
    ok = bd.export_step(shape, str(path))
    assert ok, "STEP export failed"
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def _make_provenance(
    step_sha256: str,
    selection: fm.FluidDomainSelection,
    *,
    workspace_id: str = "ws-test",
    run_id: str = "run-001",
    version_id: str = "ver-001",
    model_spec_id: str | None = "spec-001",
    input_payload: dict[str, Any] | None = None,
) -> fm.MeasurementProvenance:
    inputs_json = json.dumps(input_payload or {"diameter_mm": 20.0, "length_mm": 100.0}, sort_keys=True, separators=(",", ":"))
    return fm.MeasurementProvenance(
        source_workspace_id=workspace_id,
        source_run_id=run_id,
        source_version_id=version_id,
        source_model_spec_id=model_spec_id,
        step_sha256=step_sha256,
        input_digest="sha256:" + hashlib.sha256(inputs_json.encode("utf-8")).hexdigest(),
        selection_digest=selection.digest(),
        source_contract_sha256=hashlib.sha256(b"contract").hexdigest(),
        source_code_sha256=hashlib.sha256(b"source").hexdigest(),
    )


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

    inspected = fm.list_step_faces(step_path, expected_step_sha256=sha, expected_unit="mm", domain_id="bore")
    assert inspected["unit_conversion"]["parsed_step_unit"] == "mm"
    assert inspected["unit_conversion"]["length_to_m_factor"] == pytest.approx(1e-3, rel=0, abs=0)
    assert inspected["unit_conversion"]["area_to_m2_factor"] == pytest.approx(1e-6, rel=0, abs=0)
    assert inspected["unit_conversion"]["volume_to_m3_factor"] == pytest.approx(1e-9, rel=0, abs=0)

    selection = _select_cylinder_faces(inspected, expected_unit="mm", domain_id="bore")
    prov = _make_provenance(sha, selection)
    record = fm.measure_fluid_step(step_path, selection=selection, provenance=prov)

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
    fm.verify_pipe_inner_diameter(record, 0.020)
    with pytest.raises(fm.FluidMeasurementError) as exc_info:
        fm.verify_pipe_inner_diameter(record, 0.021)
    assert exc_info.value.code == "diameter_mismatch"
    with pytest.raises(fm.FluidMeasurementError) as exc_nan:
        fm.verify_pipe_inner_diameter(record, float("nan"))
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
    record = fm.measure_fluid_step(step_path, selection=selection, provenance=_make_provenance(sha, selection))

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
    record_swapped = fm.measure_fluid_step(step_path, selection=swapped, provenance=_make_provenance(sha, swapped))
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
    record = fm.measure_fluid_step(step_path, selection=selection, provenance=_make_provenance(sha, selection))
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
    record = fm.measure_fluid_step(metre_path, selection=selection, provenance=_make_provenance(sha, selection))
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
    record = fm.measure_fluid_step(step_path, selection=selection, provenance=_make_provenance(sha, selection))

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
        fm.verify_pipe_inner_diameter(record, 0.024)
    assert exc_info.value.code == "straight_bore_required"


def test_tapered_frustum_reports_distinct_areas_without_averaging(tmp_path: Path) -> None:
    r1_mm, r2_mm, h_mm = 12.0, 8.0, 50.0
    step_path, sha = _export_step(bd.Cone(bottom_radius=r1_mm, top_radius=r2_mm, height=h_mm), tmp_path / "frustum.step")
    inspected = fm.list_step_faces(step_path, expected_step_sha256=sha, expected_unit="mm", domain_id="taper")
    selection = _select_cylinder_faces(inspected, expected_unit="mm", domain_id="taper")
    record = fm.measure_fluid_step(step_path, selection=selection, provenance=_make_provenance(sha, selection))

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
        fm.verify_pipe_inner_diameter(record, 0.020)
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
    b_rec = fm.measure_fluid_step(b_path, selection=b_sel, provenance=_make_provenance(b_sha, b_sel))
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
    h_rec = fm.measure_fluid_step(h_path, selection=h_sel, provenance=_make_provenance(h_sha, h_sel))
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
    n_rec = fm.measure_fluid_step(n_path, selection=n_sel, provenance=_make_provenance(n_sha, n_sel))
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
    sw_rec = fm.measure_fluid_step(c_path, selection=swapped_wall, provenance=_make_provenance(c_sha, swapped_wall))
    assert sw_rec.straight_circular_bore.verified is False
    assert sw_rec.straight_circular_bore.code == "non_planar_end_cap"
    assert sw_rec.flow_path_length.status == "unavailable"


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
                step_sha256=sha,
                input_digest="sha256:" + "a" * 64,
                selection_digest="sha256:" + "b" * 64,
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
    insp = fm.list_step_faces(step_path, expected_step_sha256=sha, expected_unit="mm", domain_id="box")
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
        fm.measure_fluid_step(step_path, selection=incomplete, provenance=_make_provenance(sha, incomplete))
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
        fm.measure_fluid_step(step_path, selection=unknown, provenance=_make_provenance(sha, unknown))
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
        source_workspace_id="ws",
        source_run_id="r",
        source_version_id="v",
        step_sha256=sha,
        input_digest="sha256:" + "1" * 64,
        selection_digest="sha256:" + "f" * 64,
    )
    with pytest.raises(fm.FluidMeasurementError) as e_dig:
        fm.measure_fluid_step(step_path, selection=good_sel, provenance=bad_prov)
    assert e_dig.value.code == "selection_digest_mismatch"


def test_host_rejects_nonfinite_and_tampered_verifier_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    step_path, sha = _export_step(bd.Cylinder(10.0, 50.0), tmp_path / "cyl.step")
    insp = fm.list_step_faces(step_path, expected_step_sha256=sha, expected_unit="mm", domain_id="bore")
    sel = _select_cylinder_faces(insp, expected_unit="mm", domain_id="bore")
    prov = _make_provenance(sha, sel)

    # Fetch real verifier response before monkeypatching subprocess.run.
    real_resp = fm._invoke_step_verifier(
        {
            "mode": "measure",
            "step_path": str(step_path),
            "expected_step_sha256": sha,
            "expected_unit": "mm",
            "domain_id": "bore",
            "inlet_faces": list(sel.inlet_faces),
            "outlet_faces": list(sel.outlet_faces),
            "wall_faces": list(sel.wall_faces),
        },
        timeout_seconds=30.0,
    )

    # 1. Verifier emits NaN -> host rejects with non_finite_value.
    def fake_nan(*_args, **_kwargs):
        return subprocess.CompletedProcess(args=[], returncode=0, stdout='{"ok": true, "x": NaN}', stderr="")

    monkeypatch.setattr(subprocess, "run", fake_nan)
    with pytest.raises(fm.FluidMeasurementError) as e_nan:
        fm.measure_fluid_step(step_path, selection=sel, provenance=prov)
    assert e_nan.value.code == "non_finite_value"

    # 2. Verifier tampers with reported fluid volume -> host reconciliation rejects.
    tampered_vol = json.loads(json.dumps(real_resp))
    tampered_vol["measurements"]["fluid_volume_m3"] = real_resp["measurements"]["fluid_volume_m3"] * 10.0

    def fake_tampered_vol(*_args, **_kwargs):
        return subprocess.CompletedProcess(args=[], returncode=0, stdout=json.dumps(tampered_vol), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_tampered_vol)
    with pytest.raises(fm.FluidMeasurementError) as e_tamp:
        fm.measure_fluid_step(step_path, selection=sel, provenance=prov)
    assert e_tamp.value.code == "invalid_measurement"

    # 3. Verifier tampers with claimed straight bore length -> host analytical reconciliation rejects.
    tampered_len = json.loads(json.dumps(real_resp))
    tampered_len["straight_circular_bore"]["length_m"] = real_resp["straight_circular_bore"]["length_m"] * 2.0
    tampered_len["measurements"]["flow_path_length_m"] = tampered_len["straight_circular_bore"]["length_m"]

    def fake_tampered_len(*_args, **_kwargs):
        return subprocess.CompletedProcess(args=[], returncode=0, stdout=json.dumps(tampered_len), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_tampered_len)
    with pytest.raises(fm.FluidMeasurementError) as e_len:
        fm.measure_fluid_step(step_path, selection=sel, provenance=prov)
    assert e_len.value.code == "invalid_measurement"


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
    s_rec = fm.measure_fluid_step(s_path, selection=s_sel, provenance=_make_provenance(s_sha, s_sel))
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
    e_rec = fm.measure_fluid_step(e_path, selection=e_sel, provenance=_make_provenance(e_sha, e_sel))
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
        insp = fm.list_step_faces(step_path, expected_step_sha256=step_artifact.sha256, expected_unit="mm", domain_id="studio_bore")
        sel = _select_cylinder_faces(insp, expected_unit="mm", domain_id="studio_bore")
        measured = fm.measure_fluid_step(step_path, selection=sel, provenance=_make_provenance(step_artifact.sha256, sel))

        r_m, h_m = 0.0125, 0.080
        assert measured.provenance.worker_hints_used is False
        assert measured.fluid_volume.value == pytest.approx(math.pi * r_m**2 * h_m, rel=1e-8)
        assert measured.wetted_wall_area.value == pytest.approx(2.0 * math.pi * r_m * h_m, rel=1e-8)
        assert measured.inlet_area.value == pytest.approx(math.pi * r_m**2, rel=1e-8)
        assert measured.outlet_area.value == pytest.approx(math.pi * r_m**2, rel=1e-8)
        assert measured.flow_path_length.value == pytest.approx(h_m, rel=1e-8)
        fm.verify_pipe_inner_diameter(measured, 0.025)
    finally:
        get_settings.cache_clear()
