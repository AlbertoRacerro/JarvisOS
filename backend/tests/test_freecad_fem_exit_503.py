"""Spec 503 failures must take precedence over partial output."""

import importlib.util
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.modules.bluecad.freecad_fem import execution


def test_nonzero_worker_exit_invalidates_success_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "fake_worker.py"
    script.write_text(
        "from pathlib import Path\n"
        "Path('result.json').write_text('{\"ok\": true}')\n"
        "raise SystemExit(7)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(execution, "WORKER_SCRIPT", script)
    limits = execution.RunLimits(
        wall_seconds=5, memory_bytes=2**30, disk_bytes=2**30, output_bytes=2**20, disk_path=tmp_path,
    )
    with pytest.raises(execution.FemExecutionError) as error:
        execution.run_worker("run", tmp_path, {}, limits, Path(sys.executable))
    assert error.value.code == "FREECAD_FEM_WORKER_PROTOCOL_ERROR"
    assert error.value.detail["returncode"] == 7


@pytest.fixture
def worker():
    spec = importlib.util.spec_from_file_location("worker", execution.WORKER_SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("status", [1, -9, None, RuntimeError()])
def test_failed_solver_never_loads_partial_results(worker, status) -> None:
    fea = Mock()
    fea.ccx_run.side_effect = [status]
    with pytest.raises(worker.WorkerError) as error:
        worker._solve_and_load(fea)
    assert error.value.code == "FREECAD_FEM_SOLVER_FAILED"
    fea.load_results.assert_not_called()


@pytest.mark.parametrize("failure", [RuntimeError(), None])
def test_load_exception_or_missing_document_results_fail(worker, failure) -> None:
    fea = Mock(results_present=False)
    fea.ccx_run.return_value = 0
    fea.load_results.side_effect = failure
    with pytest.raises(worker.WorkerError) as error:
        worker._solve_and_load(fea)
    assert error.value.code == "FREECAD_FEM_RESULT_LOAD_FAILED"


def test_solver_and_document_succeed(worker) -> None:
    fea = Mock(results_present=True)
    fea.ccx_run.return_value = 0
    worker._solve_and_load(fea)
    fea.load_results.assert_called_once_with()
