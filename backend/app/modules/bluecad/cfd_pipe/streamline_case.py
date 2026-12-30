"""Case directories for the native ``streamLine`` function object (spec 504).

A case holds the verified bytes of a checked mesh, one velocity field and a ``controlDict`` with a
single ``streamLine``. For tracks the field is the exact ``U`` of a flow run, checked against the
digest the caller passes; for light rays it is uniform along the beam. ``velocity_record`` is what a
finished flow run has to store so that a later track run can authenticate ``U``; a field with no
stored digest is never hashed into trust.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from app.modules.bluecad.cfd_pipe.foam_dict import fmt_scalar, render
from app.modules.bluecad.cfd_pipe.snappy_execution import POLYMESH_FILES

SINGLE_PHASE_SOLVERS = ("simpleFoam", "buoyantBoussinesqSimpleFoam")
FUNCTION_NAME = "tracks"


class VelocityError(ValueError):
    """The source flow or its field cannot be used; the message says what to do."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _field_path(case_dir: Path, time: str) -> Path:
    raw_case = Path(case_dir)
    if raw_case.is_symlink():
        raise VelocityError("VELOCITY_SYMLINK", "the flow case directory must not be a symlink")
    case_dir = raw_case.resolve()
    if isinstance(time, bool) or not isinstance(time, str) or not time or any(ch.isspace() for ch in time) or "_" in time:
        raise VelocityError("VELOCITY_TIME_INVALID", f"{time!r} is not a written time of a flow run")
    try:
        value = float(time)
    except (TypeError, ValueError):
        value = math.nan
    if not (math.isfinite(value) and value > 0 and Path(time).name == time):
        raise VelocityError("VELOCITY_TIME_INVALID", f"{time!r} is not a written time of a flow run")
    directory = case_dir / str(time)
    path = directory / "U"
    if directory.is_symlink() or path.is_symlink():
        raise VelocityError("VELOCITY_SYMLINK", "the velocity field must be a regular file of the run")
    if not path.is_file():
        if any(case_dir.glob(f"processor*/{time}/U")):
            raise VelocityError("VELOCITY_PROCESSOR_ONLY",
                                "only per-processor fields exist; rerun the flow so it is reconstructed")
        raise VelocityError("VELOCITY_MISSING", "the velocity field is missing; rerun the flow")
    return path


def velocity_record(case_dir: Path, final_time: str, polymesh_sha256: Mapping[str, str]) -> dict[str, Any]:
    """Digest of the final full-domain ``U``, taken by the flow run itself after any reconstruction."""
    return {"time": str(final_time), "sha256": _sha(_field_path(case_dir, final_time).read_bytes()),
            "polymesh_sha256": {name: polymesh_sha256[name] for name in POLYMESH_FILES}}


def read_velocity(case_dir: Path, time: str, sha256: str) -> bytes:
    """The bytes of ``U`` when they are exactly the recorded ones."""
    data = _field_path(case_dir, time).read_bytes()
    if _sha(data) != sha256:
        raise VelocityError("VELOCITY_MODIFIED", "the velocity field changed after the flow run; rerun the flow")
    return data


def read_source_velocity(flow_record: Mapping[str, Any], flow_case_dir: Path,
                         mesh_record: Mapping[str, Any]) -> tuple[bytes, dict[str, Any]]:
    """The velocity of a finished, converged single-phase flow run on this mesh run, or a refusal."""
    from app.modules.bluecad.cfd_pipe import archive as cfd_archive

    raw_case = Path(flow_case_dir)
    if raw_case.is_symlink():
        raise VelocityError("VELOCITY_SYMLINK", "the flow case directory must not be a symlink")
    if flow_record.get("kind") != "generic_flow" or flow_record.get("state") != "finished" \
            or flow_record.get("status") != "finished":
        raise VelocityError("SOURCE_NOT_FINISHED", "the source must be a finished generic flow run")
    if flow_record.get("residual_converged") is not True:
        raise VelocityError("SOURCE_NOT_CONVERGED", "the source flow run did not reach its residual target")
    if flow_record.get("solver_mode") not in SINGLE_PHASE_SOLVERS:
        raise VelocityError("SOURCE_NOT_SINGLE_PHASE", "the source must be a single-phase flow run")
    for key, mesh_key in (("mesh_run_id", "run_id"), ("component_id", "component_id"),
                          ("candidate_digest", "candidate_digest")):
        if not flow_record.get(key) or flow_record.get(key) != mesh_record.get(mesh_key):
            raise VelocityError("SOURCE_FOREIGN", f"the flow run and the mesh run differ in {key}")
    recorded = flow_record.get("velocity")
    if not isinstance(recorded, Mapping) or not recorded.get("sha256"):
        raise VelocityError("VELOCITY_NOT_RECORDED",
                            "this flow run recorded no velocity digest; rerun the flow")
    mesh_sha = (mesh_record.get("mesh") or {}).get("polymesh_sha256")
    if recorded.get("polymesh_sha256") != mesh_sha or not mesh_sha:
        raise VelocityError("SOURCE_FOREIGN", "the velocity was recorded on a different mesh")
    if recorded.get("time") != flow_record.get("final_time"):
        raise VelocityError("VELOCITY_TIME_INVALID", "the recorded field is not the final time of the run")
    time_str = str(recorded["time"])
    try:
        return read_velocity(raw_case, time_str, str(recorded["sha256"])), dict(recorded)
    except VelocityError as exc:
        if exc.code != "VELOCITY_MISSING":
            raise
        run_dir = raw_case.parent
        if not cfd_archive.has_verified_archive(run_dir):
            raise
        rel = f"{time_str}/U"
        archived = cfd_archive.read_archived_case_files(run_dir, [rel])
        data = archived.get(rel)
        if data is None:
            raise VelocityError("VELOCITY_MISSING", "the velocity field is missing from the verified archive") from exc
        if _sha(data) != str(recorded["sha256"]):
            raise VelocityError("VELOCITY_MODIFIED", "the archived velocity field digest does not match") from exc
        return data, dict(recorded)


def uniform_velocity(direction: Sequence[float], patches: Sequence[str]) -> bytes:
    """A uniform ``volVectorField`` with the same value on every patch."""
    value = "uniform " + fmt_scalar(tuple(float(v) for v in direction))
    return render("volVectorField", "1", "U", {
        "dimensions": "[0 1 -1 0 0 0 0]", "internalField": value,
        "boundaryField": {name: {"type": "fixedValue", "value": value} for name in patches},
    }).encode()


def streamline_dictionaries(time: str, seeds: Sequence[Sequence[float]], *, direction: str, n_sub_cycle: int,
                            life_time: int, scheme: str) -> dict[str, str]:
    control = {
        "application": "simpleFoam", "startFrom": "latestTime", "startTime": 0, "stopAt": "endTime",
        "endTime": str(time), "deltaT": 1, "writeControl": "timeStep", "writeInterval": 1,
        "writeFormat": "ascii", "writePrecision": 12, "timeFormat": "general", "timePrecision": 8,
        "functions": {FUNCTION_NAME: {
            "type": "streamLine", "libs": ('"libfieldFunctionObjects.so"',),
            "executeControl": "writeTime", "writeControl": "writeTime", "setFormat": "vtk",
            "direction": direction, "lifeTime": int(life_time), "nSubCycle": int(n_sub_cycle),
            "interpolationScheme": scheme, "cloud": "particleTracks", "fields": ("U",), "U": "U",
            "seedSampleSet": {"type": "cloud", "axis": "xyz",
                              "points": [tuple(float(v) for v in point) for point in seeds]},
        }},
    }
    schemes: dict[str, Any] = {key: {} for key in ("ddtSchemes", "gradSchemes", "divSchemes", "laplacianSchemes",
                                                    "interpolationSchemes", "snGradSchemes")}
    return {
        "system/controlDict": render("dictionary", "system", "controlDict", control),
        "system/fvSchemes": render("dictionary", "system", "fvSchemes", schemes),
        "system/fvSolution": render("dictionary", "system", "fvSolution", {}),
    }


def write_streamline_case(case_dir: Path, polymesh: Mapping[str, bytes], velocity: bytes, time: str,
                          dictionaries: Mapping[str, str]) -> dict[str, str]:
    """Write a fresh case from verified bytes; returns the digest of every file written."""
    case_dir = Path(case_dir).resolve()
    if case_dir.exists() and any(case_dir.iterdir()):
        raise VelocityError("CASE_NOT_EMPTY", "a track or ray case needs a fresh directory")
    contents = {f"constant/polyMesh/{name}": polymesh[name] for name in POLYMESH_FILES}
    contents[f"{time}/U"] = velocity
    contents.update({relative: text.encode() for relative, text in dictionaries.items()})
    files = {}
    for relative, data in contents.items():
        path = case_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        files[relative] = _sha(path.read_bytes())
        if files[relative] != _sha(data):
            raise VelocityError("CASE_COPY_MISMATCH", f"{relative} differs after writing")
    return files
