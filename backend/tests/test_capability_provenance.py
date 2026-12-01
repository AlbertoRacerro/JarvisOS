"""Offline tests for Spec 403 — CAPABILITY-PROVENANCE-1."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.modules.coding import relay_monitor
from app.modules.coding.capability_provenance import trace_capability
from app.modules.coding.runtime_routes import router as coding_router


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "feat: add alpha widget (#123)"], cwd=repo, check=True, capture_output=True)


def _seed_synthetic_repo(repo: Path) -> None:
    _write(
        repo / "docs" / "specs" / "STATUS.md",
        "# Spec status\n\n## Registry\n"
        "| Spec | Status | Implementation PR | Name | Depends on | Description |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| 901 | merged | [#123](https://example.invalid/123) | ALPHA-WIDGET-1 | — | Alpha widget capability. |\n"
        "| 902 | planned | — | BETA-ONLY-SPEC-1 | 901 | Spec only planned capability. |\n"
        "| 903 | merged | [#124](https://example.invalid/124) | GAMMA-BACKEND-1 | — | Backend only service. |\n",
    )
    _write(repo / "docs" / "specs" / "901-alpha-widget.md", "# 901 — ALPHA-WIDGET-1\n\nAlpha widget spec.\n")
    _write(
        repo / "backend" / "app" / "modules" / "coding" / "alpha_widget.py",
        "def get_alpha_widget() -> str:\n    return 'alpha-widget'\n",
    )
    _write(
        repo / "backend" / "app" / "modules" / "coding" / "gamma_service.py",
        "def run_gamma_backend() -> str:\n    return 'gamma-backend'\n",
    )
    _write(
        repo / "frontend" / "src" / "pages" / "AlphaPage.tsx",
        "export function AlphaPage() { return <div>alpha-widget</div>; }\n",
    )
    _write(
        repo / "frontend" / "src" / "components" / "DeltaOnly.tsx",
        "export function DeltaOnly() { return <div>delta-ui-only</div>; }\n",
    )


def test_trace_capability_present_and_registered_with_git_and_no_host_paths(tmp_path: Path) -> None:
    repo = tmp_path / "synthetic-repo"
    _seed_synthetic_repo(repo)
    _init_git_repo(repo)

    result = trace_capability(repo, "alpha-widget", limit=10)

    assert result["verdict"] == "present_and_registered"
    assert len(result["specs"]) == 1
    assert result["specs"][0]["spec_id"] == "901"
    assert result["specs"][0]["prs"] == [123]
    assert result["specs"][0]["spec_path"] == "docs/specs/901-alpha-widget.md"

    assert any(m["path"] == "backend/app/modules/coding/alpha_widget.py" for m in result["backend_matches"])
    assert any(
        m["path"] == "frontend/src/pages/AlphaPage.tsx" and m["kind"] == "page"
        for m in result["ui_matches"]
    )
    assert result["git_status"] == "available"
    assert result["last_change"] is not None
    assert result["last_change"]["pr_numbers"] == [123]
    assert len(result["last_change"]["sha"]) == 40

    serialized = json.dumps(result)
    assert str(repo) not in serialized
    assert str(tmp_path) not in serialized
    assert str(Path.home()) not in serialized


def test_trace_capability_verdict_variants_and_non_git_dir(tmp_path: Path) -> None:
    repo = tmp_path / "non-git-repo"
    _seed_synthetic_repo(repo)

    spec_only = trace_capability(repo, "902")
    assert spec_only["verdict"] == "spec_only_not_implemented"
    assert spec_only["git_status"] == "unavailable"
    assert spec_only["last_change"] is None
    assert spec_only["specs"][0]["spec_id"] == "902"

    backend_only = trace_capability(repo, "gamma-backend")
    assert backend_only["verdict"] == "present_in_code_not_ui_registered"
    assert backend_only["git_status"] == "unavailable"

    ui_only = trace_capability(repo, "delta-ui-only")
    assert ui_only["verdict"] == "ui_only"

    not_found = trace_capability(repo, "definitely-missing-capability-xyz")
    assert not_found["verdict"] == "not_found"
    assert not_found["specs"] == []
    assert not_found["ui_matches"] == []
    assert not_found["backend_matches"] == []


def test_trace_capability_validation_and_limit_clamping(tmp_path: Path) -> None:
    repo = tmp_path / "empty-repo"
    repo.mkdir()

    with pytest.raises(ValueError):
        trace_capability(repo, "")
    with pytest.raises(ValueError):
        trace_capability(repo, "   ")
    with pytest.raises(ValueError):
        trace_capability(repo, "bad\x00query")
    with pytest.raises(ValueError):
        trace_capability(repo, "x" * 201)

    clamped_low = trace_capability(repo, "anything", limit=0)
    assert clamped_low["limit"] == 1
    clamped_high = trace_capability(repo, "anything", limit=999)
    assert clamped_high["limit"] == 30


def test_capability_provenance_route_returns_200_and_422(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "route-repo"
    _seed_synthetic_repo(repo)
    _init_git_repo(repo)
    monkeypatch.setattr(relay_monitor, "relay_repo", lambda: repo)

    app = FastAPI()
    app.include_router(coding_router)
    client = TestClient(app)

    ok = client.get("/api/coding/capability-provenance", params={"query": "901", "limit": 5})
    assert ok.status_code == 200
    body = ok.json()
    assert body["verdict"] == "present_and_registered"
    assert body["last_change"]["pr_numbers"] == [123]
    assert str(repo) not in ok.text

    assert client.get("/api/coding/capability-provenance", params={"query": ""}).status_code == 422
    assert client.get("/api/coding/capability-provenance", params={"query": "   "}).status_code == 422
    assert client.get("/api/coding/capability-provenance", params={"query": "901", "limit": 0}).status_code == 422
    assert client.get("/api/coding/capability-provenance", params={"query": "901", "limit": 31}).status_code == 422
