from __future__ import annotations

import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from app.modules.agents.hermes.dev_read_tool import dispatch_dev_read_tool
from app.modules.agents.hermes.supervisor import StructuredToolCall
from app.modules.coding import relay_monitor
from tests.test_hermes_dev_read_341 import _SESSION

STATUS = (
    "# Spec Registry\n\n## Registry\n\n"
    "| Spec | Status | Implementation PR | Name | Depends on | Description |\n"
    "| --- | --- | --- | --- | --- | --- |\n"
    "| 501 | merged | [#21](https://github.com/o/r/pull/21) | STRUCTURAL-SCREENING-1 | — | d |\n"
    "| 502 | merged | [#22](https://github.com/o/r/pull/22) | MESH-REPORT-1 | — | d |\n"
    "| 503 | merged | [#23](https://github.com/o/r/pull/23) | SOLVER-SETTINGS-1 | — | d |\n"
)


def _git(repo: Path, when: str, *args: str) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_DATE": when,
        "GIT_COMMITTER_DATE": when,
        "GIT_AUTHOR_NAME": "Tester",
        "GIT_COMMITTER_NAME": "Tester",
        "GIT_AUTHOR_EMAIL": "tester@example.invalid",
        "GIT_COMMITTER_EMAIL": "tester@example.invalid",
    }
    subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True)


def test_recent_work_lists_merge_and_squash_prs_newest_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    (repo / "docs" / "specs").mkdir(parents=True)
    (repo / "docs" / "specs" / "STATUS.md").write_text(STATUS, encoding="utf-8")
    _git(repo, "2026-01-01T00:00:00+00:00", "init", "-q", "-b", "main")
    _git(repo, "2026-01-01T00:00:00+00:00", "add", ".")
    _git(repo, "2026-01-01T00:00:00+00:00", "commit", "-q", "-m", "seed")

    # Oldest: a real merge commit from a spec branch.
    _git(repo, "2026-01-02T00:00:00+00:00", "checkout", "-q", "-b", "impl/501-structural-screening")
    (repo / "a.txt").write_text("a", encoding="utf-8")
    _git(repo, "2026-01-02T00:00:00+00:00", "add", "a.txt")
    _git(repo, "2026-01-02T00:00:00+00:00", "commit", "-q", "-m", "work")
    _git(repo, "2026-01-03T00:00:00+00:00", "checkout", "-q", "main")
    _git(
        repo,
        "2026-01-03T00:00:00+00:00",
        "merge",
        "-q",
        "--no-ff",
        "impl/501-structural-screening",
        "-m",
        "Merge pull request #21 from owner/impl/501-structural-screening",
    )

    # Newer: squash commits straight onto main.
    for day, subject, name in (
        (4, "feat(502): mesh report engine (#22)", "b.txt"),
        (5, "feat(503): solver settings editor (#23)", "c.txt"),
    ):
        when = f"2026-01-0{day}T00:00:00+00:00"
        (repo / name).write_text(name, encoding="utf-8")
        _git(repo, when, "add", name)
        _git(repo, when, "commit", "-q", "-m", subject)

    monkeypatch.setattr(relay_monitor, "relay_repo", lambda: repo)
    now = datetime.now(UTC)
    call = StructuredToolCall(
        call_id=str(uuid4()),
        capability_id="jarvis.dev_read",
        grant_id="grant-dev-read",
        correlation_id="corr-1",
        session_ref=_SESSION,
        arguments={"op": "recent_work", "limit": 10},
        requested_at=now,
        deadline_at=now + timedelta(seconds=60),
    )
    res, _ = dispatch_dev_read_tool(call, "workspace-test", "err")
    assert res is not None

    summary = [
        (it["pr_number"], [(s["spec_id"], s["name"]) for s in it["specs"]]) for it in res["items"]
    ]
    assert summary == [
        (23, [("503", "SOLVER-SETTINGS-1")]),
        (22, [("502", "MESH-REPORT-1")]),
        (21, [("501", "STRUCTURAL-SCREENING-1")]),
    ]


@pytest.mark.parametrize(
    ("subject", "specs"),
    [
        ("feat(502): mesh report engine (#22)", ["502"]),
        ("docs(501): reconcile spec 499 merged (#640)", ["501", "499"]),
        ("fix(relay): a running job never suspends a roadmap cycle (#644)", []),
        ("chore: bump (#7)", []),
        ("fix(502,503): shared fix (#8)", ["502", "503"]),
        ("fix(pr-640): follow-up (#9)", []),
        ("fix(v1.2.300): pin (#10)", []),
    ],
)
def test_squash_subject_spec_ids_come_from_scope_then_spec_phrase(subject: str, specs: list[str]) -> None:
    from app.modules.coding import control_room

    assert control_room.parse_merge_subject(subject)["spec_ids"] == specs
