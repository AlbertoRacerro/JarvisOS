"""Offline contract checks for Spec 507 — Bubble size: IATE on the Euler-Euler path.

Base digests pinned at unmodified commit ``ee5d7116`` before any 507 settings edits:

Command::

    PYTHONPATH=backend backend/.venv/bin/python -c '
    import json
    from app.modules.bluecad.cfd_pipe.generic_flow_settings import admit_generic_flow_settings

    cases = {
        "constant_default": {"solver_mode": "twoPhaseEulerFoam"},
        "constant_nondefault": {"solver_mode": "twoPhaseEulerFoam", "bubble_diameter_m": 0.005},
        "isothermal_default": {"solver_mode": "twoPhaseEulerFoam", "diameter_model": "isothermal"},
        "isothermal_nondefault": {"solver_mode": "twoPhaseEulerFoam", "diameter_model": "isothermal", "bubble_diameter_m": 0.003},
    }
    for name, vals in cases.items():
        adm = admit_generic_flow_settings(vals, {k: "user" for k in vals})
        print(name, adm.setup_digest)
    '

Output at ``ee5d7116``::

    constant_default sha256:df07060b0cff0387822914b7a940819b6a02aaea3fbb0d9e57c60565be5e7f36
    constant_nondefault sha256:6e74d59f5d08ba3d99271c6b793cc3d6458e074ad7c3b65c0965c857556c88aa
    isothermal_default sha256:d83da815eb3fd5f03f2ed30921e1eafe17dbd784036d5280d787220463b1cb99
    isothermal_nondefault sha256:659d2f39b54c68eac486b9150943bc4b696e9e86da089d8b353c75f01d41584b
"""

from __future__ import annotations

import hashlib
import importlib
import json
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.main import app
from app.modules.agents.hermes import generic_cfd_tool
from app.modules.agents.hermes.generic_cfd_tool import (
    dispatch_generic_cfd_act_tool,
    dispatch_generic_cfd_read_tool,
)
from app.modules.bluecad.cfd_pipe import case_runs, euler_euler_execution
from app.modules.bluecad.cfd_pipe.bubble_regime import bubble_regime
from app.modules.bluecad.cfd_pipe.euler_euler_execution import (
    compute_diameter_observables,
    criterion2_expected_ratios,
    criterion2_verdict,
    euler_coverage,
    euler_euler_dictionaries,
    parse_euler_observables,
)
from app.modules.bluecad.cfd_pipe.generic_flow_execution import execute_generic_flow
from app.modules.bluecad.cfd_pipe.generic_flow_settings import (
    DEFERRED_SETTINGS,
    EULER_FIELD_NAMES,
    SETTING_FIELDS,
    GenericFlowSettingError,
    admit_generic_flow_settings,
    generic_flow_schema,
    generic_flow_setting_active,
    recorded_defaults,
)
from app.modules.bluecad.cfd_pipe.mesh_reading import cell_geometry, face_geometry, read_polymesh
from app.modules.bluecad.registry import ToolRunResult
from app.modules.workspaces import design_generic_cfd
from tests.test_491_design_generic_cfd import (
    HOST,
    _put_generic_setup,
    _setup_component_with_mesh,
)
from tests.test_491_generic_flow_execution import (
    CANDIDATE_DIGEST,
    CUSTOM_PATCHES,
    MESH_SETUP_DIGEST,
    _mesh_fixture,
    _write_unit_cube_polymesh,
)

BASE_PINNED_COMMIT = "ee5d7116"
PINNED_BASE_DIGESTS = {
    "constant_default": (
        {"solver_mode": "twoPhaseEulerFoam"},
        "sha256:df07060b0cff0387822914b7a940819b6a02aaea3fbb0d9e57c60565be5e7f36",
    ),
    "constant_nondefault": (
        {"solver_mode": "twoPhaseEulerFoam", "bubble_diameter_m": 0.005},
        "sha256:6e74d59f5d08ba3d99271c6b793cc3d6458e074ad7c3b65c0965c857556c88aa",
    ),
    "isothermal_default": (
        {"solver_mode": "twoPhaseEulerFoam", "diameter_model": "isothermal"},
        "sha256:d83da815eb3fd5f03f2ed30921e1eafe17dbd784036d5280d787220463b1cb99",
    ),
    "isothermal_nondefault": (
        {"solver_mode": "twoPhaseEulerFoam", "diameter_model": "isothermal", "bubble_diameter_m": 0.003},
        "sha256:659d2f39b54c68eac486b9150943bc4b696e9e86da089d8b353c75f01d41584b",
    ),
}

# Rendered dictionary map SHA-256 digests pinned on unmodified origin/master (3c2beb4c)
ORIGIN_MASTER_PINNED_COMMIT = "3c2beb4c"
PINNED_NON_IATE_DICT_DIGESTS: dict[str, tuple[str, dict[str, str]]] = {
    "constant": (
        "07bb0a155d2df3f2a59eeaaa150c34207be46ad17c740324c0215bdb8b2551c5",
        {
            "0/T.air": "c282a21d0918f40e1494a9d6e658f4204b420090a7982f0203c3fa9f0918f01a",
            "0/T.water": "376c06f53e80080d1e12aa8a38dfa327f879995cd2704dcd7b07eca497a56668",
            "0/U.air": "2d9f71438824b62c8c58d2b6138df9b2de4be9a4a47c721ff99bbbb4e2e233bd",
            "0/U.water": "a5d47df7beaddc92d3236bf6d389c3492e9a60a3775aa8fa2785edb1827af894",
            "0/alpha.air": "f0c70f1cc9c1af1dc8696eeb8da589a555824742e30b665cfef20d157366c670",
            "0/alphat.air": "f24a73d93ce759d3c6aad38dd9d5e3b1973f8eb37887c4ac3b6ab891679782ac",
            "0/alphat.water": "b1e0c72635429502b0946869fe1e3a9d9ac76852d7c7a8ca01a5135a46d3a0f3",
            "0/epsilon.air": "e51f5534ee34f9d554a31545078f0c8ff703fcd1bf875f87e4b21f3054bacc14",
            "0/epsilon.water": "ce6fb37f8143fbc764ea9d6212b807d0362eb6e9a820380e13584fcc28c76a1a",
            "0/k.air": "ab574838f6af40234c7b7355e14ff11883005ef09467907463486460da374069",
            "0/k.water": "1c59732a41f6a5e108686c1a474ffed97f32c14777d12d7f69d8c6aee2281b95",
            "0/nut.air": "2ab6bb303345fb3a38caff7ec9302e693ded71282a01755534fd3aec249447cb",
            "0/nut.water": "ef57c53024413cf8f2cf7ea39de5d0efc3e821c3e760d1ca282ba9be704f7b81",
            "0/p": "332dd840416a9294d5e063f5d14a09960a379689f836bd62e462f9ffde7e4a3e",
            "0/p_rgh": "90d41a3f4e27a117e9d8e9af91d6c6e08fca1fc680c47e39459b97a39a33d9c3",
            "constant/fvOptions": "d1ba38537d5f8feb9cfe1fc276b585bd764655ebf6c555dd10c1db37e377a85f",
            "constant/g": "4d3d9e7afd8f5265dc88d743f7ccd17f7646062ec56e26bb8609bbd11112d681",
            "constant/phaseProperties": "beca5af58dd09c625adac4768306fdac4f5f9dc8940994d3239b906ffc84fb96",
            "constant/thermophysicalProperties.air": "afdb1aaf5d33db0a2d8e775aa44ba52a4f5c603ec21acd58e42f89f4c603030a",
            "constant/thermophysicalProperties.water": "844e5a63a8fa3a27ec72494769910010dd81f0686da8b1e61814cf842b32dc55",
            "constant/turbulenceProperties.air": "8e50f086984bd3f70292e80f1234195782035d019a7c502d6b9d63e4f5a732b3",
            "constant/turbulenceProperties.water": "1a998ec5a5682f3334cbc0e480f81d561c92f764ef144b57a3426cd65c2cefce",
            "system/controlDict": "b55cab0646e119730fb891cbe529f858cc9f55d790fe2361bd2b5dee02a13b51",
            "system/fvSchemes": "5b6a30b15d6a0fbfc438fb92f9c5758bc95070e0b229590d8b688e18769c158e",
            "system/fvSolution": "2ce9636c0ffabf24386d3dd08b4d198287e90d6727c5e074996b09960ab99cef",
            "system/postProcessDict": "ab19982cc3ee078c69ad3ae1e8397ce67e5387f52809091c7474d33e1fae2422",
            "system/setFieldsDict": "a33a1e3f31079293e9ed6a9bf4ea7e2aa765fd49c124f0b571c7eb8bd8d711d2",
        },
    ),
    "isothermal": (
        "4ce3d204b9bb5de6332bac902cf319d8cf35599dbc02ccf60bb8282477131cbd",
        {
            "0/T.air": "c282a21d0918f40e1494a9d6e658f4204b420090a7982f0203c3fa9f0918f01a",
            "0/T.water": "376c06f53e80080d1e12aa8a38dfa327f879995cd2704dcd7b07eca497a56668",
            "0/U.air": "2d9f71438824b62c8c58d2b6138df9b2de4be9a4a47c721ff99bbbb4e2e233bd",
            "0/U.water": "a5d47df7beaddc92d3236bf6d389c3492e9a60a3775aa8fa2785edb1827af894",
            "0/alpha.air": "f0c70f1cc9c1af1dc8696eeb8da589a555824742e30b665cfef20d157366c670",
            "0/alphat.air": "f24a73d93ce759d3c6aad38dd9d5e3b1973f8eb37887c4ac3b6ab891679782ac",
            "0/alphat.water": "b1e0c72635429502b0946869fe1e3a9d9ac76852d7c7a8ca01a5135a46d3a0f3",
            "0/epsilon.air": "e51f5534ee34f9d554a31545078f0c8ff703fcd1bf875f87e4b21f3054bacc14",
            "0/epsilon.water": "ce6fb37f8143fbc764ea9d6212b807d0362eb6e9a820380e13584fcc28c76a1a",
            "0/k.air": "ab574838f6af40234c7b7355e14ff11883005ef09467907463486460da374069",
            "0/k.water": "1c59732a41f6a5e108686c1a474ffed97f32c14777d12d7f69d8c6aee2281b95",
            "0/nut.air": "2ab6bb303345fb3a38caff7ec9302e693ded71282a01755534fd3aec249447cb",
            "0/nut.water": "ef57c53024413cf8f2cf7ea39de5d0efc3e821c3e760d1ca282ba9be704f7b81",
            "0/p": "332dd840416a9294d5e063f5d14a09960a379689f836bd62e462f9ffde7e4a3e",
            "0/p_rgh": "90d41a3f4e27a117e9d8e9af91d6c6e08fca1fc680c47e39459b97a39a33d9c3",
            "constant/fvOptions": "d1ba38537d5f8feb9cfe1fc276b585bd764655ebf6c555dd10c1db37e377a85f",
            "constant/g": "4d3d9e7afd8f5265dc88d743f7ccd17f7646062ec56e26bb8609bbd11112d681",
            "constant/phaseProperties": "d25ff8bc70dc3d7dfec7d62e1fd4039d34775ba3f79f03be7e24064d9a3f9ce5",
            "constant/thermophysicalProperties.air": "afdb1aaf5d33db0a2d8e775aa44ba52a4f5c603ec21acd58e42f89f4c603030a",
            "constant/thermophysicalProperties.water": "844e5a63a8fa3a27ec72494769910010dd81f0686da8b1e61814cf842b32dc55",
            "constant/turbulenceProperties.air": "8e50f086984bd3f70292e80f1234195782035d019a7c502d6b9d63e4f5a732b3",
            "constant/turbulenceProperties.water": "1a998ec5a5682f3334cbc0e480f81d561c92f764ef144b57a3426cd65c2cefce",
            "system/controlDict": "b55cab0646e119730fb891cbe529f858cc9f55d790fe2361bd2b5dee02a13b51",
            "system/fvSchemes": "5b6a30b15d6a0fbfc438fb92f9c5758bc95070e0b229590d8b688e18769c158e",
            "system/fvSolution": "2ce9636c0ffabf24386d3dd08b4d198287e90d6727c5e074996b09960ab99cef",
            "system/postProcessDict": "ab19982cc3ee078c69ad3ae1e8397ce67e5387f52809091c7474d33e1fae2422",
            "system/setFieldsDict": "a33a1e3f31079293e9ed6a9bf4ea7e2aa765fd49c124f0b571c7eb8bd8d711d2",
        },
    ),
}

IATE_KEYS = (
    "iate_d_max_m",
    "iate_d_min_m",
    "iate_residual_alpha",
    "iate_source_wake_entrainment",
    "iate_source_random_coalescence",
    "iate_source_turbulent_breakup",
    "iate_cwe",
    "iate_crc",
    "iate_c",
    "iate_alpha_max",
    "iate_cti",
    "iate_we_cr",
    "iate_convection_scheme",
)


def _admit_iate(**updates: object):
    values: dict[str, object] = {"solver_mode": "twoPhaseEulerFoam", "diameter_model": "IATE", **updates}
    return admit_generic_flow_settings(values, {key: "user" for key in values})


def _write_column_polymesh(poly: Path, *, z_edges: list[float], nx: int = 1, ny: int = 1) -> None:
    """Write a valid structured hexahedral column polyMesh with custom vertical cell edges."""
    poly.mkdir(parents=True, exist_ok=True)
    xs = np.linspace(0.0, 1.0, nx + 1)
    ys = np.linspace(0.0, 1.0, ny + 1)
    nz = len(z_edges) - 1

    def pid(i: int, j: int, k: int) -> int:
        return (k * (ny + 1) + j) * (nx + 1) + i

    def cid(i: int, j: int, k: int) -> int:
        return (k * ny + j) * nx + i

    pts = [
        f"({xs[i]:g} {ys[j]:g} {z_edges[k]:g})"
        for k in range(nz + 1)
        for j in range(ny + 1)
        for i in range(nx + 1)
    ]
    (poly / "points").write_text(f"{len(pts)}\n(\n" + "\n".join(pts) + "\n)\n")

    internal_faces: list[tuple[list[int], int, int]] = []
    # X-internal faces
    for k in range(nz):
        for j in range(ny):
            for i in range(1, nx):
                verts = [pid(i, j, k), pid(i, j + 1, k), pid(i, j + 1, k + 1), pid(i, j, k + 1)]
                internal_faces.append((verts, cid(i - 1, j, k), cid(i, j, k)))
    # Y-internal faces
    for k in range(nz):
        for j in range(1, ny):
            for i in range(nx):
                verts = [pid(i, j, k), pid(i, j, k + 1), pid(i + 1, j, k + 1), pid(i + 1, j, k)]
                internal_faces.append((verts, cid(i, j - 1, k), cid(i, j, k)))
    # Z-internal faces
    for k in range(1, nz):
        for j in range(ny):
            for i in range(nx):
                verts = [pid(i, j, k), pid(i + 1, j, k), pid(i + 1, j + 1, k), pid(i, j + 1, k)]
                internal_faces.append((verts, cid(i, j, k - 1), cid(i, j, k)))

    inlet_faces: list[tuple[list[int], int]] = []
    for j in range(ny):
        for i in range(nx):
            verts = [pid(i, j, 0), pid(i, j + 1, 0), pid(i + 1, j + 1, 0), pid(i + 1, j, 0)]
            inlet_faces.append((verts, cid(i, j, 0)))

    outlet_faces: list[tuple[list[int], int]] = []
    for j in range(ny):
        for i in range(nx):
            verts = [pid(i, j, nz), pid(i + 1, j, nz), pid(i + 1, j + 1, nz), pid(i, j + 1, nz)]
            outlet_faces.append((verts, cid(i, j, nz - 1)))

    wall_faces: list[tuple[list[int], int]] = []
    for k in range(nz):
        for j in range(ny):
            wall_faces.append(([pid(0, j, k), pid(0, j, k + 1), pid(0, j + 1, k + 1), pid(0, j + 1, k)], cid(0, j, k)))
            wall_faces.append(([pid(nx, j, k), pid(nx, j + 1, k), pid(nx, j + 1, k + 1), pid(nx, j, k + 1)], cid(nx - 1, j, k)))
        for i in range(nx):
            wall_faces.append(([pid(i, 0, k), pid(i + 1, 0, k), pid(i + 1, 0, k + 1), pid(i, 0, k + 1)], cid(i, 0, k)))
            wall_faces.append(([pid(i, ny, k), pid(i, ny, k + 1), pid(i + 1, ny, k + 1), pid(i + 1, ny, k)], cid(i, ny - 1, k)))

    all_faces = [f for f, _, _ in internal_faces] + [f for f, _ in inlet_faces] + [f for f, _ in outlet_faces] + [f for f, _ in wall_faces]
    owners = [o for _, o, _ in internal_faces] + [o for _, o in inlet_faces] + [o for _, o in outlet_faces] + [o for _, o in wall_faces]
    neighbours = [n for _, _, n in internal_faces]

    (poly / "faces").write_text(
        f"{len(all_faces)}\n(\n" + "\n".join(f"{len(v)}({' '.join(map(str, v))})" for v in all_faces) + "\n)\n"
    )
    (poly / "owner").write_text(f"{len(owners)}\n(\n" + "\n".join(map(str, owners)) + "\n)\n")
    (poly / "neighbour").write_text(f"{len(neighbours)}\n(\n" + "\n".join(map(str, neighbours)) + "\n)\n")
    start_in = len(internal_faces)
    start_out = start_in + len(inlet_faces)
    start_wall = start_out + len(outlet_faces)
    (poly / "boundary").write_text(
        f"3\n(\n"
        f"{CUSTOM_PATCHES['inlet']} {{ type patch; nFaces {len(inlet_faces)}; startFace {start_in}; }}\n"
        f"{CUSTOM_PATCHES['outlet']} {{ type patch; nFaces {len(outlet_faces)}; startFace {start_out}; }}\n"
        f"{CUSTOM_PATCHES['enclosure_wall']} {{ type wall; nFaces {len(wall_faces)}; startFace {start_wall}; }}\n"
        f")\n"
    )


def test_iate_settings_admission_bounds_and_cross_rules() -> None:
    adm = _admit_iate()
    assert adm.values["diameter_model"] == "IATE"
    assert adm.values["iate_d_max_m"] == 0.01
    assert adm.values["iate_d_min_m"] == 1e-4
    assert adm.values["iate_residual_alpha"] == 1e-6
    assert adm.values["iate_source_wake_entrainment"] == "yes"
    assert adm.values["iate_source_random_coalescence"] == "yes"
    assert adm.values["iate_source_turbulent_breakup"] == "yes"
    assert adm.values["iate_cwe"] == 0.002
    assert adm.values["iate_crc"] == 0.04
    assert adm.values["iate_c"] == 3.0
    assert adm.values["iate_alpha_max"] == 0.75
    assert adm.values["iate_cti"] == 0.085
    assert adm.values["iate_we_cr"] == 6.0
    assert adm.values["iate_convection_scheme"] == "upwind"
    for key in IATE_KEYS:
        assert adm.sources[key] == "default"

    # Source attribution and type/range checks
    custom = admit_generic_flow_settings(
        {"solver_mode": "twoPhaseEulerFoam", "diameter_model": "IATE", "iate_cwe": 0.01, "iate_source_turbulent_breakup": "no"},
        {"solver_mode": "user", "diameter_model": "chat", "iate_cwe": "local_model", "iate_source_turbulent_breakup": "user"},
    )
    assert custom.sources["iate_cwe"] == "local_model"
    assert custom.sources["iate_source_turbulent_breakup"] == "user"

    bad_values = [
        ("iate_d_max_m", 5e-4, "SETTING_OUT_OF_DOMAIN"),
        ("iate_d_max_m", 0.06, "SETTING_OUT_OF_DOMAIN"),
        ("iate_d_min_m", 1e-6, "SETTING_OUT_OF_DOMAIN"),
        ("iate_d_min_m", 0.02, "SETTING_OUT_OF_DOMAIN"),
        ("iate_residual_alpha", 1e-10, "SETTING_OUT_OF_DOMAIN"),
        ("iate_residual_alpha", 0.01, "SETTING_OUT_OF_DOMAIN"),
        ("iate_source_wake_entrainment", True, "SETTING_WRONG_TYPE"),
        ("iate_source_wake_entrainment", "maybe", "SETTING_OUT_OF_DOMAIN"),
        ("iate_cwe", -0.001, "SETTING_OUT_OF_DOMAIN"),
        ("iate_cwe", 0.2, "SETTING_OUT_OF_DOMAIN"),
        ("iate_crc", 1.1, "SETTING_OUT_OF_DOMAIN"),
        ("iate_c", 31.0, "SETTING_OUT_OF_DOMAIN"),
        ("iate_alpha_max", 0.05, "SETTING_OUT_OF_DOMAIN"),
        ("iate_alpha_max", 0.99, "SETTING_OUT_OF_DOMAIN"),
        ("iate_cti", 1.5, "SETTING_OUT_OF_DOMAIN"),
        ("iate_we_cr", 0.5, "SETTING_OUT_OF_DOMAIN"),
        ("iate_we_cr", 101.0, "SETTING_OUT_OF_DOMAIN"),
        ("iate_convection_scheme", "linear", "SETTING_OUT_OF_DOMAIN"),
    ]
    for field, bad_val, code in bad_values:
        with pytest.raises(GenericFlowSettingError, match=code):
            _admit_iate(**{field: bad_val})

    # Cross-field validation: dMin >= dMax and bubble_diameter_m outside [dMin, dMax]
    with pytest.raises(GenericFlowSettingError, match="must be less than iate_d_max_m"):
        _admit_iate(iate_d_min_m=0.005, iate_d_max_m=0.005)
    with pytest.raises(GenericFlowSettingError, match="must be less than iate_d_max_m"):
        _admit_iate(iate_d_min_m=0.006, iate_d_max_m=0.005)
    with pytest.raises(GenericFlowSettingError, match="must lie within \\[iate_d_min_m, iate_d_max_m\\]"):
        _admit_iate(iate_d_min_m=0.002, iate_d_max_m=0.008, bubble_diameter_m=0.001)
    with pytest.raises(GenericFlowSettingError, match="must lie within \\[iate_d_min_m, iate_d_max_m\\]"):
        _admit_iate(iate_d_min_m=0.002, iate_d_max_m=0.008, bubble_diameter_m=0.01)

    # Deferred refusals stay in place
    for deferred_key in ("populationBalance", "velocityGroup", "coalescence", "breakup"):
        with pytest.raises(GenericFlowSettingError, match="dedicated population-balance validation contract"):
            admit_generic_flow_settings({"solver_mode": "twoPhaseEulerFoam", deferred_key: 1},
                                        {"solver_mode": "user", deferred_key: "user"})
    with pytest.raises(GenericFlowSettingError, match="Gas-liquid mass transfer"):
        admit_generic_flow_settings({"solver_mode": "twoPhaseEulerFoam", "reactingTwoPhaseEulerFoam": 1},
                                    {"solver_mode": "user", "reactingTwoPhaseEulerFoam": "user"})
    with pytest.raises(GenericFlowSettingError, match="Wall lubrication and more than two phases"):
        admit_generic_flow_settings({"solver_mode": "twoPhaseEulerFoam", "multiphaseEulerFoam": 1},
                                    {"solver_mode": "user", "multiphaseEulerFoam": "user"})


def test_iate_dictionary_rendering_and_non_iate_byte_identity(tmp_path: Path) -> None:
    poly = tmp_path / "polyMesh"
    _write_unit_cube_polymesh(poly)
    mesh = read_polymesh(poly)
    _centres, areas = face_geometry(mesh["points"], mesh["faces"])

    # Constant and isothermal outputs match byte-for-byte SHA-256 digests pinned on origin/master
    for model, expected_diam in (
        ("constant", "diameterModel constant; constantCoeffs { d 0.004; }"),
        ("isothermal", "diameterModel isothermal; isothermalCoeffs { d0 0.004; p0 1e5; }"),
    ):
        adm = admit_generic_flow_settings(
            {"solver_mode": "twoPhaseEulerFoam", "diameter_model": model, "gravity_m_s2": [-9.81, 0, 0]},
            {"solver_mode": "user", "diameter_model": "user", "gravity_m_s2": "user"},
        )
        files = euler_euler_dictionaries(adm, CUSTOM_PATCHES, mesh, areas)
        per_file = {k: hashlib.sha256(v.encode("utf-8")).hexdigest() for k, v in sorted(files.items())}
        map_digest = hashlib.sha256(json.dumps(per_file, sort_keys=True).encode("utf-8")).hexdigest()
        pinned_map_digest, pinned_per_file = PINNED_NON_IATE_DICT_DIGESTS[model]
        assert per_file == pinned_per_file, f"{model} per-file digests drifted from {ORIGIN_MASTER_PINNED_COMMIT}"
        assert map_digest == pinned_map_digest, f"{model} map digest drifted from {ORIGIN_MASTER_PINNED_COMMIT}"
        assert "0/kappai.air" not in files
        assert expected_diam in files["constant/phaseProperties"]
        assert "IATE" not in files["constant/phaseProperties"]
        assert "kappai" not in files["system/fvSchemes"]
        assert '"U.*"' in files["system/fvSolution"]
        assert "kappai" not in files["system/fvSolution"]
        for name, text in files.items():
            assert "iate_" not in text.lower(), name

    # IATE rendering with all sources on
    adm_on = _admit_iate(gravity_m_s2=[-9.81, 0, 0], bubble_diameter_m=0.003)
    files_on = euler_euler_dictionaries(adm_on, CUSTOM_PATCHES, mesh, areas)
    phase_props = files_on["constant/phaseProperties"]
    assert "diameterModel IATE; IATECoeffs {" in phase_props
    assert "dMax 0.01; dMin 0.0001; residualAlpha 1e-06;" in phase_props
    assert "wakeEntrainmentCoalescence { Cwe 0.002; }" in phase_props
    assert "randomCoalescence { Crc 0.04; C 3; alphaMax 0.75; }" in phase_props
    assert "turbulentBreakUp { Cti 0.085; WeCr 6; }" in phase_props
    assert phase_props.index("wakeEntrainmentCoalescence") < phase_props.index("randomCoalescence")
    assert phase_props.index("randomCoalescence") < phase_props.index("turbulentBreakUp")

    # 0/kappai.air equals 6 / 0.003 = 2000
    kappai_text = " ".join(files_on["0/kappai.air"].split())
    assert "dimensions [0 -1 0 0 0 0 0];" in kappai_text
    assert "internalField uniform 2000;" in kappai_text
    assert f"{CUSTOM_PATCHES['inlet']} {{ type fixedValue; value uniform 2000; }}" in kappai_text
    assert f"{CUSTOM_PATCHES['outlet']} {{ type inletOutlet; phi phi.air; inletValue uniform 2000; value uniform 2000; }}" in kappai_text
    assert f"{CUSTOM_PATCHES['enclosure_wall']} {{ type zeroGradient; }}" in kappai_text
    assert f"{CUSTOM_PATCHES['solid_wall']} {{ type zeroGradient; }}" in kappai_text

    assert "div(phi.air,kappai.air) Gauss upwind;" in files_on["system/fvSchemes"]
    adm_vanleer = _admit_iate(gravity_m_s2=[-9.81, 0, 0], bubble_diameter_m=0.003, iate_convection_scheme="vanLeer")
    files_vanleer = euler_euler_dictionaries(adm_vanleer, CUSTOM_PATCHES, mesh, areas)
    assert "div(phi.air,kappai.air) Gauss vanLeer;" in files_vanleer["system/fvSchemes"]
    assert {name for name in files_on if files_on[name] != files_vanleer[name]} == {"system/fvSchemes"}
    assert adm_vanleer.sources["iate_convection_scheme"] == "user"
    assert adm_vanleer.setup_digest != adm_on.setup_digest
    assert '"(U|kappai).*" { solver smoothSolver; smoother symGaussSeidel;' in files_on["system/fvSolution"]

    # Partial sources omit disabled source
    adm_partial = _admit_iate(gravity_m_s2=[-9.81, 0, 0], iate_source_random_coalescence="no")
    partial_props = euler_euler_dictionaries(adm_partial, CUSTOM_PATCHES, mesh, areas)["constant/phaseProperties"]
    assert "wakeEntrainmentCoalescence" in partial_props
    assert "randomCoalescence" not in partial_props
    assert "turbulentBreakUp" in partial_props

    # All sources off -> sources (); by default, or zero-coeff fallback when enabled
    adm_off = _admit_iate(
        gravity_m_s2=[-9.81, 0, 0],
        iate_source_wake_entrainment="no",
        iate_source_random_coalescence="no",
        iate_source_turbulent_breakup="no",
    )
    off_props = euler_euler_dictionaries(adm_off, CUSTOM_PATCHES, mesh, areas)["constant/phaseProperties"]
    assert "sources ();" in off_props
    fallback_props = euler_euler_dictionaries(
        adm_off, CUSTOM_PATCHES, mesh, areas, iate_zero_coeff_fallback=True
    )["constant/phaseProperties"]
    assert "wakeEntrainmentCoalescence { Cwe 0; }" in fallback_props
    assert "randomCoalescence { Crc 0; C 3; alphaMax 0.75; }" in fallback_props
    assert "turbulentBreakUp { Cti 0; WeCr 6; }" in fallback_props


def test_diameter_observables_exact_sauter_mean_errors_and_column_diagnostics(tmp_path: Path) -> None:
    # 1. Synthetic column with unequal vertical cell heights, sparger high-gas zone, bubbly zone, and headspace.
    # z edges: 0.0, 0.2, then 0.3 m steps up to 3.5 m -> D = 0.3 m, 12 cells.
    # Bins of width D = 0.3: bin 0 [0,0.3] (centre 0.1), bin 1 [0.3,0.6] (0.35), ..., bin 10 [3.0,3.3] (3.05), bin 11 [3.3,3.6] (3.35)
    poly = tmp_path / "col" / "polyMesh"
    z_edges = [0.0, 0.2, 0.5, 0.8, 1.1, 1.4, 1.7, 2.0, 2.3, 2.6, 2.9, 3.2, 3.5]
    _write_column_polymesh(poly, z_edges=z_edges, nx=1, ny=1)
    mesh = read_polymesh(poly)
    fc, fa = face_geometry(mesh["points"], mesh["faces"])
    cc, vols = cell_geometry(mesh, fc, fa)
    assert vols.tolist() == pytest.approx([0.2] + [0.3] * 11)

    # Cell 0: sparger bin 0 [0, 0.3] -> alpha = 0.6 (> 0.5, skipped leading bin & excluded from bubbly region)
    # Cells 1..9: bubbly zone (centres 0.35 .. 2.75)
    # Cell 10: free surface bin 10 [3.0, 3.3] (centre 3.05) -> alpha = 0.7 (> 0.5) => z_fs = 3.0 m
    # Cell 11: headspace (centre 3.35) -> alpha = 0.95
    alpha = np.array([0.6, 0.1, 0.12, 0.14, 0.16, 0.18, 0.20, 0.22, 0.24, 0.25, 0.7, 0.95])
    d_arr = np.array([0.0018, 0.002, 0.0024, 0.0028, 0.0032, 0.0036, 0.0040, 0.0044, 0.0048, 0.0050, 0.008, 0.009])
    inlet_alpha = np.array([0.5])
    inlet_d = np.array([0.004])

    obs = compute_diameter_observables(
        mesh, fc, fa, cc, vols, CUSTOM_PATCHES["inlet"], (0.0, 0.0, -9.81), 0.004,
        [(alpha, d_arr, inlet_alpha, inlet_d)],
    )
    assert obs["slice_thickness_d_m"] == pytest.approx(0.3)
    # z_fs = lower edge of bin 10 = 3.0 m
    assert obs["free_surface_status"] == "detected"
    assert obs["free_surface_height_m"] == pytest.approx(3.0)
    # Bubbly cells below z_fs = cells 1..9
    w_kept = alpha[1:10] * vols[1:10]
    expected_d_k = float(np.sum(w_kept) / np.sum(w_kept / d_arr[1:10]))
    assert obs["sauter_mean_diameter_m"] == pytest.approx(expected_d_k)
    assert obs["bubble_diameter_min_m"] == pytest.approx(0.002)
    assert obs["bubble_diameter_max_m"] == pytest.approx(0.005)
    assert obs["bubble_diameter_cell_count"] == 9
    hist = obs["bubble_diameter_histogram"]
    assert hist is not None and sum(b["gas_volume_fraction"] for b in hist) == pytest.approx(1.0)

    # Comparison slab: z_in = 0, H = 3.0, 0.1 H = 0.3 >= D = 0.3, z_slab = 3.0 - 0.3 = 2.7, within D/2 = 0.15 -> [2.55, 2.85] -> cell 9 (2.75)
    assert obs["comparison_slab_status"] == "available"
    assert obs["comparison_slab_cell_count"] == 1
    assert obs["comparison_slab_d32_m"] == pytest.approx(0.005)

    # Also verify 0.1 H < D reports comparison_slab as not available with reason
    alpha_short = np.array([0.6, 0.1, 0.2, 0.15, 0.25, 0.7, 0.95, 0.95, 0.95, 0.95, 0.95, 0.95])
    obs_short = compute_diameter_observables(
        mesh, fc, fa, cc, vols, CUSTOM_PATCHES["inlet"], (0.0, 0.0, -9.81), 0.004,
        [(alpha_short, d_arr, inlet_alpha, inlet_d)],
    )
    assert obs_short["comparison_slab_d32_m"] is None
    assert obs_short["comparison_slab_status"] == "not available: 0.1 H < D"

    # Sparger exclusion identity: f = V_g_x / (V_g_k + V_g_x), bias = d_k/d_all - 1 = f * (d_k/d_x - 1)
    v_g_x = float(alpha[0] * vols[0])
    v_g_k = float(np.sum(w_kept))
    d_x = float(d_arr[0])
    d_all = float((v_g_k + v_g_x) / (np.sum(w_kept / d_arr[1:10]) + v_g_x / d_x))
    assert obs["sparger_excluded_gas_share"] == pytest.approx(v_g_x / (v_g_k + v_g_x))
    assert obs["sparger_excluded_d32_m"] == pytest.approx(d_x)
    assert obs["sparger_exclusion_rel_bias"] == pytest.approx(expected_d_k / d_all - 1.0)
    assert obs["sparger_exclusion_rel_bias"] == pytest.approx(
        obs["sparger_excluded_gas_share"] * (expected_d_k / d_x - 1.0)
    )

    # Inlet mean equals bubble_diameter_m at inlet_alpha_gas 0.5 and 1.0
    for a_in in (0.5, 1.0):
        obs_in = compute_diameter_observables(
            mesh, fc, fa, cc, vols, CUSTOM_PATCHES["inlet"], (0.0, 0.0, -9.81), 0.004,
            [(alpha, d_arr, np.array([a_in]), np.array([0.004]))],
        )
        assert obs_in["inlet_sauter_diameter_m"] == pytest.approx(0.004)

    # No headspace -> free surface "not detected", no slab, no sparger bias
    alpha_full = np.full(12, 0.2)
    obs_no_fs = compute_diameter_observables(
        mesh, fc, fa, cc, vols, CUSTOM_PATCHES["inlet"], (0.0, 0.0, -9.81), 0.004,
        [(alpha_full, d_arr, inlet_alpha, inlet_d)],
    )
    assert obs_no_fs["free_surface_status"] == "not detected"
    assert obs_no_fs["free_surface_height_m"] is None
    assert obs_no_fs["comparison_slab_d32_m"] is None
    assert obs_no_fs["comparison_slab_status"].startswith("not available")
    assert obs_no_fs["sparger_excluded_gas_share"] is None
    assert obs_no_fs["sparger_exclusion_rel_bias"] is None

    # A valid native diameter does not establish a domain statistic when no
    # cell meets the bubbly-region mask; the independent results are still returned.
    obs_empty = compute_diameter_observables(
        mesh, fc, fa, cc, vols, CUSTOM_PATCHES["inlet"], (0.0, 0.0, -9.81), 0.004,
        [(np.full(12, 0.95), d_arr, inlet_alpha, inlet_d)],
    )
    for key in ("sauter_mean_diameter_m", "bubble_diameter_min_m", "bubble_diameter_max_m",
                "bubble_diameter_histogram", "sparger_exclusion_rel_bias"):
        assert obs_empty[key] is None, key
    assert obs_empty["bubble_diameter_status"] == "not available: bubbly-region mask is empty"
    assert "not available: bubbly-region mask is empty" in obs_empty["bubble_diameter_basis"]
    assert obs_empty["bubble_diameter_cell_count"] == 0
    assert obs_empty["inlet_sauter_diameter_m"] == pytest.approx(0.004)
    assert obs_empty["free_surface_status"] == "not detected"
    assert obs_empty["comparison_slab_d32_m"] is None
    assert obs_empty["comparison_slab_status"] == "not available: no free surface detected"
    assert obs["bubble_diameter_status"] == "available"

    # End-to-end parse_euler_observables checks: missing and non-finite d.air produce named errors, never zero
    case = tmp_path / "case"
    (case / "constant").mkdir(parents=True)
    (case / "constant/thermophysicalProperties.air").write_text("molWeight 28.9;\n")
    three_patches = {k: v for k, v in CUSTOM_PATCHES.items() if k != "solid_wall"}
    for t in (0, *range(5, 11)):
        tdir = case / str(t)
        tdir.mkdir(exist_ok=True)
        (tdir / "alpha.air").write_text(
            "internalField uniform 0;\n" if t == 0
            else f"internalField nonuniform List<scalar> 12({' '.join(map(str, alpha))});\n"
                 f"boundaryField {{ {three_patches['inlet']} {{ value uniform 0.5; }} "
                 f"{three_patches['outlet']} {{ value uniform 0.95; }} }}\n"
        )
        (tdir / "U.water").write_text("internalField uniform (0 0 0.2);\n")
        (tdir / "p_rgh").write_text("internalField uniform 100;\n")
        if t > 0:
            (tdir / "kappai.air").write_text(
                "internalField uniform 1500;\n"
                f"boundaryField {{ {three_patches['inlet']} {{ value uniform 1500; }} }}\n"
            )
            (tdir / "d.air").write_text(
                f"internalField nonuniform List<scalar> 12({' '.join(map(str, d_arr))});\n"
                f"boundaryField {{ {three_patches['inlet']} {{ value uniform 0.004; }} }}\n"
            )
            for name, inlet, outlet in (("phi.air", "-0.01", "0.01"), ("p", "101325", "101325"), ("T.air", "293.15", "293.15")):
                (tdir / name).write_text(
                    f"boundaryField {{ {three_patches['inlet']} {{ value uniform {inlet}; }} "
                    f"{three_patches['outlet']} {{ value uniform {outlet}; }} }}\n"
                )
    for name, val in (("gasHoldup", 0.15), ("liquidSpeedAverage", 0.2), ("inletp_rgh", 110), ("outletp_rgh", 100)):
        ddir = case / "postProcessing" / name / "0"
        ddir.mkdir(parents=True)
        fn = "volFieldValue.dat" if name in {"gasHoldup", "liquidSpeedAverage"} else "surfaceFieldValue.dat"
        (ddir / fn).write_text("# Time value\n" + "".join(f"{t} {val}\n" for t in range(5, 11)))
    log = "Time = 10\nCourant Number mean: 0.1 max: 0.4\nPhase-1 volume fraction = 0.1 Min(alpha.air) = 0 Max(alpha.air) = 0.95\nEnd\n"
    adm = _admit_iate(temperature_limiter="none")
    _final, parsed_obs, errors = parse_euler_observables(case, adm, three_patches, mesh, fa, log)
    assert parsed_obs["sauter_mean_diameter_m"] == pytest.approx(expected_d_k)
    assert parsed_obs["inlet_sauter_diameter_m"] == pytest.approx(0.004)
    assert not any("d.air" in e or "diameter" in e for e in errors)
    assert not any("kappai.air" in e for e in errors)

    alpha_files = [case / str(t) / "alpha.air" for t in range(5, 11)]
    original_alpha = [path.read_text() for path in alpha_files]
    for path, content in zip(alpha_files, original_alpha, strict=True):
        path.write_text(content.replace(
            f"internalField nonuniform List<scalar> 12({' '.join(map(str, alpha))});",
            "internalField uniform 0.95;",
        ))
    _final, empty_obs, empty_errors = parse_euler_observables(case, adm, three_patches, mesh, fa, log)
    assert empty_obs.get("sauter_mean_diameter_m") is None
    assert empty_obs["bubble_diameter_status"] == "not available: bubbly-region mask is empty"
    assert empty_obs["inlet_sauter_diameter_m"] == pytest.approx(0.004)
    assert not any("diameter" in e or "d.air" in e for e in empty_errors)
    for path, content in zip(alpha_files, original_alpha, strict=True):
        path.write_text(content)

    # Native IATE transport can fail while d.air remains positive after dMax
    # clamping. The error must survive even outside the averaging/bubbly masks.
    k7 = case / "7/kappai.air"
    valid_k = k7.read_text()
    for bad_k, expected in (
        ("internalField nonuniform List<scalar> 12(-1 " + "1500 " * 11 + ");\n", "negative"),
        ("internalField nonuniform List<scalar> 11(" + "1500 " * 11 + ");\n", "cell count mismatch"),
        ("internalField uniform nan;\n", "non-finite"),
        ("internalField uniform nope;\n", "invalid"),
        ("boundaryField {};\n", "lacks internalField"),
    ):
        k7.write_text(bad_k)
        _final, bad_obs, bad_errors = parse_euler_observables(case, adm, three_patches, mesh, fa, log)
        assert bad_obs["sauter_mean_diameter_m"] == pytest.approx(expected_d_k)
        assert any("kappai.air" in e and "7" in e and expected in e for e in bad_errors)
    k7.unlink()
    _final, _obs, missing_k_errors = parse_euler_observables(case, adm, three_patches, mesh, fa, log)
    assert any("kappai.air" in e and "missing" in e and "7" in e for e in missing_k_errors)
    k7.write_text(valid_k)

    # Time zero is an initial field: absent is allowed, but a present field is checked.
    k0 = case / "0/kappai.air"
    k0.write_text("internalField uniform -1;\n")
    _final, _obs, zero_errors = parse_euler_observables(case, adm, three_patches, mesh, fa, log)
    assert any("kappai.air" in e and "time 0" in e for e in zero_errors)
    k0.unlink()
    # A solver write before the averaging window must also be checked.
    early = case / "1"
    early.mkdir()
    (early / "kappai.air").write_text("internalField uniform -1;\n")
    _final, _obs, early_errors = parse_euler_observables(case, adm, three_patches, mesh, fa, log)
    assert any("kappai.air" in e and "time 1" in e for e in early_errors)
    (early / "kappai.air").write_text(valid_k)

    # A write outside the averaging window still needs its native d.air.
    _final, early_obs, early_d_errors = parse_euler_observables(case, adm, three_patches, mesh, fa, log)
    assert early_obs["sauter_mean_diameter_m"] == pytest.approx(expected_d_k)
    assert any("d.air is missing at written time 1" in e for e in early_d_errors)
    (early / "d.air").write_text("internalField uniform -1;\n")
    _final, early_obs, early_d_errors = parse_euler_observables(case, adm, three_patches, mesh, fa, log)
    assert early_obs["sauter_mean_diameter_m"] == pytest.approx(expected_d_k)
    assert any("d.air" in e and "non-positive" in e and "time 1" in e for e in early_d_errors)
    (early / "d.air").write_text((case / "6/d.air").read_text())

    # The inlet patch is checked at every positive write, inside or outside the window.
    for name, good, bad_values in (
        ("kappai.air", "value uniform 1500;", ("value uniform -1;", "value uniform nan;", "")),
        ("d.air", "value uniform 0.004;", ("value uniform 0;", "value uniform -1;", "value uniform nan;")),
    ):
        for step in ("1", "7"):
            path = case / step / name
            original = path.read_text()
            assert good in original
            for bad in bad_values:
                path.write_text(original.replace(good, bad))
                _final, _obs, patch_errors = parse_euler_observables(case, adm, three_patches, mesh, fa, log)
                assert any(f"{name} inlet patch" in e and f"time {step}" in e for e in patch_errors), (name, step, bad)
            path.write_text(original)

    # Non-finite d.air -> named error, never zero
    d7 = case / "7/d.air"
    orig_d7 = d7.read_text()
    d7.write_text(orig_d7.replace("0.0032", "nan"))
    _final, bad_obs, bad_errors = parse_euler_observables(case, adm, three_patches, mesh, fa, log)
    assert bad_obs.get("sauter_mean_diameter_m") is None
    assert any("d.air" in e and "non-finite" in e for e in bad_errors)

    # Missing d.air -> named error, never zero
    d7.unlink()
    _final, miss_obs, miss_errors = parse_euler_observables(case, adm, three_patches, mesh, fa, log)
    assert miss_obs.get("sauter_mean_diameter_m") is None
    assert any("d.air" in e and "missing" in e for e in miss_errors)


def test_schema_consistency_and_deferred_boundary() -> None:
    schema = generic_flow_schema()
    assert schema["settings"]["diameter_model"]["choices"] == ["constant", "isothermal", "IATE"]

    # IATE accepted for diameter_model and refused for every other enum
    for name, spec in SETTING_FIELDS.items():
        if spec.kind != "enum":
            continue
        if name == "diameter_model":
            adm = _admit_iate()
            assert adm.values["diameter_model"] == "IATE"
        else:
            mode = "twoPhaseEulerFoam" if name in EULER_FIELD_NAMES else "simpleFoam"
            vals = {"solver_mode": mode, name: "IATE"}
            if mode == "twoPhaseEulerFoam" and name.startswith("iate_"):
                vals["diameter_model"] = "IATE"
            with pytest.raises(GenericFlowSettingError, match="SETTING_OUT_OF_DOMAIN"):
                admit_generic_flow_settings(vals, {k: "user" for k in vals})

    # DEFERRED_SETTINGS agrees with exported deferred_settings and admission behavior
    assert schema["deferred_settings"] == DEFERRED_SETTINGS
    for key in ("populationBalance", "velocityGroup", "coalescence", "breakup"):
        assert key in DEFERRED_SETTINGS and key in schema["deferred_settings"]
        with pytest.raises(GenericFlowSettingError, match="SETTING_DEFERRED"):
            admit_generic_flow_settings({"solver_mode": "twoPhaseEulerFoam", key: 1},
                                        {"solver_mode": "user", key: "user"})
    with pytest.raises(GenericFlowSettingError, match="SETTING_UNKNOWN"):
        admit_generic_flow_settings({"solver_mode": "twoPhaseEulerFoam", "not_a_real_setting": 1},
                                    {"solver_mode": "user", "not_a_real_setting": "user"})

    # Every iate_* key is registered in EULER_FIELD_NAMES and schema with diameter_model: IATE
    for key in IATE_KEYS:
        assert key in EULER_FIELD_NAMES
        entry = schema["settings"][key]
        assert entry["applies_when"] == {"solver_mode": "twoPhaseEulerFoam", "diameter_model": "IATE"}
    scheme = schema["settings"]["iate_convection_scheme"]
    assert (scheme["default"], scheme["choices"], scheme["dictionary"]) == (
        "upwind", ["upwind", "vanLeer"], "system/fvSchemes")
    assert "almost no gas" in scheme["description"]
    for switch in ("iate_source_wake_entrainment", "iate_source_random_coalescence", "iate_source_turbulent_breakup"):
        assert schema["settings"][switch]["kind"] == "enum"
        assert schema["settings"][switch]["choices"] == ["yes", "no"]


def test_digest_stability_and_non_iate_inconsistency_refusal() -> None:
    # Backward-compatible 2-arg generic_flow_setting_active and 3-arg IATE gating
    assert generic_flow_setting_active("bubble_diameter_m", "twoPhaseEulerFoam") is True
    assert generic_flow_setting_active("iate_cwe", "twoPhaseEulerFoam") is False
    assert generic_flow_setting_active("iate_cwe", "twoPhaseEulerFoam", "constant") is False
    assert generic_flow_setting_active("iate_cwe", "twoPhaseEulerFoam", "IATE") is True

    # Pinned base digests from unmodified ee5d7116 MUST remain bit-for-bit identical
    for name, (vals, pinned_digest) in PINNED_BASE_DIGESTS.items():
        adm = admit_generic_flow_settings(vals, {k: "user" for k in vals})
        assert adm.setup_digest == pinned_digest, f"{name} digest drifted from {BASE_PINNED_COMMIT}"
        assert not any(k.startswith("iate_") for k in adm.values)
        assert not any(k.startswith("iate_") for k in recorded_defaults({"values": adm.values, "sources": adm.sources}, "twoPhaseEulerFoam"))

    # Explicitly supplying any iate_* key when diameter_model != "IATE" raises SETTING_INCONSISTENT
    for non_iate_vals in (
        {"solver_mode": "twoPhaseEulerFoam"},
        {"solver_mode": "twoPhaseEulerFoam", "diameter_model": "constant"},
        {"solver_mode": "twoPhaseEulerFoam", "diameter_model": "isothermal"},
        {"solver_mode": "simpleFoam"},
    ):
        bad = {**non_iate_vals, "iate_cwe": 0.002}
        with pytest.raises(GenericFlowSettingError, match="SETTING_INCONSISTENT"):
            admit_generic_flow_settings(bad, {k: "user" for k in bad})

    # With IATE, all iate_* keys are admitted and digest differs from non-IATE
    iate_adm = _admit_iate()
    for key in IATE_KEYS:
        assert key in iate_adm.values
    assert iate_adm.setup_digest != PINNED_BASE_DIGESTS["constant_default"][1]
    assert iate_adm.setup_digest != PINNED_BASE_DIGESTS["isothermal_default"][1]


def test_criterion2_arithmetic_and_verdict_separation() -> None:
    # Synthetic input rho_in/rho_out = 1.141 -> 1.0222 (1/6) and 1.0449 (1/3)
    ratios = criterion2_expected_ratios(1.141, 1.0)
    assert ratios["installed_1_6"] == pytest.approx(1.0222, abs=5e-5)
    assert ratios["textbook_1_3"] == pytest.approx(1.0449, abs=5e-5)
    # Sizing example 1.1390 -> 1.0219 and 1.0443
    sizing = criterion2_expected_ratios(1.1390, 1.0)
    assert sizing["installed_1_6"] == pytest.approx(1.0219, abs=5e-5)
    assert sizing["textbook_1_3"] == pytest.approx(1.0443, abs=5e-5)

    v_pass = criterion2_verdict(1.0222, 1.141, 1.0, band_rel=0.004)
    assert v_pass["passed"] is True and v_pass["attribution"] == "installed_1_6"
    assert v_pass["distinguishing"] is True
    assert v_pass["installed_effect_bands"] >= 5.0 and v_pass["exponent_gap_bands"] >= 5.0

    v_missing = criterion2_verdict(1.0, 1.141, 1.0, band_rel=0.004)
    assert v_missing["passed"] is False and v_missing["attribution"] == "missing_term_1_0"

    v_textbook = criterion2_verdict(1.0449, 1.141, 1.0, band_rel=0.004)
    assert v_textbook["passed"] is False and v_textbook["attribution"] == "textbook_1_3"

    v_other = criterion2_verdict(1.08, 1.141, 1.0, band_rel=0.004)
    assert v_other["passed"] is False and v_other["attribution"] == "none_matched"

    v_weak = criterion2_verdict(1.005, 1.03, 1.0, band_rel=0.004)
    assert v_weak["passed"] is False and v_weak["attribution"] == "not_distinguishing"


def test_coverage_and_bubble_regime_for_iate() -> None:
    iate_adm = _admit_iate()
    regime = bubble_regime(iate_adm.values)
    assert "inlet/initial size; local mean diameter varies via IATE" in regime["summary"]

    cov_iate = euler_coverage(iate_adm, "mesh", {}, {}, CUSTOM_PATCHES)
    validity_iate = next(e for e in cov_iate["entries"] if e["id"] == "validity_range")
    assert validity_iate["status"] == "covered"
    assert "one fixed bubble size" not in validity_iate["detail"]
    assert "bubble break-up and coalescence are not modelled" not in validity_iate["detail"]
    assert "IATE" in validity_iate["detail"] and "not a bubble size distribution" in validity_iate["detail"]
    assert any(e["id"] == "unmodelled.population_balance_polydispersity" for e in cov_iate["entries"])

    cov_const = euler_coverage(
        admit_generic_flow_settings({"solver_mode": "twoPhaseEulerFoam"}, {"solver_mode": "user"}),
        "mesh", {}, {}, CUSTOM_PATCHES,
    )
    validity_const = next(e for e in cov_const["entries"] if e["id"] == "validity_range")
    assert "one fixed bubble size" in validity_const["detail"]
    assert "bubble break-up and coalescence are not modelled (Spec 507)" in validity_const["detail"]


def test_api_and_chat_tool_iate_lifecycle_with_undo(monkeypatch: pytest.MonkeyPatch) -> None:
    initialize_database()
    monkeypatch.setattr(design_generic_cfd, "read_host", lambda _root: HOST)
    from app.modules.workspaces import design_mesh
    monkeypatch.setattr(design_mesh, "read_host", lambda _root: HOST)
    monkeypatch.setattr(case_runs, "read_host", lambda _root: HOST)

    with TestClient(app) as client:
        project_id, base, component_id, mesh_run_id = _setup_component_with_mesh(client, monkeypatch, "iate-api")
        api_schema = client.get(f"{base}/{component_id}/generic-cfd-schema").json()
        tool_schema, err = dispatch_generic_cfd_read_tool(
            SimpleNamespace(arguments={"op": "get_schema", "component_id": component_id}),
            project_id, "",
        )
        assert not err and tool_schema == api_schema
        for key in IATE_KEYS:
            assert key in api_schema["settings"]
            assert api_schema["settings"][key]["unit"]

        # Save initial constant setup
        res_const = _put_generic_setup(
            client, base, project_id, component_id, mesh_run_id,
            values={"solver_mode": "twoPhaseEulerFoam"},
            sources={"solver_mode": "user"},
        )
        assert res_const.status_code == 200, res_const.text

        # Chat edits IATE settings with source "chat" and creates undo token
        chat_res, err = dispatch_generic_cfd_act_tool(
            SimpleNamespace(
                call_id="call-507-set",
                arguments={
                    "op": "set_setup",
                    "component_id": component_id,
                    "settings": {"diameter_model": "IATE", "iate_cwe": 0.004},
                },
            ),
            project_id, "", ai_job_id="job-507",
        )
        assert not err and chat_res is not None
        assert chat_res["settings"]["values"]["diameter_model"] == "IATE"
        assert chat_res["settings"]["values"]["iate_cwe"] == 0.004
        assert chat_res["settings"]["sources"]["diameter_model"] == "chat"
        assert chat_res["settings"]["sources"]["iate_cwe"] == "chat"
        undo_token = chat_res["undo_token"]

        # Read tool and GET API return identical setup
        read_res, err = dispatch_generic_cfd_read_tool(
            SimpleNamespace(arguments={"op": "get_setup", "component_id": component_id}),
            project_id, "",
        )
        api_setup = client.get(f"{base}/{component_id}/generic-cfd-setup").json()
        assert not err and read_res is not None
        assert read_res["setup"]["settings"] == api_setup["settings"]

        # Undo restores constant setup (with no iate_* keys)
        undone = client.post(f"{base}/{component_id}/generic-cfd-setup/undo/{undo_token}")
        assert undone.status_code == 200, undone.text
        restored = undone.json()["setup"]
        assert restored["settings"]["values"]["diameter_model"] == "constant"
        assert not any(k.startswith("iate_") for k in restored["settings"]["values"])

        # Re-apply IATE via chat, then switch back to constant without supplying iate_* -> drops iate_* cleanly
        chat_2, err = dispatch_generic_cfd_act_tool(
            SimpleNamespace(
                call_id="call-507-set2",
                arguments={
                    "op": "set_setup",
                    "component_id": component_id,
                    "settings": {"diameter_model": "IATE", "iate_cwe": 0.006},
                },
            ),
            project_id, "",
        )
        assert not err and chat_2 is not None and chat_2["settings"]["values"]["iate_cwe"] == 0.006

        switched_back, err = dispatch_generic_cfd_act_tool(
            SimpleNamespace(
                call_id="call-507-switch-back",
                arguments={
                    "op": "set_setup",
                    "component_id": component_id,
                    "settings": {"diameter_model": "constant"},
                },
            ),
            project_id, "",
        )
        assert not err and switched_back is not None
        assert switched_back["settings"]["values"]["diameter_model"] == "constant"
        assert not any(k.startswith("iate_") for k in switched_back["settings"]["values"])

        # Explicitly supplying iate_* while switching to non-IATE raises SETTING_INCONSISTENT
        bad_res, bad_err = dispatch_generic_cfd_act_tool(
            SimpleNamespace(
                call_id="call-507-bad",
                arguments={
                    "op": "set_setup",
                    "component_id": component_id,
                    "settings": {"diameter_model": "constant", "iate_cwe": 0.005},
                },
            ),
            project_id, "",
        )
        assert bad_res is None and bad_err == "setting_inconsistent"

    # Also verify get_run read tool exposes diameter observables and units identically to API
    fake_run = {
        "run_id": "run-507",
        "observables": {
            "sauter_mean_diameter_m": 0.0042,
            "inlet_sauter_diameter_m": 0.004,
            "bubble_diameter_units": {"sauter_mean_diameter_m": "m", "inlet_sauter_diameter_m": "m"},
        },
    }
    monkeypatch.setattr(generic_cfd_tool, "open_sqlite_connection", lambda **_kw: nullcontext(object()))
    monkeypatch.setattr(generic_cfd_tool, "_resolve_active_version", lambda *_a: ("project", "version"))
    monkeypatch.setattr(generic_cfd_tool, "_resolve_component", lambda *_a: ("component", 1, None))
    monkeypatch.setattr(generic_cfd_tool, "_tube_or_mesh_run", lambda args, _ws: args)
    monkeypatch.setattr(generic_cfd_tool, "get_component_generic_cfd_run", lambda *_a: fake_run)
    monkeypatch.setattr(
        generic_cfd_tool, "get_generic_cfd_run_fields_3d_availability", lambda *_a: {"status": "unavailable"}
    )
    run_read, err = dispatch_generic_cfd_read_tool(
        SimpleNamespace(arguments={"op": "get_run", "component_id": "component", "run_id": "run-507"}),
        "project", "",
    )
    assert not err and run_read is not None and run_read["run"] == fake_run
    assert run_read["fields_3d_availability"] == {"status": "unavailable"}


def test_parse_euler_observables_synthesizes_zero_d_when_averaging_from_zero(tmp_path: Path) -> None:
    """When averaging_start_s == 0 and 0/d.air is absent with one post-0 write, synthesize t=0 d from bubble_diameter_m."""
    poly = tmp_path / "col" / "polyMesh"
    _write_column_polymesh(poly, z_edges=[0.0, 0.2, 0.4, 0.6], nx=1, ny=1)
    mesh = read_polymesh(poly)
    _fc, fa = face_geometry(mesh["points"], mesh["faces"])

    case = tmp_path / "case"
    (case / "constant").mkdir(parents=True)
    (case / "constant/thermophysicalProperties.air").write_text("molWeight 28.9;\n")
    three_patches = {k: v for k, v in CUSTOM_PATCHES.items() if k != "solid_wall"}

    # t = 0: alpha.air and kappai.air present, NO 0/d.air (AUTO_WRITE only writes d.air at t > 0)
    t0 = case / "0"
    t0.mkdir()
    (t0 / "alpha.air").write_text(
        "internalField nonuniform List<scalar> 3(0 0 1);\n"
        f"boundaryField {{ {three_patches['inlet']} {{ value uniform 0.5; }} "
        f"{three_patches['outlet']} {{ value uniform 1; }} }}\n"
    )
    (t0 / "kappai.air").write_text(
        "internalField uniform 1500;\n"
        f"boundaryField {{ {three_patches['inlet']} {{ value uniform 1500; }} "
        f"{three_patches['outlet']} {{ value uniform 1500; }} }}\n"
    )
    (t0 / "U.water").write_text("internalField uniform (0 0 0);\n")
    (t0 / "p_rgh").write_text("internalField uniform 101325;\n")

    # Single post-0 write at t = 0.02 (keep liquid volume drift within +-3%)
    t1 = case / "0.02"
    t1.mkdir()
    (t1 / "alpha.air").write_text(
        "internalField nonuniform List<scalar> 3(0.02 0.02 0.98);\n"
        f"boundaryField {{ {three_patches['inlet']} {{ value uniform 0.5; }} "
        f"{three_patches['outlet']} {{ value uniform 0.98; }} }}\n"
    )
    (t1 / "d.air").write_text(
        "internalField nonuniform List<scalar> 3(0.0042 0.0044 0.005);\n"
        f"boundaryField {{ {three_patches['inlet']} {{ value uniform 0.004; }} }}\n"
    )
    (t1 / "U.water").write_text("internalField uniform (0 0 0.2);\n")
    (t1 / "p_rgh").write_text("internalField uniform 100;\n")
    for name, inlet, outlet in (("phi.air", "-0.01", "0.01"), ("p", "101325", "101325"), ("T.air", "293.15", "293.15")):
        (t1 / name).write_text(
            f"boundaryField {{ {three_patches['inlet']} {{ value uniform {inlet}; }} "
            f"{three_patches['outlet']} {{ value uniform {outlet}; }} }}\n"
        )

    for name, val in (("gasHoldup", 0.15), ("liquidSpeedAverage", 0.2), ("inletp_rgh", 110), ("outletp_rgh", 100)):
        ddir = case / "postProcessing" / name / "0"
        ddir.mkdir(parents=True)
        fn = "volFieldValue.dat" if name in {"gasHoldup", "liquidSpeedAverage"} else "surfaceFieldValue.dat"
        (ddir / fn).write_text("# Time value\n" + f"0 {val}\n0.02 {val}\n")

    log = (
        "Time = 0.02\nCourant Number mean: 0.1 max: 0.2\n"
        "Phase-1 volume fraction = 0.1 Min(alpha.air) = 0 Max(alpha.air) = 1\nEnd\n"
    )
    adm = _admit_iate(
        temperature_limiter="none",
        end_time_s=0.02,
        averaging_start_s=0.0,
        write_interval_s=0.02,
        max_delta_t_s=0.005,
        delta_t_s=1e-4,
    )
    _final, obs, errors = parse_euler_observables(case, adm, three_patches, mesh, fa, log)
    assert not any("d.air" in e or "diameter" in e for e in errors), f"unexpected diameter errors: {errors}"
    assert obs["inlet_sauter_diameter_m"] == pytest.approx(0.004)
    # Cells 0 & 1 are bubbly at t=0.02 (cell 2 is above free surface / headspace); t=0 has alpha=0 in cells 0 & 1
    expected_d32 = float((0.02 * 0.2 * 2) / (0.02 * 0.2 / 0.0042 + 0.02 * 0.2 / 0.0044))
    assert obs["sauter_mean_diameter_m"] == pytest.approx(expected_d32)


def _load_iate_validation_module():
    e2e_dir = str(Path(__file__).resolve().parents[2] / "e2e")
    if e2e_dir not in sys.path:
        sys.path.insert(0, e2e_dir)
    return importlib.import_module("euler_iate_validation")


def test_euler_iate_validation_gci_verdicts_and_plane_d32(tmp_path: Path) -> None:
    val = _load_iate_validation_module()

    # 1. Roache GCI formula: 1.25 * |r1 - r0| / (r1 * (ref_ratio**p - 1))
    gci = val._roache_gci(1.020, 1.022, 2.0, p=1.0, safety_factor=1.25)
    assert gci == pytest.approx(1.25 * abs(1.022 - 1.020) / (1.022 * (2.0**1.0 - 1.0)))
    assert val._roache_gci(1.02, 1.022, 1.0) is None

    # 2. Diameter fitting helper
    assert val._next_diameter_guess([(0.0024, 0.0026)], 0.002355) == pytest.approx(0.0024 * 0.002355 / 0.0026, abs=1e-6)
    assert val._next_diameter_guess([(0.0020, 0.0021), (0.0025, 0.0026)], 0.002355) == pytest.approx(0.002255, abs=1e-6)

    # 3. _plane_d32 disjoint half-window split (no double-counting t=40.0) & below_fs masking
    case = tmp_path / "c4_case"
    poly = case / "constant" / "polyMesh"
    # 5 vertical cells of 0.2 m each: [0,0.2], [0.2,0.4], [0.4,0.6], [0.6,0.8], [0.8,1.0]; shift x,y to [-0.5, 0.5]
    _write_column_polymesh(poly, z_edges=[0.0, 0.2, 0.4, 0.6, 0.8, 1.0], nx=1, ny=1)
    pts_text = (poly / "points").read_text()
    (poly / "points").write_text(pts_text.replace("(0 ", "(-0.5 ").replace(" 0 ", " -0.5 ").replace("(1 ", "(0.5 ").replace(" 1 ", " 0.5 "))
    for t, d_val, a_top in ((20.0, 0.002, 0.8), (40.0, 0.004, 0.8), (60.0, 0.004, 0.8)):
        tdir = case / f"{t:g}"
        tdir.mkdir(parents=True)
        (tdir / "alpha.air").write_text(f"internalField nonuniform List<scalar> 5(0.2 0.2 0.2 {a_top} 0.95);\n")
        (tdir / "d.air").write_text(f"internalField nonuniform List<scalar> 5({d_val} {d_val} {d_val} 0.009 0.009);\n")

    # At z=0.50 (cell 2), t=20 gives d=0.002, t=40 gives d=0.004, t=60 gives d=0.004.
    # Disjoint split [20, 40) -> half1 = 0.002; [40, 60] -> half2 = 0.004. (If t=40 were double counted, half1 != 0.002!)
    res_50 = val._plane_d32(case, 0.50, 0.2, 20.0, 60.0, inlet_patch=CUSTOM_PATCHES["inlet"])
    assert res_50["z_fs_m"] == pytest.approx(0.6)
    assert res_50["half1_d32_m"] == pytest.approx(0.002)
    assert res_50["half2_d32_m"] == pytest.approx(0.004)
    # At z=0.70 (cell 3, centre >= z_fs=0.6, alpha=0.8 > 0.5; even if alpha were 0.4, below_fs excludes >= z_fs):
    for t in (20.0, 40.0, 60.0):
        (case / f"{t:g}" / "alpha.air").write_text("internalField nonuniform List<scalar> 5(0.2 0.2 0.2 0.4 0.8);\n")
    # Now cell 4 (0.8..1.0) has alpha=0.8 -> z_fs=0.8; cell 3 (centre 0.7 < 0.8) included, cell 4 (0.9 >= 0.8) excluded
    res_80 = val._plane_d32(case, 0.80, 0.25, 20.0, 60.0, inlet_patch=CUSTOM_PATCHES["inlet"])
    assert res_80["z_fs_m"] == pytest.approx(0.8)
    assert res_80["central_d32_m"] == pytest.approx(0.009)  # only cell 3 included, cell 4 excluded by below_fs

    # 4. Spec 507 Criterion 4 3-way verdicts ("pass" / "miss" / "does not decide")
    target = 0.002704
    ok_plane = {"central_d32_m": target, "half_window_rel_diff": 0.01}
    assert val._criterion4_flow_verdict(
        flow=40, target_070=target, fit_base_ok=True, fit_fine_ok=True,
        p070_base=ok_plane, p070_fine=ok_plane, control_d32_070=0.002373,
        control_fit_ok=True, sensitivities={f"s{i}": {"fit_converged": True, "rel_shift_from_base": 0.01} for i in range(5)},
    )["verdict"] == "pass"

    # Mixed mesh -> "does not decide" (not "miss")
    assert val._criterion4_flow_verdict(
        flow=40, target_070=target, fit_base_ok=True, fit_fine_ok=True,
        p070_base=ok_plane, p070_fine={"central_d32_m": target * 1.07, "half_window_rel_diff": 0.01},
        control_d32_070=0.002373, control_fit_ok=True, sensitivities=None,
    )["verdict"] == "does not decide"

    # >3% mesh diff with both outside on the same side is still a miss
    assert val._criterion4_flow_verdict(
        flow=100, target_070=0.003212, fit_base_ok=True, fit_fine_ok=True,
        p070_base={"central_d32_m": 0.0036, "half_window_rel_diff": 0.01},
        p070_fine={"central_d32_m": 0.0038, "half_window_rel_diff": 0.01},
        control_d32_070=0.00328, control_fit_ok=True, sensitivities=None,
    )["verdict"] == "miss"

    # Both outside same side with <3% mesh diff -> "miss"
    assert val._criterion4_flow_verdict(
        flow=100, target_070=0.003212, fit_base_ok=True, fit_fine_ok=True,
        p070_base={"central_d32_m": 0.00360, "half_window_rel_diff": 0.01},
        p070_fine={"central_d32_m": 0.00365, "half_window_rel_diff": 0.01},
        control_d32_070=0.00328, control_fit_ok=True, sensitivities=None,
    )["verdict"] == "miss"

    # Half-window drift >= 3% -> "does not decide"
    assert val._criterion4_flow_verdict(
        flow=40, target_070=target, fit_base_ok=True, fit_fine_ok=True,
        p070_base={"central_d32_m": target, "half_window_rel_diff": 0.031},
        p070_fine=ok_plane, control_d32_070=0.002373, control_fit_ok=True, sensitivities=None,
    )["verdict"] == "does not decide"

    # 40 L/min control inside band -> "does not decide"; 100 L/min control inside band -> "pass"
    assert val._criterion4_flow_verdict(
        flow=40, target_070=target, fit_base_ok=True, fit_fine_ok=True,
        p070_base=ok_plane, p070_fine=ok_plane, control_d32_070=target, control_fit_ok=True, sensitivities=None,
    )["verdict"] == "does not decide"
    assert val._criterion4_flow_verdict(
        flow=100, target_070=0.003212, fit_base_ok=True, fit_fine_ok=True,
        p070_base={"central_d32_m": 0.003212, "half_window_rel_diff": 0.01},
        p070_fine={"central_d32_m": 0.003212, "half_window_rel_diff": 0.01},
        control_d32_070=0.00328, control_fit_ok=True,
        sensitivities={f"s{i}": {"fit_converged": True, "rel_shift_from_base": 0.01} for i in range(5)},
    )["verdict"] == "pass"

    # 5. _check_euler_run log parsing and bounds check
    c3_dir = tmp_path / "c3_case"
    c3_dir.mkdir()
    (c3_dir / "twoPhaseEulerFoam.log").write_text(
        "Time = 40\ndeltaT = 0.01\nCourant Number mean: 0.1 max: 0.4\n"
        "Phase-1 volume fraction = 0.02 Min(alpha.air) = -1e-18 Max(alpha.air) = 1.0\nEnd\n"
    )
    ok_detail = {
        "state": "finished",
        "observable_errors": [],
        "reasons": [],
        "observables": {
            "final_time_s": 40.0,
            "max_gas_holdup": 1.0,
            "dispersion_gas_holdup": 0.02,
            "liquid_volume_drift_rel": 0.001,
            "mean_upward_liquid_velocity_m_s": 0.08,
        },
    }
    assert val._check_euler_run(ok_detail, c3_dir, end_time_s=40.0, check_deen_bands=True)["passed"] is True
    (c3_dir / "twoPhaseEulerFoam.log").write_text(
        "Time = 40\ndeltaT = 0.01\nPhase-1 volume fraction = 0.02 Min(alpha.air) = -1e-6 Max(alpha.air) = 1.0\nEnd\n"
    )
    assert val._check_euler_run(ok_detail, c3_dir, end_time_s=40.0, check_deen_bands=True)["passed"] is False


_SOURCES_IO_ERROR = (
    "--> FOAM FATAL IO ERROR: (openfoam-2412)\nsynthetic rejection text\n\n"
    "file: constant/phaseProperties/air/IATECoeffs/sources at line 1.\n\nFOAM exiting\n"
)


@pytest.mark.parametrize(
    ("first_output", "all_off", "retried"),
    [
        (_SOURCES_IO_ERROR, True, True),
        (_SOURCES_IO_ERROR.replace("FOAM FATAL IO", "[0] --> FOAM FATAL IO").replace("\nfile:", "\n[0] file:"), True, True),
        (_SOURCES_IO_ERROR, False, False),
        ("Time = 0.1\n" + _SOURCES_IO_ERROR, True, False),
        (_SOURCES_IO_ERROR.replace("IATECoeffs/sources", "IATECoeffs/dMax"), True, False),
        (_SOURCES_IO_ERROR.replace("phaseProperties/air/IATECoeffs/sources", "fvSchemes/divSchemes"), True, False),
        ("--> FOAM FATAL ERROR: sources\nFOAM exiting\n", True, False),
        ("Segmentation fault\n", True, False),
    ],
)
def test_zero_coefficient_fallback_only_follows_an_explicit_empty_sources_rejection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, first_output: str, all_off: bool, retried: bool,
) -> None:
    mesh_record, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    monkeypatch.setattr(euler_euler_execution, "resolve_tool", lambda _tool, _registry=None: {"version_pin": "v2412"})
    solved: list[str] = []

    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        if tool_id != "openfoam_twophaseeulerfoam":
            return ToolRunResult(0, "ok\n", "")
        solved.append((cwd / "constant/phaseProperties").read_text(encoding="utf-8"))
        # The second attempt fails for another reason, which must be reported as it is.
        return ToolRunResult(1, first_output if len(solved) == 1 else "unrelated second failure\n", "")

    monkeypatch.setattr(euler_euler_execution, "run_tool", fake_run)
    switches = dict.fromkeys(
        ("iate_source_wake_entrainment", "iate_source_random_coalescence", "iate_source_turbulent_breakup"), "no",
    ) if all_off else {}
    case = tmp_path / "case"
    result = execute_generic_flow(
        _admit_iate(gravity_m_s2=[-9.81, 0, 0], **switches), mesh_run_id=mesh_record["run_id"],
        mesh_run_record=mesh_record, mesh_setup=mesh_setup, mesh_case_dir=mesh_dir, case_dir=case,
        current_candidate_digest=CANDIDATE_DIGEST, current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )

    assert result.status == "refused" and "exit_1" in result.reasons[0]
    logs = [run["log"] for run in result.tool_runs if run["tool"] == "openfoam_twophaseeulerfoam"]
    if not retried:
        assert len(solved) == 1 and logs == ["twoPhaseEulerFoam.log"]
        return
    assert "sources ();" in solved[0] and "Cwe 0;" in solved[1] and "Cti 0;" in solved[1]
    assert logs == ["twoPhaseEulerFoam.emptySources.log", "twoPhaseEulerFoam.log"]
    assert (case / logs[0]).read_text(encoding="utf-8") == first_output
    assert result.files["constant/phaseProperties"] == hashlib.sha256(
        (case / "constant/phaseProperties").read_bytes()).hexdigest()


def test_accepted_zero_coefficient_retry_is_reported_as_the_encoding_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    mesh_record, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    monkeypatch.setattr(euler_euler_execution, "resolve_tool", lambda _tool, _registry=None: {"version_pin": "v2412"})
    attempts: list[str] = []
    finished = "Time = 10\nCourant Number mean: 0.1 max: 0.4\nEnd\n"

    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        if tool_id != "openfoam_twophaseeulerfoam":
            return ToolRunResult(0, "ok\n", "")
        attempts.append(tool_id)
        return ToolRunResult(1, _SOURCES_IO_ERROR, "") if len(attempts) == 1 else ToolRunResult(0, finished, "")

    parsed: list[bool] = []

    def fake_parse(*_args, iate_zero_coeff_fallback: bool = False):
        parsed.append(iate_zero_coeff_fallback)
        return "10", {}, ()

    monkeypatch.setattr(euler_euler_execution, "run_tool", fake_run)
    monkeypatch.setattr(euler_euler_execution, "parse_euler_observables", fake_parse)
    result = execute_generic_flow(
        _admit_iate(
            gravity_m_s2=[-9.81, 0, 0], iate_source_wake_entrainment="no",
            iate_source_random_coalescence="no", iate_source_turbulent_breakup="no",
        ),
        mesh_run_id=mesh_record["run_id"], mesh_run_record=mesh_record, mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir, case_dir=tmp_path / "case",
        current_candidate_digest=CANDIDATE_DIGEST, current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert result.status == "finished", result.reasons
    assert parsed == [True]


@pytest.mark.parametrize("rank_copies", [False, True])
def test_parallel_empty_sources_retry_updates_shared_or_decomposed_dictionary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, rank_copies: bool,
) -> None:
    mesh_record, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    monkeypatch.setattr(euler_euler_execution, "resolve_tool", lambda _tool, _registry=None: {"version_pin": "v2412"})
    pstream = tmp_path / "libPstream.so"
    pstream.touch()
    monkeypatch.setattr(euler_euler_execution, "mpi_solver_args",
                        lambda _solver, _processors, _case: ["-genv", "LD_PRELOAD", str(pstream)])
    attempts: list[list[str]] = []

    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        if tool_id == "openfoam_decomposepar" and rank_copies:
            source = (cwd / "constant/phaseProperties").read_text(encoding="utf-8")
            for rank in range(2):
                path = cwd / f"processor{rank}/constant/phaseProperties"
                path.parent.mkdir(parents=True)
                path.write_text(source, encoding="utf-8")
        if tool_id == "openfoam_mpiexec":
            paths = ([cwd / f"processor{rank}/constant/phaseProperties" for rank in range(2)]
                     if rank_copies else [cwd / "constant/phaseProperties"])
            attempts.append([path.read_text(encoding="utf-8") for path in paths])
            return ToolRunResult(1, _SOURCES_IO_ERROR if len(attempts) == 1 else "second failure\n", "")
        return ToolRunResult(0, "ok\n", "")

    monkeypatch.setattr(euler_euler_execution, "run_tool", fake_run)
    case = tmp_path / "case"
    result = execute_generic_flow(
        _admit_iate(gravity_m_s2=[-9.81, 0, 0], processors=2,
                    iate_source_wake_entrainment="no", iate_source_random_coalescence="no",
                    iate_source_turbulent_breakup="no"),
        mesh_run_id=mesh_record["run_id"], mesh_run_record=mesh_record, mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir, case_dir=case, current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert result.status == "refused" and len(attempts) == 2
    assert all("sources ();" in content for content in attempts[0])
    assert all("Cwe 0;" in content and "Cti 0;" in content for content in attempts[1])
    assert [run["tool"] for run in result.tool_runs] == [
        "openfoam_setfields", "openfoam_decomposepar", "openfoam_mpiexec", "openfoam_mpiexec",
    ]
    assert result.files["constant/phaseProperties"] == hashlib.sha256(
        (case / "constant/phaseProperties").read_bytes()).hexdigest()
    for rank in range(2):
        relative = f"processor{rank}/constant/phaseProperties"
        if rank_copies:
            assert result.files[relative] == hashlib.sha256((case / relative).read_bytes()).hexdigest()
        else:
            assert relative not in result.files


@pytest.mark.parametrize("link_kind", ["file_symlink", "parent_symlink", "hardlink"])
def test_parallel_empty_sources_retry_does_not_write_through_links(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, link_kind: str,
) -> None:
    mesh_record, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    monkeypatch.setattr(euler_euler_execution, "resolve_tool", lambda _tool, _registry=None: {"version_pin": "v2412"})
    pstream = tmp_path / "libPstream.so"
    pstream.touch()
    monkeypatch.setattr(euler_euler_execution, "mpi_solver_args",
                        lambda _solver, _processors, _case: ["-genv", "LD_PRELOAD", str(pstream)])
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "phaseProperties"
    sentinel.write_text("untouched", encoding="utf-8")
    attempts = 0

    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        nonlocal attempts
        if tool_id == "openfoam_decomposepar":
            for rank in range(2):
                path = cwd / f"processor{rank}/constant/phaseProperties"
                path.parent.mkdir(parents=True)
                path.write_bytes((cwd / "constant/phaseProperties").read_bytes())
            bad = cwd / "processor1/constant/phaseProperties"
            if link_kind == "parent_symlink":
                bad.unlink()
                bad.parent.rmdir()
                bad.parent.symlink_to(outside, target_is_directory=True)
            else:
                bad.unlink()
                if link_kind == "hardlink":
                    bad.hardlink_to(sentinel)
                else:
                    bad.symlink_to(sentinel)
        if tool_id == "openfoam_mpiexec":
            attempts += 1
            return ToolRunResult(1, _SOURCES_IO_ERROR, "")
        return ToolRunResult(0, "ok\n", "")

    monkeypatch.setattr(euler_euler_execution, "run_tool", fake_run)
    case = tmp_path / "case"
    result = execute_generic_flow(
        _admit_iate(gravity_m_s2=[-9.81, 0, 0], processors=2,
                    iate_source_wake_entrainment="no", iate_source_random_coalescence="no",
                    iate_source_turbulent_breakup="no"),
        mesh_run_id=mesh_record["run_id"], mesh_run_record=mesh_record, mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir, case_dir=case, current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert result.status == "refused"
    if link_kind == "hardlink":
        assert "exit_1" in result.reasons[0] and attempts == 2
        relative = "processor1/constant/phaseProperties"
        assert "Cwe 0;" in (case / relative).read_text(encoding="utf-8")
        assert result.files[relative] == hashlib.sha256((case / relative).read_bytes()).hexdigest()
    else:
        assert "unsafe phaseProperties" in result.reasons[0] and attempts == 1
    assert sentinel.read_text(encoding="utf-8") == "untouched"
    if link_kind != "hardlink":
        assert "sources ();" in (case / "constant/phaseProperties").read_text(encoding="utf-8")


def _run_parallel_fallback_case(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    rank_count: int = 2,
    rank_phase_props: bool = True,
    write_rank_times: callable | None = None,
    write_reconstructed: callable | None = None,
    postprocess_result: ToolRunResult | None = None,
    parse_result: tuple[str | None, dict, tuple[str, ...]] = ("10", {}, ()),
    drop_hook: callable | None = None,
):
    mesh_record, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    monkeypatch.setattr(euler_euler_execution, "resolve_tool", lambda _tool, _registry=None: {"version_pin": "v2412"})
    pstream = tmp_path / "libPstream.so"
    pstream.touch()
    monkeypatch.setattr(euler_euler_execution, "mpi_solver_args",
                        lambda _solver, _processors, _case: ["-genv", "LD_PRELOAD", str(pstream)])
    finished = "Time = 10\nCourant Number mean: 0.1 max: 0.4\nEnd\n"
    attempts: list[list[str]] = []
    seen_ranks: dict[str, bool] = {}

    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        if tool_id == "openfoam_decomposepar":
            source = (cwd / "constant/phaseProperties").read_text(encoding="utf-8")
            for rank in range(rank_count):
                part = cwd / f"processor{rank}"
                (part / "constant/polyMesh").mkdir(parents=True)
                (part / "constant/polyMesh/cellProcAddressing").write_text("0\n", encoding="utf-8")
                if rank_phase_props:
                    (part / "constant/phaseProperties").write_text(source, encoding="utf-8")
                (part / "0").mkdir(parents=True)
                (part / "0/alpha.air").write_text("alpha0\n", encoding="utf-8")
            return ToolRunResult(0, "ok\n", "")
        if tool_id == "openfoam_mpiexec":
            props_paths = ([(cwd / f"processor{rank}/constant/phaseProperties") for rank in range(rank_count)]
                           if rank_phase_props else [cwd / "constant/phaseProperties"])
            attempts.append([path.read_text(encoding="utf-8") for path in props_paths])
            if len(attempts) == 1:
                return ToolRunResult(1, _SOURCES_IO_ERROR, "")
            if write_rank_times is not None:
                write_rank_times(cwd)
            else:
                for rank in range(rank_count):
                    tdir = cwd / f"processor{rank}/10"
                    (tdir / "uniform").mkdir(parents=True)
                    (tdir / "alpha.air").write_text("alpha\n", encoding="utf-8")
                    (tdir / "d.air").write_text("diam\n", encoding="utf-8")
                    (tdir / "uniform/time").write_text("10\n", encoding="utf-8")
            return ToolRunResult(0, finished, "")
        if tool_id == "openfoam_reconstructpar":
            if write_reconstructed is not None:
                write_reconstructed(cwd)
            else:
                tdir = cwd / "10"
                (tdir / "uniform").mkdir(parents=True)
                (tdir / "alpha.air").write_text("alpha\n", encoding="utf-8")
                (tdir / "d.air").write_text("diam\n", encoding="utf-8")
                (tdir / "uniform/time").write_text("10\n", encoding="utf-8")
            return ToolRunResult(0, "ok\n", "")
        if tool_id == "openfoam_postprocess":
            seen_ranks["postprocess"] = all((cwd / f"processor{rank}").is_dir() for rank in range(rank_count))
            return postprocess_result if postprocess_result is not None else ToolRunResult(0, "ok\n", "")
        return ToolRunResult(0, "ok\n", "")

    parsed_flags: list[bool] = []

    def fake_parse(case_dir, *_args, iate_zero_coeff_fallback: bool = False):
        seen_ranks["parse"] = all((case_dir / f"processor{rank}").is_dir() for rank in range(rank_count))
        parsed_flags.append(iate_zero_coeff_fallback)
        return parse_result

    monkeypatch.setattr(euler_euler_execution, "run_tool", fake_run)
    monkeypatch.setattr(euler_euler_execution, "parse_euler_observables", fake_parse)
    if drop_hook is not None:
        monkeypatch.setattr(euler_euler_execution, "drop_processor_copies", drop_hook)
    case = tmp_path / "case"
    result = execute_generic_flow(
        _admit_iate(gravity_m_s2=[-9.81, 0, 0], processors=2,
                    iate_source_wake_entrainment="no", iate_source_random_coalescence="no",
                    iate_source_turbulent_breakup="no"),
        mesh_run_id=mesh_record["run_id"], mesh_run_record=mesh_record, mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir, case_dir=case, current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    return case, result, attempts, seen_ranks, parsed_flags


def test_parallel_empty_sources_fallback_success_cleans_ranks_and_reconciles_manifest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    case, result, attempts, seen_ranks, parsed_flags = _run_parallel_fallback_case(monkeypatch, tmp_path)
    assert result.status == "finished", result.reasons
    assert len(attempts) == 2
    assert all("sources ();" in text for text in attempts[0])
    assert all("Cwe 0;" in text and "Crc 0;" in text and "Cti 0;" in text for text in attempts[1])
    assert parsed_flags == [True]
    assert seen_ranks == {"postprocess": True, "parse": True}
    assert not (case / "processor0").exists()
    assert not (case / "processor1").exists()
    assert "processor0/constant/phaseProperties" not in result.files
    assert "processor1/constant/phaseProperties" not in result.files
    assert result.files["constant/phaseProperties"] == hashlib.sha256(
        (case / "constant/phaseProperties").read_bytes()).hexdigest()
    assert all((case / rel).is_file() for rel in result.files)


def test_parallel_empty_sources_fallback_partial_cleanup_reconciles_retained_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    def drop_only_rank0(case_dir: Path) -> None:
        import shutil
        shutil.rmtree(case_dir / "processor0")

    case, result, _attempts, _seen_ranks, _parsed_flags = _run_parallel_fallback_case(
        monkeypatch, tmp_path, drop_hook=drop_only_rank0,
    )
    assert result.status == "finished", result.reasons
    assert not (case / "processor0").exists()
    assert (case / "processor1/constant/phaseProperties").is_file()
    assert "processor0/constant/phaseProperties" not in result.files
    assert result.files["processor1/constant/phaseProperties"] == hashlib.sha256(
        (case / "processor1/constant/phaseProperties").read_bytes()).hexdigest()


@pytest.mark.parametrize(
    ("rank_name", "reconstructed_name"),
    [
        ("alpha.air", "alpha.air.gz"),
        ("alpha.air.gz", "alpha.air"),
        ("alpha.air.gz", "alpha.air.gz"),
    ],
)
def test_parallel_cleanup_accepts_compressed_reconstructed_fields(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, rank_name: str, reconstructed_name: str,
) -> None:
    def write_rank_times(cwd: Path) -> None:
        for rank in range(2):
            tdir = cwd / f"processor{rank}/10"
            tdir.mkdir(parents=True)
            (tdir / rank_name).write_bytes(b"compressed-or-plain")

    def write_reconstructed(cwd: Path) -> None:
        tdir = cwd / "10"
        tdir.mkdir(parents=True)
        (tdir / reconstructed_name).write_bytes(b"reconstructed")

    case, result, _attempts, _seen_ranks, _parsed_flags = _run_parallel_fallback_case(
        monkeypatch, tmp_path, write_rank_times=write_rank_times, write_reconstructed=write_reconstructed,
    )
    assert result.status == "finished", result.reasons
    assert not (case / "processor0").exists() and not (case / "processor1").exists()
    assert not any(key.startswith("processor") for key in result.files)


@pytest.mark.parametrize(
    "scenario",
    [
        "missing_reconstructed_field",
        "empty_reconstructed_field",
        "missing_rank",
        "extra_processor_dir",
        "symlinked_reconstructed_field",
        "postprocess_failure",
        "parse_validation_failure",
        "unknown_processor_subdir",
        "missing_uniform_file",
    ],
)
def test_parallel_preserves_ranks_on_missing_field_postprocess_or_parse_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, scenario: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_field = outside / "d.air"
    outside_field.write_text("external\n", encoding="utf-8")

    def write_rank_times(cwd: Path) -> None:
        count = 1 if scenario == "missing_rank" else 2
        for rank in range(count):
            tdir = cwd / f"processor{rank}/10"
            (tdir / "uniform").mkdir(parents=True)
            (tdir / "alpha.air").write_text("alpha\n", encoding="utf-8")
            (tdir / "d.air").write_text("diam\n", encoding="utf-8")
            (tdir / "uniform/time").write_text("10\n", encoding="utf-8")
        if scenario == "extra_processor_dir":
            extra = cwd / "processor2/10"
            extra.mkdir(parents=True)
            (extra / "alpha.air").write_text("alpha\n", encoding="utf-8")
        if scenario == "unknown_processor_subdir":
            unknown = cwd / "processor1/extraDir"
            unknown.mkdir(parents=True)
            (unknown / "field").write_text("x\n", encoding="utf-8")

    def write_reconstructed(cwd: Path) -> None:
        tdir = cwd / "10"
        if scenario != "missing_uniform_file":
            (tdir / "uniform").mkdir(parents=True)
            (tdir / "uniform/time").write_text("10\n", encoding="utf-8")
        else:
            tdir.mkdir(parents=True)
        (tdir / "alpha.air").write_text("alpha\n", encoding="utf-8")
        if scenario == "missing_reconstructed_field":
            return
        if scenario == "empty_reconstructed_field":
            (tdir / "d.air").write_text("", encoding="utf-8")
            return
        if scenario == "symlinked_reconstructed_field":
            (tdir / "d.air").symlink_to(outside_field)
            return
        (tdir / "d.air").write_text("diam\n", encoding="utf-8")

    postprocess_result = (ToolRunResult(1, "postProcess failed\n", "")
                          if scenario == "postprocess_failure" else None)
    parse_result = (("10", {}, ("d.air is missing at written time 10",))
                    if scenario == "parse_validation_failure" else ("10", {}, ()))
    rank_count = 1 if scenario == "missing_rank" else 2
    rank_phase_props = scenario != "missing_rank"
    case, result, _attempts, seen_ranks, _parsed_flags = _run_parallel_fallback_case(
        monkeypatch, tmp_path, rank_count=rank_count, rank_phase_props=rank_phase_props,
        write_rank_times=write_rank_times, write_reconstructed=write_reconstructed,
        postprocess_result=postprocess_result, parse_result=parse_result,
    )
    if scenario in {"postprocess_failure", "parse_validation_failure"}:
        assert result.status == "refused"
    else:
        assert result.status == "finished", result.reasons
    if scenario != "postprocess_failure":
        assert seen_ranks["postprocess"] is True and seen_ranks["parse"] is True
    for rank in range(rank_count):
        assert (case / f"processor{rank}/10/d.air").is_file()
        relative = f"processor{rank}/constant/phaseProperties"
        if rank_phase_props:
            assert (case / relative).is_file()
            assert result.files[relative] == hashlib.sha256((case / relative).read_bytes()).hexdigest()
        else:
            assert relative not in result.files
    if scenario == "extra_processor_dir":
        assert (case / "processor2/10/alpha.air").is_file()
