"""Spec 498 D1.4 regression tests for repository truth SHA resolution."""
from __future__ import annotations

import http.client
import json

import pytest

from app.modules.coding import repository_truth as rt

REPOSITORY = "AlbertoRacerro/JarvisOS"
SHA = "a" * 40


def test_d1_4_github_request_supports_custom_accept_header(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_headers: list[dict[str, str]] = []

    class _Resp:
        status = 200

        def read(self, _limit: int) -> bytes:
            return (SHA + "\n").encode("utf-8")

        def getheaders(self) -> list[tuple[str, str]]:
            return []

    class _Conn:
        def __init__(self, host: str, timeout: float | None = None) -> None:
            self.sock = None

        def request(self, method: str, path: str, headers: dict[str, str] | None = None) -> None:
            seen_headers.append(dict(headers or {}))

        def getresponse(self) -> _Resp:
            return _Resp()

        def close(self) -> None:
            return None

    monkeypatch.setattr(http.client, "HTTPSConnection", _Conn)
    resp = rt._github_request(
        f"/repos/{REPOSITORY}/commits/master",
        accept="application/vnd.github.sha",
    )
    assert resp.status == 200
    assert seen_headers[0]["Accept"] == "application/vnd.github.sha"


def test_d1_4_resolve_sha_uses_vnd_github_sha_without_oversized_commit_json() -> None:
    """D1.4: _resolve_sha requests application/vnd.github.sha and parses a 40-char plain SHA,
    avoiding MAX_AGGREGATE_BYTES failures on large commits while preserving JSON stub fallback."""
    seen: list[tuple[str, str | None]] = []

    def sha_transport(path: str, *, accept: str | None = None) -> rt.HttpResponse:
        seen.append((path, accept))
        if accept == "application/vnd.github.sha":
            return rt.HttpResponse(status=200, headers={}, body=f"{SHA}\n".encode())
        # Simulate a >1 MiB full commit JSON payload when application/vnd.github.sha is not requested
        raise rt.RepositoryTruthError("oversized", "provider response exceeded aggregate byte bound")

    service = rt.RepositoryTruthService([REPOSITORY], transport=sha_transport)
    result = service.repository_ref_truth(REPOSITORY, "master")
    assert result.resolved_sha == SHA
    assert result.payload == {"sha": SHA}
    assert seen == [(f"/repos/{REPOSITORY}/commits/master", "application/vnd.github.sha")]

    # Legacy 1-arg transport returning JSON {"sha": ...} keeps working
    legacy_calls: list[str] = []

    def legacy_transport(path: str) -> rt.HttpResponse:
        legacy_calls.append(path)
        return rt.HttpResponse(status=200, headers={}, body=json.dumps({"sha": SHA}).encode("utf-8"))

    legacy_service = rt.RepositoryTruthService([REPOSITORY], transport=legacy_transport)
    legacy_result = legacy_service.repository_ref_truth(REPOSITORY, "master")
    assert legacy_result.resolved_sha == SHA
    assert legacy_calls == [f"/repos/{REPOSITORY}/commits/master"]
