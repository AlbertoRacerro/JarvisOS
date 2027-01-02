"""Offline unit & integration tests for spec 525 slice 2 (backend trust boundary, intake, policy)."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException, Request, Response
from pydantic import ValidationError

from app.core.database import initialize_database, open_sqlite_connection
from app.core.schema import CURRENT_SCHEMA_MIGRATION_ID, SCHEMA_AI_THREAD_DIRECTIVE_PROVENANCE_MIGRATION_ID
from app.main import create_app
from app.modules.agents.hermes import broker_mcp, dev_read_tool
from app.modules.agents.hermes.ip_boundary import is_local_route, is_real_local_route, is_synthetic_route
from app.modules.agents.hermes.queue_tool import dispatch_queue_act_tool, dispatch_queue_read_tool
from app.modules.ai.agent_contracts import CapabilityGrantRef, CapabilityScope, StructuredToolCall
from app.modules.ai.composer_session import (
    COMPOSER_BOOTSTRAP_HEADER,
    COMPOSER_SESSION_COOKIE,
    COMPOSER_TOKEN_HEADER,
    ORIGIN_DIRECT_HUMAN_COMPOSER,
    ORIGIN_DOCUMENT_ONLY,
    ORIGIN_SYNTHETIC,
    ORIGIN_UNVERIFIED_HTTP,
    verify_composer_request,
)
from app.modules.ai.models import AISettingsUpdate
from app.modules.ai.routes import read_composer_session
from app.modules.ai.settings import ensure_ai_settings, update_ai_settings
from app.modules.ai.thread_models import AIConversationOptions, AIThreadCreate, AIThreadNote, AIThreadSubmit
from app.modules.ai.thread_routes import add_note_to_running_turn, submit_ai_thread_interaction
from app.modules.ai.thread_service import AIThreadError, create_thread, submit_interaction
from app.modules.coding import commitments_view, relay_monitor
from app.modules.workspace_actions import queue_actions
from app.modules.workspace_actions import service as wa_service
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest
from app.modules.workspace_actions.routes import operate
from tests.queue_support import seed_interaction as _seed_interaction

NOW = "2027-01-01T06:00:00Z"
BOOTSTRAP_TOKEN = "bootstrap-token-for-slice2-tests-1234567890"


def _request(app: Any, *, headers: dict[str, str] | None = None, cookies: dict[str, str] | None = None) -> Request:
    values = dict(headers or {})
    if cookies:
        values["Cookie"] = "; ".join(f"{name}={value}" for name, value in cookies.items())
    return Request({"type": "http", "method": "GET", "path": "/", "headers": [
        (name.lower().encode(), value.encode()) for name, value in values.items()
    ], "app": app})


def _session_cookie(response: Response) -> str:
    parsed = SimpleCookie()
    parsed.load(response.headers["set-cookie"])
    return parsed[COMPOSER_SESSION_COOKIE].value


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    data_root = tmp_path / "data"
    control_dir = tmp_path / "control"
    data_root.mkdir(parents=True, exist_ok=True)
    control_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(data_root))
    monkeypatch.setenv("JARVIS_CONTROL_DIR", str(control_dir))
    monkeypatch.setenv("JARVISOS_LIVE_DIRECTIVES_ENABLED", "1")
    monkeypatch.setenv("JARVISOS_COMPOSER_BOOTSTRAP_TOKEN", BOOTSTRAP_TOKEN)
    from app.core.config import get_settings

    get_settings.cache_clear()
    initialize_database()
    ensure_ai_settings()
    update_ai_settings(AISettingsUpdate(provider_mode="local_llamacpp"))
    with open_sqlite_connection() as conn:
        conn.execute(
            "INSERT INTO workspaces (id, name, slug, description, created_at, updated_at) "
            "VALUES ('ws1', 'Workspace 1', 'ws1', 'Slice 2 test', ?, ?)",
            (NOW, NOW),
        )
        conn.commit()
    return data_root, control_dir


def _stub_run_ai_task(*_args: Any, **_kwargs: Any) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(
        ledger_id="job-stub",
        response=SimpleNamespace(text="ok"),
        output_text="ok",
        finish_reason="stop",
        provider_id="local_llamacpp",
        model_id="local-test",
        execution_class="local_compute",
        selected_route_class="local:llamacpp",
        route_class="local:llamacpp",
        usage_source="stub",
        input_tokens=1,
        output_tokens=1,
        cost_estimate_usd=0.0,
        latency_ms=1,
        flow_id=None,
        terminal_attempt_id=None,
        state="completed",
    )


def _read_origin_row(interaction_id: str) -> tuple[Any, ...]:
    with open_sqlite_connection(read_only=True) as conn:
        row = conn.execute(
            "SELECT origin_kind, verbatim_sha256, verbatim_bytes, user_text "
            "FROM ai_thread_interactions WHERE id = ?",
            (interaction_id,),
        ).fetchone()
    assert row is not None
    return tuple(row)


# --- 1. Composer session & HTTP trust boundary ------------------------------------------------------------------------


def test_migration_0054_is_current() -> None:
    assert SCHEMA_AI_THREAD_DIRECTIVE_PROVENANCE_MIGRATION_ID == "0054_ai_thread_directive_provenance"
    assert CURRENT_SCHEMA_MIGRATION_ID == "0054_ai_thread_directive_provenance"


def test_composer_session_cookie_and_cross_site_rejection(isolated_env: tuple[Path, Path]) -> None:
    app = create_app()
    assert "JARVISOS_COMPOSER_BOOTSTRAP_TOKEN" not in os.environ
    assert isinstance(app.state.composer_token_secret, bytes)
    assert len(app.state.composer_token_secret) >= 32
    with pytest.raises(HTTPException) as missing:
        read_composer_session(_request(app), Response())
    assert missing.value.status_code == 403
    assert missing.value.detail["code"] == "composer_bootstrap_required"
    with pytest.raises(HTTPException) as invalid:
        read_composer_session(_request(app, headers={COMPOSER_BOOTSTRAP_HEADER: "wrong"}), Response())
    assert invalid.value.status_code == 403
    with pytest.raises(HTTPException) as non_ascii:
        read_composer_session(_request(app, headers={COMPOSER_BOOTSTRAP_HEADER: "é"}), Response())
    assert non_ascii.value.status_code == 403
    response = Response()
    body = read_composer_session(_request(app, headers={COMPOSER_BOOTSTRAP_HEADER: BOOTSTRAP_TOKEN}), response)
    assert body.header_name == COMPOSER_TOKEN_HEADER
    assert body.token
    assert response.headers.get("cache-control") == "no-store"
    set_cookie = response.headers.get("set-cookie", "").lower()
    assert COMPOSER_SESSION_COOKIE in set_cookie
    assert "httponly" in set_cookie
    assert "samesite=strict" in set_cookie
    cookie = _session_cookie(response)
    assert cookie and "." in cookie
    resumed = read_composer_session(_request(app, cookies={COMPOSER_SESSION_COOKIE: cookie}), Response())
    assert resumed.token == body.token
    forged_cookie = cookie[:-1] + ("0" if cookie[-1] != "0" else "1")
    with pytest.raises(HTTPException) as forged:
        read_composer_session(_request(app, cookies={COMPOSER_SESSION_COOKIE: forged_cookie}), Response())
    assert forged.value.status_code == 403
    assert forged.value.detail["code"] == "composer_bootstrap_required"
    assert not verify_composer_request(_request(
        app, headers={COMPOSER_TOKEN_HEADER: "é"}, cookies={COMPOSER_SESSION_COOKIE: cookie},
    ))
    assert not verify_composer_request(_request(
        app, headers={COMPOSER_TOKEN_HEADER: body.token}, cookies={COMPOSER_SESSION_COOKIE: cookie + "é"},
    ))
    with pytest.raises(HTTPException) as cross:
        read_composer_session(_request(app, headers={"Sec-Fetch-Site": "cross-site"},
                                       cookies={COMPOSER_SESSION_COOKIE: cookie}), Response())
    assert cross.value.status_code == 403
    with pytest.raises(HTTPException) as bad_origin:
        read_composer_session(_request(app, headers={"Origin": "https://evil.example"},
                                       cookies={COMPOSER_SESSION_COOKIE: cookie}), Response())
    assert bad_origin.value.status_code == 403


def test_composer_bootstrap_missing_or_short_fails_closed(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JARVISOS_COMPOSER_BOOTSTRAP_TOKEN", "short")
    app = create_app()
    assert app.state.composer_bootstrap_token is None
    with pytest.raises(HTTPException) as denied:
        read_composer_session(_request(app, headers={COMPOSER_BOOTSTRAP_HEADER: "short"}), Response())
    assert denied.value.status_code == 403
    assert denied.value.detail["code"] == "composer_bootstrap_required"


def test_restart_between_session_and_chat_reports_unverified(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.modules.ai.thread_service.run_ai_task", _stub_run_ai_task)
    monkeypatch.setattr(
        "app.modules.ai.thread_routes.read_conversation_options",
        lambda request: AIConversationOptions(routes=[], availability="unavailable"),
    )
    app = create_app()
    thread = create_thread(AIThreadCreate(workspace_id="ws1", title="Chat"))
    pairing = Response()
    session = read_composer_session(_request(app, headers={COMPOSER_BOOTSTRAP_HEADER: BOOTSTRAP_TOKEN}), pairing)
    request = _request(
        app, headers={COMPOSER_TOKEN_HEADER: session.token},
        cookies={COMPOSER_SESSION_COOKIE: _session_cookie(pairing)},
    )
    assert verify_composer_request(request)
    app.state.composer_token_secret = b"r" * 32
    response = Response()
    result = submit_ai_thread_interaction(
        thread.id, AIThreadSubmit(request_id="restart", prompt="Hello", route_class="local:llamacpp"),
        "ws1", request, response,
    )
    assert response.headers["X-Jarvis-Composer-Verified"] == "false"
    assert _read_origin_row(result.interaction.id)[0] == ORIGIN_UNVERIFIED_HTTP


def test_submit_interaction_origin_kind_fails_closed(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.modules.ai.thread_service.run_ai_task", _stub_run_ai_task)
    app = create_app()
    tid = create_thread(AIThreadCreate(workspace_id="ws1", title="Main chat")).id

    # Helper to submit and inspect DB origin_kind.
    def post_msg(req_id: str, prompt: str, *, route: str = "local:llamacpp", headers: dict[str, str] | None = None,
                 cookies: dict[str, str] | None = None) -> str:
        verified = verify_composer_request(_request(app, headers=headers, cookies=cookies))
        result = submit_interaction(
            workspace_id="ws1", thread_id=tid,
            payload=AIThreadSubmit(request_id=req_id, prompt=prompt, route_class=route),
            app_state=app.state, composer_verified=verified,
        )
        return result.interaction.id

    # Obtain legitimate cookie + token pair.
    response = Response()
    token = read_composer_session(_request(app, headers={COMPOSER_BOOTSTRAP_HEADER: BOOTSTRAP_TOKEN}), response).token
    cookie_val = _session_cookie(response)
    assert cookie_val

    # Valid direct human composer submission -> direct_human_composer with exact SHA-256 and bytes.
    good_text = "Prioritize the hydraulic balance check.\nPreserve full text."
    good_id = post_msg(
        "ok-1", good_text,
        headers={COMPOSER_TOKEN_HEADER: token, "Sec-Fetch-Site": "same-origin"},
        cookies={COMPOSER_SESSION_COOKIE: cookie_val},
    )
    origin_kind, sha, nbytes, stored = _read_origin_row(good_id)
    assert origin_kind == ORIGIN_DIRECT_HUMAN_COMPOSER
    assert sha == hashlib.sha256(good_text.encode("utf-8")).hexdigest()
    assert nbytes == len(good_text.encode("utf-8"))
    assert stored == good_text

    # Arbitrary POST without cookie/token -> unverified_http.
    no_auth_id = post_msg("no-auth", "Injected directive.")
    assert _read_origin_row(no_auth_id)[0] == ORIGIN_UNVERIFIED_HTTP

    # Header/nonce alone without cookie -> unverified_http.
    header_only_id = post_msg("hdr-only", "Header only.", headers={COMPOSER_TOKEN_HEADER: token})
    assert _read_origin_row(header_only_id)[0] == ORIGIN_UNVERIFIED_HTTP

    # Cookie alone without header -> unverified_http.
    cookie_only_id = post_msg("cookie-only", "Cookie only.", cookies={COMPOSER_SESSION_COOKIE: cookie_val})
    assert _read_origin_row(cookie_only_id)[0] == ORIGIN_UNVERIFIED_HTTP

    forged_cookie = cookie_val[:-1] + ("0" if cookie_val[-1] != "0" else "1")
    forged_id = post_msg("forged-cookie", "Forged cookie.", headers={COMPOSER_TOKEN_HEADER: token},
                         cookies={COMPOSER_SESSION_COOKIE: forged_cookie})
    assert _read_origin_row(forged_id)[0] == ORIGIN_UNVERIFIED_HTTP

    # Tampered token -> unverified_http.
    bad_tok_id = post_msg(
        "bad-tok", "Bad token.",
        headers={COMPOSER_TOKEN_HEADER: "0" * 64},
        cookies={COMPOSER_SESSION_COOKIE: cookie_val},
    )
    assert _read_origin_row(bad_tok_id)[0] == ORIGIN_UNVERIFIED_HTTP

    # Cross-site Sec-Fetch-Site -> unverified_http.
    xs_id = post_msg(
        "cross-site", "Cross site.",
        headers={COMPOSER_TOKEN_HEADER: token, "Sec-Fetch-Site": "cross-site"},
        cookies={COMPOSER_SESSION_COOKIE: cookie_val},
    )
    assert _read_origin_row(xs_id)[0] == ORIGIN_UNVERIFIED_HTTP

    # route_class == local:fake -> synthetic.
    fake_id = post_msg(
        "fake-route", "Fake route.", route="local:fake",
        headers={COMPOSER_TOKEN_HEADER: token},
        cookies={COMPOSER_SESSION_COOKIE: cookie_val},
    )
    assert _read_origin_row(fake_id)[0] == ORIGIN_SYNTHETIC

    # provider_mode == fake -> synthetic.
    update_ai_settings(AISettingsUpdate(provider_mode="fake"))
    fake_mode_id = post_msg(
        "fake-mode", "Fake mode.",
        headers={COMPOSER_TOKEN_HEADER: token},
        cookies={COMPOSER_SESSION_COOKIE: cookie_val},
    )
    assert _read_origin_row(fake_mode_id)[0] == ORIGIN_SYNTHETIC
    update_ai_settings(AISettingsUpdate(provider_mode="local_llamacpp"))

    # JARVISOS_LIVE_DIRECTIVES_ENABLED unset -> unverified_http.
    monkeypatch.delenv("JARVISOS_LIVE_DIRECTIVES_ENABLED", raising=False)
    disabled_id = post_msg(
        "disabled-env", "Disabled env.",
        headers={COMPOSER_TOKEN_HEADER: token},
        cookies={COMPOSER_SESSION_COOKIE: cookie_val},
    )
    assert _read_origin_row(disabled_id)[0] == ORIGIN_UNVERIFIED_HTTP
    monkeypatch.setenv("JARVISOS_LIVE_DIRECTIVES_ENABLED", "1")

    # Document-only prompt on non-hermes route is rejected (422) without reserving a row.
    monkeypatch.setenv("JARVISOS_DOCUMENT_ROOTS", json.dumps({"work": str(isolated_env[0])}))
    with pytest.raises(AIThreadError):
        post_msg("doc-non-hermes", "Quali direttive restano aperte?", headers={COMPOSER_TOKEN_HEADER: token},
                 cookies={COMPOSER_SESSION_COOKIE: cookie_val})

    # Document-only prompt on hermes:agent is reserved with origin_kind == document_only.
    def _stub_hermes(**kwargs: Any) -> Any:
        from app.modules.ai.thread_models import AIThreadSubmitRead
        from app.modules.ai.thread_service import _read_interaction

        return AIThreadSubmitRead(
            interaction=_read_interaction(
                workspace_id=kwargs["workspace_id"],
                thread_id=kwargs["thread_id"],
                interaction_id=kwargs["interaction_id"],
            )
        )

    monkeypatch.setattr("app.modules.ai.thread_service._submit_hermes_interaction", _stub_hermes)
    doc_id = post_msg(
        "doc-turn", "Quali direttive restano aperte?", route="hermes:agent",
        headers={COMPOSER_TOKEN_HEADER: token},
        cookies={COMPOSER_SESSION_COOKIE: cookie_val},
    )
    assert _read_origin_row(doc_id)[0] == ORIGIN_DOCUMENT_ONLY

    # add_note_to_running_turn never writes ai_thread_interactions.
    with open_sqlite_connection(read_only=True) as conn:
        before_count = conn.execute("SELECT COUNT(*) FROM ai_thread_interactions").fetchone()[0]
    note = add_note_to_running_turn(tid, AIThreadNote(text="Running note"), _request(app))
    assert "accepted" in note
    with open_sqlite_connection(read_only=True) as conn:
        after_count = conn.execute("SELECT COUNT(*) FROM ai_thread_interactions").fetchone()[0]
    assert after_count == before_count


# --- 2. ip_boundary fake route separation & fail-closed control dir ---------------------------------------------------


def test_ip_boundary_separates_fake_routes(isolated_env: tuple[Path, Path]) -> None:
    now = datetime.now(UTC)
    fake_grant = CapabilityGrantRef(
        grant_id="g-fake", capability_id="jarvis.queue_act", issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id="ws1"),
        constraints={"route_class": "fake", "is_local": True},
        issued_at=now, expires_at=now + timedelta(minutes=5),
    )
    local_fake_grant = fake_grant.model_copy(
        update={"grant_id": "g-lfake", "constraints": {"route_class": "local:fake", "is_local": True}}
    )
    real_local_grant = fake_grant.model_copy(
        update={"grant_id": "g-real", "constraints": {"route_class": "local:llamacpp", "is_local": True}}
    )

    assert is_synthetic_route(grant=fake_grant) is True
    assert is_synthetic_route(grant=local_fake_grant) is True
    assert is_synthetic_route(route_class="local:fake") is True
    assert is_synthetic_route(route_class="fake") is True
    assert is_real_local_route(grant=fake_grant) is False
    assert is_real_local_route(grant=local_fake_grant) is False
    assert is_real_local_route(grant=real_local_grant) is True
    assert is_local_route(grant=fake_grant, allow_synthetic=False) is False
    assert is_local_route(grant=fake_grant, allow_synthetic=True) is True  # backward compat

    call = StructuredToolCall(
        call_id="c-fake", capability_id="jarvis.queue_act", grant_id="g-fake",
        correlation_id="corr-f", requested_at=now, deadline_at=now + timedelta(minutes=1),
        arguments={"actions": [{"op": "directive_record"}]},
    )
    assert dispatch_queue_act_tool(call, "ws1", "err", interaction_id="i1") == (None, "capability_denied")
    assert dispatch_queue_act_tool(call, "ws1", "err", grant=fake_grant, interaction_id="i1") == (None, "capability_denied")
    assert dispatch_queue_act_tool(call, "ws1", "err", grant=local_fake_grant, interaction_id="i1") == (None, "capability_denied")


def test_unset_control_dir_and_disabled_env_fail_closed(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_interaction(thread_id="th-fc", interaction_id="int-fc", request_id="r-fc")
    monkeypatch.delenv("JARVIS_CONTROL_DIR", raising=False)

    # Read projections return unavailable/empty instead of touching Path.home().
    assert commitments_view.local_counts() == {"available": False}
    assert commitments_view.projection()["available"] is False

    now = datetime.now(UTC)
    read_grant = CapabilityGrantRef(
        grant_id="g-r", capability_id="jarvis.queue_read", issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id="ws1"),
        constraints={"route_class": "local:llamacpp", "is_local": True},
        issued_at=now, expires_at=now + timedelta(minutes=5),
    )
    read_call = StructuredToolCall(
        call_id="c-r", capability_id="jarvis.queue_read", grant_id="g-r",
        correlation_id="corr-r", requested_at=now, deadline_at=now + timedelta(minutes=1),
        arguments={},
    )
    res, _ = dispatch_queue_read_tool(read_call, "ws1", "err", grant=read_grant)
    assert res is not None and res["available"] is False and res["reason_code"] == "control_dir_unconfigured"

    # Write path refuses when JARVIS_CONTROL_DIR is unset.
    origin = ActionOrigin(kind="local", thread_id="th-fc", interaction_id="int-fc", model="local-agent")
    req = ActionRequest.model_validate({"surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}]})
    out = wa_service.submit("ws1", req, origin)
    assert out.state == "refused" and out.reason_code == "control_dir_unconfigured"

    # Write path also refuses when JARVISOS_LIVE_DIRECTIVES_ENABLED != "1".
    monkeypatch.setenv("JARVIS_CONTROL_DIR", str(isolated_env[1]))
    monkeypatch.delenv("JARVISOS_LIVE_DIRECTIVES_ENABLED", raising=False)
    out2 = wa_service.submit("ws1", req, origin)
    assert out2.state == "refused" and out2.reason_code == "live_directives_disabled"


# --- 3. Unified directive intake, strict schema, secrets, idempotency, crash recovery & undo --------------------------


def test_directive_record_rejects_model_authority_fields() -> None:
    for forbidden in ("source", "issuer", "consent", "maintainer_verbatim", "author"):
        with pytest.raises(ValidationError):
            ActionRequest.model_validate({
                "surface": "queue",
                "base_revision": "current",
                "actions": [{"op": "directive_record", forbidden: "spoofed"}],
            })


def test_directive_record_verbatim_separation_receipt_idempotency_and_seam_fail_closed(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _data_root, control = isolated_env
    # Long verbatim > 200,000 chars preserves full bytes with zero truncation.
    long_body = ("Verify every CFD residual and keep full provenance. " * 4200).strip()
    assert len(long_body) > 200_000
    sha, nbytes = _seed_interaction(thread_id="th-dir", interaction_id="int-dir-1", request_id="r1", user_text=long_body)
    origin = ActionOrigin(kind="local", thread_id="th-dir", interaction_id="int-dir-1", model="local-agent")

    monkeypatch.setattr(relay_monitor, "recent_snapshot", lambda: {"state": "paused", "reason": "cycle_pause"})

    req = ActionRequest.model_validate({
        "surface": "queue",
        "base_revision": "current",
        "actions": [{"op": "directive_record"}],
    })
    out = wa_service.submit("ws1", req, origin)
    assert out.state == "applied"
    assert out.tier == "immediate"
    assert out.undo_available is True
    receipt = out.receipt
    assert receipt is not None
    assert receipt["authorizes_operations"] is False
    assert receipt["grants_permissions"] == []
    assert receipt["advisory_is_authoritative"] is False
    assert receipt["maintainer_verbatim"] == long_body
    assert receipt["verbatim_sha256"] == sha
    assert receipt["verbatim_bytes"] == nbytes
    assert receipt["assistant_advisory"] is None
    assert receipt["intake_committed"] is True

    # Directive file keeps exact verbatim header and bytes.
    raw_file = Path(receipt["directive_path"]).read_bytes()
    assert raw_file == b"## maintainer_verbatim\n" + long_body.encode("utf-8")
    assert receipt["directive_sha256"] == hashlib.sha256(raw_file).hexdigest()

    # Slice 1 record_directive persists interaction_id/verbatim_sha256/verbatim_bytes,
    # so directive_provenance verifies against read-only SQLite and touches the wake doorbell.
    assert receipt["provenance_status"] == "local-chat-verified (int-dir-1)"
    assert receipt["wake_outcome"] == "doorbell_touched"
    assert (control / "continuity" / "wake-doorbell.json").is_file()

    # Identical retry returns the original directive ID with zero duplicate ledger entries.
    replay = wa_service.submit("ws1", req, origin)
    assert replay.action_id == out.action_id
    assert replay.receipt and replay.receipt["directive_id"] == receipt["directive_id"]
    ledger_lines = (control / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
    assert sum(1 for ln in ledger_lines if json.loads(ln).get("kind") == "directive") == 1

    # Conflicting replay fails closed.
    conflict_req = ActionRequest.model_validate({
        "surface": "queue",
        "base_revision": "current",
        "actions": [{"op": "directive_record", "assistant_advisory": "Different advisory"}],
    })
    conflict = wa_service.submit("ws1", conflict_req, origin)
    assert conflict.state == "refused" and conflict.reason_code == "idempotency_conflict"

    # With assistant_advisory present: file preserves byte-exact separation, and Slice 1
    # commitments._load_ledger_directive strips assistant_advisory so intake commits ONLY
    # the authoritative maintainer_verbatim text without turning model prose into an obligation.
    adv_text = "Keep the mesh report concise."
    adv_advisory = "Model note: non-authoritative summary."
    _seed_interaction(thread_id="th-dir", interaction_id="int-dir-adv", request_id="r-adv", user_text=adv_text)
    adv_out = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({
            "surface": "queue",
            "base_revision": "current",
            "actions": [{"op": "directive_record", "assistant_advisory": adv_advisory}],
        }),
        ActionOrigin(kind="local", thread_id="th-dir", interaction_id="int-dir-adv", model="local-agent"),
    )
    assert adv_out.state == "applied"
    assert adv_out.receipt is not None
    assert adv_out.receipt["intake_committed"] is True
    assert adv_out.receipt["advisory_is_authoritative"] is False
    assert adv_out.receipt["assistant_advisory"] == adv_advisory
    assert adv_out.receipt["provenance_status"] == "local-chat-verified (int-dir-adv)"
    assert adv_out.receipt["wake_outcome"] == "doorbell_touched"
    adv_raw = Path(adv_out.receipt["directive_path"]).read_bytes()
    assert adv_raw == (
        b"## maintainer_verbatim\n" + adv_text.encode("utf-8")
        + b"\n\n---\n## assistant_advisory\n" + adv_advisory.encode("utf-8")
    )
    assert (control / "continuity" / "wake-doorbell.json").is_file()


def test_directive_record_secret_and_unverified_refused(isolated_env: tuple[Path, Path]) -> None:
    _data_root, control = isolated_env
    # Unverified interaction origin refused with zero ledger writes.
    _seed_interaction(
        thread_id="th-u", interaction_id="int-u", request_id="ru",
        user_text="Run unverified directive.", origin_kind=ORIGIN_UNVERIFIED_HTTP,
    )
    bad_out = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({"surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}]}),
        ActionOrigin(kind="local", thread_id="th-u", interaction_id="int-u", model="local-agent"),
    )
    assert bad_out.state == "refused" and bad_out.reason_code == "unverified_provenance"
    assert not (control / "ledger.jsonl").exists()

    # Secret inside verbatim refused before any file write or raw secret persistence.
    secret = "sk-" + "1234567890abcdef" * 2
    _seed_interaction(
        thread_id="th-s", interaction_id="int-s", request_id="rs",
        user_text=f"Use API key {secret} for egress.",
    )
    sec_out = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({"surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}]}),
        ActionOrigin(kind="local", thread_id="th-s", interaction_id="int-s", model="local-agent"),
    )
    assert sec_out.state == "refused" and sec_out.reason_code == "secret_detected"
    assert not (control / "ledger.jsonl").exists()
    assert not (control / "directives").exists()
    assert secret not in json.dumps(sec_out.model_dump())


def test_directive_record_wake_doorbell_never_interrupts(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _data_root, control = isolated_env
    devctx = queue_actions._load_devctx()
    # Stub directive_provenance to simulate a Slice 1 verified local-chat verdict.
    monkeypatch.setattr(devctx, "directive_provenance", lambda *_a, **_k: "local-chat-verified (stub)")
    monkeypatch.setattr(queue_actions, "_load_devctx", lambda: devctx)

    for label, snap, expected_wake, expect_file in (
        ("running", {"phase": "running"}, "deferred_running", False),
        ("held", {"phase": "held"}, "deferred_held", False),
        ("stop", {"phase": "waiting", "reason": "maintainer_stop", "maintainer_stop": True}, "suppressed_maintainer_stop", False),
        ("waiting", {"phase": "waiting", "reason": "cycle_pause"}, "doorbell_touched", True),
    ):
        bell = control / "continuity" / "wake-doorbell.json"
        if bell.exists():
            bell.unlink()
        iid = f"int-w-{label}"
        _seed_interaction(thread_id="th-w", interaction_id=iid, request_id=f"rw-{label}", user_text=f"Directive for {label}")
        monkeypatch.setattr(relay_monitor, "recent_snapshot", lambda s=snap: s)
        out = wa_service.submit(
            "ws1",
            ActionRequest.model_validate({"surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}]}),
            ActionOrigin(kind="local", thread_id="th-w", interaction_id=iid, model="local-agent"),
        )
        assert out.state == "applied" and out.receipt is not None
        assert out.receipt["wake_outcome"] == expected_wake
        assert bell.exists() is expect_file


def test_directive_record_crash_recovery_reconciles_pending_row(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _data_root, control = isolated_env
    _seed_interaction(thread_id="th-cr", interaction_id="int-cr", request_id="rcr", user_text="Recover across crash cleanly.")
    devctx = queue_actions._load_devctx()
    orig_record = devctx.record_directive
    calls = {"count": 0}

    def flaky_record(*args: Any, **kwargs: Any) -> Any:
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("simulated crash before ledger append")
        return orig_record(*args, **kwargs)

    monkeypatch.setattr(devctx, "record_directive", flaky_record)
    monkeypatch.setattr(queue_actions, "_load_devctx", lambda: devctx)

    req = ActionRequest.model_validate({"surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}]})
    origin = ActionOrigin(kind="local", thread_id="th-cr", interaction_id="int-cr", model="local-agent")
    with pytest.raises(RuntimeError, match="simulated crash"):
        wa_service.submit("ws1", req, origin)

    # Row stays pending_directive in SQLite; reconcile completes it cleanly with zero duplicates.
    with open_sqlite_connection(read_only=True) as conn:
        state_row = conn.execute("SELECT state FROM workspace_actions WHERE interaction_id='int-cr'").fetchone()
    assert state_row is not None and state_row[0] == "pending_directive"

    reconciled = queue_actions.reconcile_pending_directives("ws1")
    assert len(reconciled) == 1
    out = wa_service.get("ws1", reconciled[0])
    assert out.state == "applied" and out.receipt and out.receipt["intake_committed"] is True
    # Retrying submit returns the reconciled outcome without duplicating ledger entries.
    again = wa_service.submit("ws1", req, origin)
    assert again.action_id == out.action_id
    directives = [ln for ln in (control / "ledger.jsonl").read_text(encoding="utf-8").splitlines() if json.loads(ln)["kind"] == "directive"]
    assert len(directives) == 1


def test_directive_rejects_unproven_model_obligation_and_preflight_failure(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    _data_root, control = isolated_env
    _seed_interaction(thread_id="th-trust", interaction_id="int-trust", user_text="Inspect the pump seal.")
    origin = ActionOrigin(kind="local", thread_id="th-trust", interaction_id="int-trust", model="local-agent")
    request = ActionRequest.model_validate({
        "surface": "queue", "base_revision": "current", "actions": [{
            "op": "directive_record", "intake_entries": [{
                "point": "1", "link": "new",
                "requirement": {"kind": "task", "text": "Replace the pump seal.", "lane": "S"},
            }],
        }],
    })
    rejected = wa_service.submit("ws1", request, origin)
    assert rejected.reason_code == "intake_authority_rejected"
    assert not (control / "ledger.jsonl").exists()

    _seed_interaction(thread_id="th-trust", interaction_id="int-trust-2", request_id="req-trust-2",
                      user_text="Inspect the pump housing.")
    devctx = queue_actions._load_devctx()
    monkeypatch.setattr(devctx, "_verify_local_chat_provenance", lambda *_a: "unverified (test)")
    monkeypatch.setattr(queue_actions, "_load_devctx", lambda: devctx)
    clean = ActionRequest.model_validate({
        "surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}],
    })
    refused = wa_service.submit("ws1", clean, origin.model_copy(update={"interaction_id": "int-trust-2"}))
    assert refused.reason_code == "unverified_provenance"
    assert not (control / "ledger.jsonl").exists()


def test_restart_after_committed_intake_preserves_undo(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    _data_root, control = isolated_env
    _seed_interaction(thread_id="th-intake", interaction_id="int-intake", user_text="Inspect the pump seal.")
    cm = queue_actions._load_commitments()
    original = cm.intake_directive
    once = {"crashed": False}

    def crash_after_intake(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        if not once["crashed"]:
            once["crashed"] = True
            raise RuntimeError("crash after intake commit")
        return result

    monkeypatch.setattr(cm, "intake_directive", crash_after_intake)
    monkeypatch.setattr(queue_actions, "_load_commitments", lambda: cm)
    request = ActionRequest.model_validate({
        "surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}],
    })
    origin = ActionOrigin(kind="local", thread_id="th-intake", interaction_id="int-intake", model="local-agent")
    with pytest.raises(RuntimeError, match="crash after intake"):
        wa_service.submit("ws1", request, origin)
    with open_sqlite_connection(read_only=True) as conn:
        row = conn.execute("SELECT undo_snapshot_json FROM workspace_actions WHERE interaction_id='int-intake'").fetchone()
    assert row is not None and json.loads(row[0])["stage"] == "intake_prepared"
    action_id = queue_actions.reconcile_pending_directives("ws1")[0]
    outcome = wa_service.get("ws1", action_id)
    assert outcome.state == "applied" and outcome.receipt["intake_committed"]
    assert queue_actions.reconcile_pending_directives("ws1") == []
    assert len(cm.load_state(control)[0]["intakes"]) == 1
    undone = wa_service.undo("ws1", action_id)
    assert undone.state == "undone"


def test_restart_during_undo_does_not_restore_twice(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    _data_root, control = isolated_env
    _seed_interaction(thread_id="th-undo-crash", interaction_id="int-undo-crash", user_text="Inspect the pump seal.")
    request = ActionRequest.model_validate({
        "surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}],
    })
    origin = ActionOrigin(kind="local", thread_id="th-undo-crash", interaction_id="int-undo-crash", model="local-agent")
    outcome = wa_service.submit("ws1", request, origin)
    cm = queue_actions._load_commitments()
    original = cm.restore_requirements

    def crash_after_restore(*args: Any, **kwargs: Any) -> Any:
        original(*args, **kwargs)
        raise RuntimeError("crash after restore commit")

    monkeypatch.setattr(cm, "restore_requirements", crash_after_restore)
    monkeypatch.setattr(queue_actions, "_load_commitments", lambda: cm)
    with pytest.raises(RuntimeError, match="crash after restore"):
        wa_service.undo("ws1", outcome.action_id)
    assert queue_actions.reconcile_pending_directives("ws1") == [outcome.action_id]
    assert wa_service.get("ws1", outcome.action_id).state == "undone"
    assert queue_actions.reconcile_pending_directives("ws1") == []
    events, _ = cm.read_events(control)
    assert len([e for e in events if e.get("op") == "restore_snapshot"
                and e.get("actor") == f"local-chat-undo:{outcome.action_id}"]) == 1


def test_restart_after_retraction_does_not_append_twice(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    _data_root, control = isolated_env
    _seed_interaction(thread_id="th-retraction", interaction_id="int-retraction",
                      user_text="Inspect the pump seal.")
    request = ActionRequest.model_validate({
        "surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}],
    })
    origin = ActionOrigin(kind="local", thread_id="th-retraction", interaction_id="int-retraction", model="local-agent")
    outcome = wa_service.submit("ws1", request, origin)
    devctx = queue_actions._load_devctx()
    original = devctx.retract_directive

    def crash_after_retraction(*args: Any, **kwargs: Any) -> Any:
        original(*args, **kwargs)
        raise RuntimeError("crash after retraction commit")

    monkeypatch.setattr(devctx, "retract_directive", crash_after_retraction)
    monkeypatch.setattr(queue_actions, "_load_devctx", lambda: devctx)
    with pytest.raises(RuntimeError, match="crash after retraction"):
        wa_service.undo("ws1", outcome.action_id)
    assert queue_actions.reconcile_pending_directives("ws1") == [outcome.action_id]
    assert wa_service.get("ws1", outcome.action_id).state == "undone"
    ledger = devctx.read_ledger(queue_actions._devctx_env(control))
    assert len([entry for entry in ledger if entry.get("kind") == "directive_retraction"
                and outcome.receipt["directive_id"] in (entry.get("supersedes") or [])]) == 1


def test_directive_record_undo_conflict_and_running_exposure(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _data_root, control = isolated_env
    cm = queue_actions._load_commitments()
    _seed_interaction(thread_id="th-un", interaction_id="int-un", request_id="run1", user_text="Track safe undo disclosure.")
    monkeypatch.setattr(relay_monitor, "recent_snapshot", lambda: {"phase": "running"})

    out = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({"surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}]}),
        ActionOrigin(kind="local", thread_id="th-un", interaction_id="int-un", model="local-agent"),
    )
    assert out.state == "applied" and out.receipt is not None
    did = out.receipt["directive_id"]
    state, _ = cm.load_state(control)
    created_id = next(rid for rid, r in state["requirements"].items() if did in (r.get("origins") or []))

    # Simulate a later edit to the same commitment -> undo must fail closed with undo_conflict.
    cm.set_queue_state(control, created_id, queue_state="paused", reason="Later edit")
    with pytest.raises(wa_service.ActionError) as exc_info:
        wa_service.undo("ws1", out.action_id)
    assert exc_info.value.code == "undo_conflict"
    assert cm.load_state(control)[0]["requirements"][created_id]["queue_state"] == "paused"

    # Fresh directive without later edits -> undo restores, appends retraction, discloses running exposure.
    _seed_interaction(thread_id="th-un", interaction_id="int-un2", request_id="run2", user_text="Second directive for clean undo.")
    out2 = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({"surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}]}),
        ActionOrigin(kind="local", thread_id="th-un", interaction_id="int-un2", model="local-agent"),
    )
    undone = wa_service.undo("ws1", out2.action_id)
    assert undone.state == "undone" and undone.receipt is not None
    assert undone.receipt["undo_status"] == "undone"
    assert undone.receipt["exposed_to_running_turn"] is True
    assert undone.receipt["retraction_id"]
    entries = [json.loads(ln) for ln in (control / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(e["kind"] == "directive_retraction" and out2.receipt["directive_id"] in e["supersedes"] for e in entries)
    assert not any(r["kind"] == "rule" and "Archivio" in r["text"] for r in cm.load_state(control)[0]["requirements"].values())


def test_lifted_caps_and_continuation(isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    _data_root, control = isolated_env
    cm = queue_actions._load_commitments()
    for i in range(65):
        cm.add_requirement(control, kind="task", lane="B", text=f"Task {i:03d} " + ("x" * 450), origins=["test"])

    # AIThreadSubmit accepts > 200,000 chars.
    big = AIThreadSubmit(request_id="big-1", prompt="a" * 205_000)
    assert len(big.prompt) == 205_000

    # ActionRequest accepts > 40 actions, > 400 char text, > 4,000 char reason, > 8 specs.
    many_adds = [
        {"op": "queue_add", "text": "t" * 500, "done_criterion": "d" * 400, "specs": [f"s{j}" for j in range(12)]}
        for _ in range(42)
    ]
    req = ActionRequest.model_validate({"surface": "queue", "base_revision": "current", "rationale": "r" * 4500, "actions": many_adds})
    assert len(req.actions) == 42

    # queue_read supports limit > 60 and offset continuation.
    now = datetime.now(UTC)
    grant = CapabilityGrantRef(
        grant_id="g-qr", capability_id="jarvis.queue_read", issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id="ws1"),
        constraints={"route_class": "local:llamacpp", "is_local": True},
        issued_at=now, expires_at=now + timedelta(minutes=5),
    )
    page1, _ = dispatch_queue_read_tool(
        StructuredToolCall(
            call_id="c-p1", capability_id="jarvis.queue_read", grant_id="g-qr",
            correlation_id="cp1", requested_at=now, deadline_at=now + timedelta(minutes=1),
            arguments={"limit": 30, "offset": 0},
        ),
        "ws1", "err", grant=grant,
    )
    assert page1 and len(page1["items"]) == 30 and page1["has_more"] is True and page1["next_offset"] == 30
    all_page, _ = dispatch_queue_read_tool(
        StructuredToolCall(
            call_id="c-all", capability_id="jarvis.queue_read", grant_id="g-qr",
            correlation_id="call", requested_at=now, deadline_at=now + timedelta(minutes=1),
            arguments={"limit": 100},
        ),
        "ws1", "err", grant=grant,
    )
    assert all_page and len(all_page["items"]) == 65 and all_page["has_more"] is False

    # dev_read directives supports offset continuation without truncation.
    monkeypatch.setattr(dev_read_tool, "_ledger_path", lambda _r: control / "ledger.jsonl")
    (control / "ledger.jsonl").write_text(
        "\n".join(json.dumps({"id": f"L{i}", "kind": "note", "ts": NOW, "text": "n" * 600}) for i in range(5)) + "\n",
        encoding="utf-8",
    )
    dres, _ = dev_read_tool.dispatch_dev_read_tool(
        StructuredToolCall(
            call_id="c-dr", capability_id="jarvis.dev_read", grant_id="g-qr",
            correlation_id="cdr", requested_at=now, deadline_at=now + timedelta(minutes=1),
            arguments={"op": "directives", "limit": 2, "offset": 1},
        ),
        "ws1", "err",
    )
    assert dres and dres["total"] == 5 and dres["has_more"] is True and dres["next_offset"] == 3
    assert "items" not in dres
    assert len(dres["notes"][0]["text"]) == 600

    # broker_mcp tool schemas omit old hard caps and include directive_record.
    act_schema = broker_mcp._QUEUE_ACT_TOOL["inputSchema"]
    assert "maxItems" not in act_schema["properties"]["actions"]
    ops = [item["properties"]["op"]["const"] for item in act_schema["properties"]["actions"]["items"]["oneOf"]]
    assert "directive_record" in ops
    assert "maximum" not in broker_mcp._QUEUE_READ_TOOL["inputSchema"]["properties"]["limit"]


def test_cross_directive_supersession_requires_confirmation(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _data_root, control = isolated_env
    cm = queue_actions._load_commitments()
    old_ev, _ = cm.add_requirement(control, kind="task", lane="B", text="Old task text", origins=["test"])
    _seed_interaction(thread_id="th-sup", interaction_id="int-sup", request_id="rsup", user_text="Replace old task with new task.")
    req = ActionRequest.model_validate({
        "surface": "queue",
        "base_revision": "current",
        "actions": [{
            "op": "directive_record",
            "intake_entries": [{
                "point": "1",
                "link": "replaces",
                "replaces": [old_ev["id"]],
                "reason": "Superseded by maintainer",
                "requirement": {"kind": "task", "text": "Replace old task with new task.", "lane": "B"},
            }],
        }],
    })
    out = wa_service.submit("ws1", req, ActionOrigin(kind="local", thread_id="th-sup", interaction_id="int-sup", model="local-agent"))
    assert out.state == "proposed" and out.tier == "confirm"
    assert cm.load_state(control)[0]["requirements"][old_ev["id"]]["status"] == "open"
    app = create_app()
    with pytest.raises(HTTPException) as denied:
        operate("ws1", out.action_id, "apply", _request(app))
    assert denied.value.status_code == 403
    assert denied.value.detail["code"] == "composer_session_required"
    assert cm.load_state(control)[0]["requirements"][old_ev["id"]]["status"] == "open"
    response = Response()
    token = read_composer_session(_request(app, headers={COMPOSER_BOOTSTRAP_HEADER: BOOTSTRAP_TOKEN}), response).token
    cookie = _session_cookie(response)
    applied = operate("ws1", out.action_id, "apply", _request(
        app, headers={COMPOSER_TOKEN_HEADER: token, "Sec-Fetch-Site": "same-origin"},
        cookies={COMPOSER_SESSION_COOKIE: cookie},
    ))
    assert applied.state == "applied"
    assert cm.load_state(control)[0]["requirements"][old_ev["id"]]["status"] == "superseded"

    with pytest.raises(HTTPException) as denied:
        operate("ws1", out.action_id, "undo", _request(app))
    assert denied.value.status_code == 403
    assert cm.load_state(control)[0]["requirements"][old_ev["id"]]["status"] == "superseded"

    with open_sqlite_connection() as conn:
        conn.execute("UPDATE workspace_actions SET surface='process' WHERE id=?", (out.action_id,))
        conn.commit()
    with pytest.raises(HTTPException) as mismatch:
        operate("ws1", out.action_id, "undo", _request(app))
    assert mismatch.value.detail["code"] == "action_identity_mismatch"

    # Confirm-tier actions on unrelated surfaces retain their existing apply policy.
    non_queue = out.model_copy(update={"action_id": "non-queue", "surface": "process", "state": "applied"})
    monkeypatch.setattr(wa_service, "get", lambda _workspace_id, _action_id: non_queue)
    monkeypatch.setattr(wa_service, "apply", lambda _workspace_id, _action_id: non_queue)
    unrelated = operate("ws1", "non-queue", "apply", _request(app))
    assert unrelated.state == "applied"


@pytest.mark.parametrize("operation", ["apply", "dismiss", "undo"])
def test_queue_session_required_for_immediate_actions(isolated_env, monkeypatch, operation):
    app = create_app()
    target = wa_service.ActionOutcome.model_construct(surface="queue", tier="immediate", state="applied")
    monkeypatch.setattr(wa_service, "get", lambda *_: target)
    calls = []
    monkeypatch.setattr(wa_service, operation, lambda *args: calls.append(args) or target)
    response = Response()
    token = read_composer_session(_request(app, headers={COMPOSER_BOOTSTRAP_HEADER: BOOTSTRAP_TOKEN}), response).token
    cookies = {COMPOSER_SESSION_COOKIE: _session_cookie(response)}
    headers = {COMPOSER_TOKEN_HEADER: token}
    for request in (_request(app, cookies=cookies), _request(app, headers=headers)):
        with pytest.raises(HTTPException) as denied:
            operate("ws1", "action", operation, request)
        assert denied.value.status_code == 403
    assert calls == []
    assert operate("ws1", "action", operation, _request(app, cookies=cookies, headers=headers)) is target
    assert calls == [("ws1", "action")]
    target.surface = "process"
    assert operate("ws1", "action", operation, _request(app)) is target


def test_unavailable_binding_and_fake_recovery_fail_closed(isolated_env, monkeypatch):
    from app.modules.ai.thread_service import _classify_interaction_origin

    monkeypatch.setattr("app.modules.ai.thread_service.resolve_binding", lambda _: (None, None))
    assert _classify_interaction_origin(
        composer_verified=True, thread_id="missing", prompt="Queue this",
        effective_route_class="local:unavailable", role_id=None, provider_mode="local_llamacpp",
    ) == ORIGIN_UNVERIFIED_HTTP
    update_ai_settings(AISettingsUpdate(provider_mode="fake"))
    monkeypatch.delenv("JARVIS_CONTROL_DIR")
    assert queue_actions.reconcile_pending_directives("ws1") == []


def test_dispatch_queue_act_accepts_real_local_grant_route_in_fake_provider_mode(
    isolated_env: tuple[Path, Path],
) -> None:
    from app.modules.ai.agent_contracts import AgentSessionRef

    update_ai_settings(AISettingsUpdate(provider_mode="fake"))
    _seed_interaction(
        thread_id="th-grant-route", interaction_id="int-grant-route", request_id="r-grant-route",
        user_text="Keep the local grant route on queue writes.",
    )
    _seed_interaction(
        thread_id="th-grant-route", interaction_id="int-grant-role", request_id="r-grant-role",
        user_text="Keep the explicit grant role on queue writes.",
    )
    now = datetime.now(UTC)
    grant = CapabilityGrantRef(
        grant_id="g-real-route", capability_id="jarvis.queue_act", issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id="ws1"),
        constraints={"route_class": "local:llamacpp", "is_local": True},
        issued_at=now, expires_at=now + timedelta(minutes=5),
    )
    ref = AgentSessionRef(
        jarvis_thread_id="th-grant-route", hermes_session_id="sess-grant-route",
        profile_id="isaac", workspace_id="ws1", generation=1, upstream_revision="test",
    )
    call = StructuredToolCall(
        call_id="c-real-route", capability_id="jarvis.queue_act", grant_id="g-real-route",
        correlation_id="corr-real-route", requested_at=now, deadline_at=now + timedelta(minutes=1),
        session_ref=ref,
        arguments={"actions": [{"op": "directive_record"}]},
    )
    result, _ = dispatch_queue_act_tool(
        call, "ws1", "err", grant=grant, interaction_id="int-grant-route",
    )
    assert result is not None and result["applied"] is True
    outcome = wa_service.get("ws1", result["action_id"])
    assert outcome.origin.route_class == "local:llamacpp"
    assert outcome.origin.role_id == "isaac"

    role_grant = grant.model_copy(update={
        "grant_id": "g-real-role",
        "constraints": {"route_class": "local:llamacpp", "is_local": True, "role_id": "gregor"},
    })
    role_call = call.model_copy(update={"call_id": "c-real-role", "grant_id": "g-real-role"})
    role_result, _ = dispatch_queue_act_tool(
        role_call, "ws1", "err", grant=role_grant, interaction_id="int-grant-role",
    )
    assert role_result is not None and role_result["applied"] is True
    role_outcome = wa_service.get("ws1", role_result["action_id"])
    assert role_outcome.origin.role_id == "gregor"


def test_grantless_directive_and_recovery_accept_real_isaac_route_in_fake_mode(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    update_ai_settings(AISettingsUpdate(provider_mode="fake", hermes_role_routes={"isaac": "local:llamacpp"}))
    _seed_interaction(
        thread_id="th-grantless", interaction_id="int-grantless", request_id="r-grantless",
        user_text="Accept the grantless directive on the real Isaac route.",
    )
    req = ActionRequest.model_validate({
        "surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}],
    })
    origin = ActionOrigin(kind="local", thread_id="th-grantless", interaction_id="int-grantless", model="local-agent")
    out = queue_actions._submit_directive_record("ws1", req, origin)
    assert out.state == "applied"

    _seed_interaction(
        thread_id="th-grantless", interaction_id="int-grantless-2", request_id="r-grantless-2",
        user_text="Recover the grantless directive on the real Isaac route.",
    )
    devctx = queue_actions._load_devctx()
    orig_record = devctx.record_directive
    calls = {"count": 0}

    def flaky_record(*args: Any, **kwargs: Any) -> Any:
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("simulated crash before ledger append")
        return orig_record(*args, **kwargs)

    monkeypatch.setattr(devctx, "record_directive", flaky_record)
    monkeypatch.setattr(queue_actions, "_load_devctx", lambda: devctx)
    resume_origin = origin.model_copy(update={"interaction_id": "int-grantless-2"})
    with pytest.raises(RuntimeError, match="simulated crash"):
        queue_actions._submit_directive_record("ws1", req, resume_origin)
    reconciled = queue_actions.reconcile_pending_directives("ws1")
    assert len(reconciled) == 1
    assert wa_service.get("ws1", reconciled[0]).state == "applied"


def test_synthetic_and_non_local_origins_fail_closed(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    _seed_interaction(
        thread_id="th-synthetic", interaction_id="int-synthetic", request_id="r-synthetic",
        user_text="Refuse synthetic or non-local origin routes.",
    )
    req = ActionRequest.model_validate({
        "surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}],
    })
    origin = ActionOrigin(kind="local", thread_id="th-synthetic", interaction_id="int-synthetic", model="local-agent")
    for route in ("fake", "local:fake", "openrouter:foo"):
        out = wa_service.submit("ws1", req, origin.model_copy(update={"route_class": route}))
        assert out.state == "refused" and out.reason_code == "synthetic_origin_refused", route

    monkeypatch.setattr(
        "app.modules.ai.settings.get_ai_settings",
        lambda: SimpleNamespace(provider_mode="fake", hermes_role_routes={}),
    )
    no_route = queue_actions._submit_directive_record("ws1", req, origin)
    assert no_route.state == "refused" and no_route.reason_code == "synthetic_origin_refused"

    monkeypatch.setattr(
        "app.modules.ai.settings.get_ai_settings",
        lambda: SimpleNamespace(provider_mode="fake", hermes_role_routes={"isaac": "local:fake"}),
    )
    fake_route = queue_actions._submit_directive_record("ws1", req, origin)
    assert fake_route.state == "refused" and fake_route.reason_code == "synthetic_origin_refused"


# --- Regression tests for review j-20270101T205644Z-d44666 (6 high-severity findings) ---------------------------------


def _load_relay_supervisor() -> Any:
    import importlib.util
    import sys

    scripts_dir = Path(__file__).resolve().parents[2] / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    spec = importlib.util.spec_from_file_location(
        "relay_continuity_supervisor", scripts_dir / "relay_continuity_supervisor.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["relay_continuity_supervisor"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_finding1_refused_directive_never_reaches_supervisor_or_suppresses_earlier(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding 1: refused directive is never left active in ledger and never suppresses earlier directives."""
    data_root, control = isolated_env
    cm = queue_actions._load_commitments()
    devctx = queue_actions._load_devctx()
    sup = _load_relay_supervisor()

    # Record a valid earlier directive D1.
    _seed_interaction(thread_id="th-f1", interaction_id="int-f1-d1", request_id="rf1-d1", user_text="Initial directive D1.")
    d1 = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({"surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}]}),
        ActionOrigin(kind="local", thread_id="th-f1", interaction_id="int-f1-d1", model="local-agent"),
    )
    assert d1.state == "applied" and d1.receipt is not None
    d1_id = d1.receipt["directive_id"]

    # Case A: preflight catches missing covered_by BEFORE appending to ledger (confirm-tier replacement).
    _seed_interaction(
        thread_id="th-f1", interaction_id="int-f1-bad", request_id="rf1-bad",
        user_text="Covered directive referencing missing requirement.",
    )
    bad_req = ActionRequest.model_validate({
        "surface": "queue",
        "base_revision": "current",
        "actions": [{
            "op": "directive_record",
            "supersedes": [d1_id],
            "intake_entries": [{"point": "1", "link": "covered", "covered_by": "req-missing-999"}],
        }],
    })
    bad_origin = ActionOrigin(kind="local", thread_id="th-f1", interaction_id="int-f1-bad", model="local-agent")
    bad_prop = wa_service.submit("ws1", bad_req, bad_origin)
    assert bad_prop.state == "proposed"
    bad_applied = wa_service.apply("ws1", bad_prop.action_id)
    assert bad_applied.state == "refused" and bad_applied.reason_code == "intake_failed"
    assert bad_applied.undo_available is False
    ledger_after_a = devctx.read_ledger(queue_actions._devctx_env(control))
    assert [e["id"] for e in ledger_after_a if e.get("kind") == "directive"] == [d1_id]
    _block, ids_a = sup.new_directives_block(ledger_after_a, delivered_ids=set(), data_root=data_root)
    assert ids_a == [d1_id]

    # Case B: race where preflight passes but intake_directive fails AFTER ledger append -> auto-retracted.
    _seed_interaction(
        thread_id="th-f1", interaction_id="int-f1-race", request_id="rf1-race",
        user_text="Race directive that fails intake after append.",
    )
    monkeypatch.setattr(cm, "validate_intake_for_text", lambda *_a, **_k: None)

    def fail_intake(*_a: Any, **_k: Any) -> Any:
        raise ValueError("simulated post-record intake failure")

    monkeypatch.setattr(cm, "intake_directive", fail_intake)
    monkeypatch.setattr(queue_actions, "_load_commitments", lambda: cm)

    race_prop = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({
            "surface": "queue",
            "base_revision": "current",
            "actions": [{"op": "directive_record", "supersedes": [d1_id]}],
        }),
        ActionOrigin(kind="local", thread_id="th-f1", interaction_id="int-f1-race", model="local-agent"),
    )
    assert race_prop.state == "proposed"
    race_out = wa_service.apply("ws1", race_prop.action_id)
    assert race_out.state == "refused" and race_out.reason_code == "intake_failed"
    assert race_out.undo_available is False
    ledger_after_b = devctx.read_ledger(queue_actions._devctx_env(control))
    assert any(e.get("kind") == "directive_retraction" for e in ledger_after_b)
    _block, ids_b = sup.new_directives_block(ledger_after_b, delivered_ids=set(), data_root=data_root)
    assert ids_b == [d1_id]

    # Case C: transient crash while retracting refused directive -> reconcile finishes retraction.
    _seed_interaction(
        thread_id="th-f1", interaction_id="int-f1-rc", request_id="rf1-rc",
        user_text="Race directive with transient retraction failure.",
    )
    orig_retract = devctx.retract_directive
    retract_calls = {"n": 0}

    def flaky_retract(*args: Any, **kwargs: Any) -> Any:
        retract_calls["n"] += 1
        if retract_calls["n"] == 1:
            raise RuntimeError("transient ledger failure during retraction")
        return orig_retract(*args, **kwargs)

    monkeypatch.setattr(devctx, "retract_directive", flaky_retract)
    monkeypatch.setattr(queue_actions, "_load_devctx", lambda: devctx)
    with pytest.raises(RuntimeError, match="transient ledger failure"):
        wa_service.submit(
            "ws1",
            ActionRequest.model_validate({"surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}]}),
            ActionOrigin(kind="local", thread_id="th-f1", interaction_id="int-f1-rc", model="local-agent"),
        )
    reconciled = queue_actions.reconcile_pending_directives("ws1")
    assert len(reconciled) == 1
    rc_out = wa_service.get("ws1", reconciled[0])
    assert rc_out.state == "refused" and rc_out.reason_code == "intake_failed" and rc_out.undo_available is False
    ledger_after_c = devctx.read_ledger(queue_actions._devctx_env(control))
    _block, ids_c = sup.new_directives_block(ledger_after_c, delivered_ids=set(), data_root=data_root)
    assert ids_c == [d1_id]


def test_finding2_undo_detects_concurrent_edit_right_after_write(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding 2: expected_revisions come from the write transaction itself, never a post-lock re-read."""
    _data_root, control = isolated_env
    cm = queue_actions._load_commitments()

    # Subcase A: directive intake followed immediately by a concurrent pause before metadata save.
    _seed_interaction(thread_id="th-f2", interaction_id="int-f2-dir", request_id="rf2-d", user_text="Track concurrent edit.")
    orig_intake = cm.intake_directive

    def intake_then_concurrent_edit(*args: Any, **kwargs: Any) -> Any:
        res = orig_intake(*args, **kwargs)
        st, _ = cm.load_state(control)
        target_id = next(iter(st["requirements"]))
        cm.set_queue_state(control, target_id, queue_state="paused", reason="Concurrent pause after intake")
        return res

    monkeypatch.setattr(cm, "intake_directive", intake_then_concurrent_edit)
    monkeypatch.setattr(queue_actions, "_load_commitments", lambda: cm)

    out_dir = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({"surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}]}),
        ActionOrigin(kind="local", thread_id="th-f2", interaction_id="int-f2-dir", model="local-agent"),
    )
    assert out_dir.state == "applied"
    target_dir = next(iter(cm.load_state(control)[0]["requirements"]))
    with pytest.raises(wa_service.ActionError) as err_dir:
        wa_service.undo("ws1", out_dir.action_id)
    assert err_dir.value.code == "undo_conflict"
    assert cm.load_state(control)[0]["requirements"][target_dir]["queue_state"] == "paused"

    # Subcase B: immediate queue batch followed immediately by a concurrent pause before SQLite save.
    task_ev, _ = cm.add_requirement(control, kind="task", lane="B", text="Queue task for race test", origins=["test"])
    tid = task_ev["id"]
    orig_batch = cm.apply_queue_batch

    def batch_then_concurrent_edit(*args: Any, **kwargs: Any) -> Any:
        res = orig_batch(*args, **kwargs)
        cm.set_queue_state(control, tid, queue_state="paused", reason="Concurrent pause after batch")
        return res

    monkeypatch.setattr(cm, "apply_queue_batch", batch_then_concurrent_edit)
    _seed_interaction(thread_id="th-f2", interaction_id="int-f2-q", request_id="rf2-q", user_text="Move queue task.")
    out_q = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({
            "surface": "queue",
            "base_revision": "current",
            "actions": [{"op": "queue_move", "req_id": tid, "lane": "A", "first": True, "reason": "Priorita"}],
        }),
        ActionOrigin(kind="local", thread_id="th-f2", interaction_id="int-f2-q", model="local-agent"),
    )
    assert out_q.state == "applied"
    with pytest.raises(wa_service.ActionError) as err_q:
        wa_service.undo("ws1", out_q.action_id)
    assert err_q.value.code == "undo_conflict"
    assert cm.load_state(control)[0]["requirements"][tid]["queue_state"] == "paused"


def test_finding3_concurrent_conflicting_replays_do_not_both_become_confirmable(
    isolated_env: tuple[Path, Path],
) -> None:
    """Finding 3: BEGIN IMMEDIATE serializes idempotency lookup and insert across concurrent replays."""
    import concurrent.futures
    import threading

    _data_root, control = isolated_env
    cm = queue_actions._load_commitments()
    old_a, _ = cm.add_requirement(control, kind="task", lane="B", text="Old task alpha", origins=["test"])
    old_b, _ = cm.add_requirement(control, kind="task", lane="B", text="Old task beta", origins=["test"])
    _seed_interaction(
        thread_id="th-f3", interaction_id="int-f3", request_id="rf3",
        user_text="Replace old task with new text.",
    )
    origin = ActionOrigin(kind="local", thread_id="th-f3", interaction_id="int-f3", model="local-agent")
    req_a = ActionRequest.model_validate({
        "surface": "queue", "base_revision": "current",
        "actions": [{
            "op": "directive_record",
            "intake_entries": [{
                "point": "1", "link": "replaces", "replaces": [old_a["id"]],
                "reason": "Replace alpha",
                "requirement": {"kind": "task", "text": "Replace old task with new text.", "lane": "B"},
            }],
        }],
    })
    req_b = ActionRequest.model_validate({
        "surface": "queue", "base_revision": "current",
        "actions": [{
            "op": "directive_record",
            "intake_entries": [{
                "point": "1", "link": "replaces", "replaces": [old_b["id"]],
                "reason": "Replace beta",
                "requirement": {"kind": "task", "text": "Replace old task with new text.", "lane": "B"},
            }],
        }],
    })
    barrier = threading.Barrier(2)

    def _run(req: ActionRequest) -> Any:
        barrier.wait(timeout=5)
        return wa_service.submit("ws1", req, origin)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result() for f in [pool.submit(_run, req_a), pool.submit(_run, req_b)]]
    states = sorted((r.state, r.reason_code) for r in results)
    assert states == [("proposed", None), ("refused", "idempotency_conflict")]
    with open_sqlite_connection(read_only=True) as conn:
        proposed_count = conn.execute(
            "SELECT COUNT(*) FROM workspace_actions WHERE interaction_id='int-f3' AND state='proposed'"
        ).fetchone()[0]
    assert proposed_count == 1

    # Concurrent identical queue_add submissions produce a single proposed action.
    _seed_interaction(thread_id="th-f3", interaction_id="int-f3-add", request_id="rf3-add", user_text="Add a task.")
    add_origin = ActionOrigin(kind="local", thread_id="th-f3", interaction_id="int-f3-add", model="local-agent")
    add_req = ActionRequest.model_validate({
        "surface": "queue", "base_revision": "current",
        "actions": [{"op": "queue_add", "lane": "B", "text": "Unique concurrent task"}],
    })
    barrier2 = threading.Barrier(2)

    def _run_add() -> Any:
        barrier2.wait(timeout=5)
        return wa_service.submit("ws1", add_req, add_origin)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        add_results = [f.result() for f in [pool.submit(_run_add), pool.submit(_run_add)]]
    assert add_results[0].action_id == add_results[1].action_id


def test_finding4_take_back_enforces_composer_verification_for_queue(
    isolated_env: tuple[Path, Path],
) -> None:
    """Finding 4: jarvis_take_back enforces direct_human_composer provenance and real local route for queue undos."""
    from app.modules.agents.hermes import supervisor as hermes_sup
    from app.modules.ai.agent_contracts import AgentSessionRef

    _data_root, control = isolated_env
    cm = queue_actions._load_commitments()
    t_ev, _ = cm.add_requirement(control, kind="task", lane="B", text="Task for take back", origins=["test"])
    tid = t_ev["id"]

    _seed_interaction(thread_id="th-f4", interaction_id="int-f4-ok", request_id="rf4-ok", user_text="Pause task.")
    out = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({
            "surface": "queue", "base_revision": "current",
            "actions": [{"op": "queue_set_state", "req_id": tid, "queue_state": "paused", "reason": "Pausa"}],
        }),
        ActionOrigin(kind="local", thread_id="th-f4", interaction_id="int-f4-ok", model="local-agent"),
    )
    assert out.state == "applied" and out.undo_available is True

    now = datetime.now(UTC)
    ref = AgentSessionRef(
        jarvis_thread_id="th-f4", hermes_session_id="sess-f4", profile_id="isaac",
        workspace_id="ws1", generation=1, upstream_revision="test",
    )
    call = StructuredToolCall(
        call_id="c-tb", capability_id="jarvis.take_back", grant_id="session-turn",
        correlation_id="corr-tb", session_ref=ref, arguments={},
        requested_at=now, deadline_at=now + timedelta(minutes=1),
    )

    # 1. No interaction_id -> refused.
    res_none = hermes_sup.dispatch_tool(call, live_grants={}, interaction_id=None)
    assert res_none.status == "refused" and res_none.error_code == "unverified_provenance"
    assert wa_service.get("ws1", out.action_id).state == "applied"

    # 2. Unpaired interaction in the same thread -> refused.
    _seed_interaction(
        thread_id="th-f4", interaction_id="int-f4-unpaired", request_id="rf4-up",
        user_text="Take it back.", origin_kind=ORIGIN_UNVERIFIED_HTTP,
    )
    res_unpaired = hermes_sup.dispatch_tool(call, live_grants={}, interaction_id="int-f4-unpaired")
    assert res_unpaired.status == "refused" and res_unpaired.error_code == "unverified_provenance"
    assert wa_service.get("ws1", out.action_id).state == "applied"

    # 3. Synthetic grant -> refused.
    fake_grant = CapabilityGrantRef(
        grant_id="g-fake-tb", capability_id="jarvis.take_back", issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id="ws1", jarvis_thread_id="th-f4"),
        constraints={"route_class": "local:fake", "is_local": True},
        issued_at=now, expires_at=now + timedelta(minutes=5),
    )
    _seed_interaction(thread_id="th-f4", interaction_id="int-f4-ok2", request_id="rf4-ok2", user_text="Undo please.")
    res_fake = hermes_sup.dispatch_tool(
        call.model_copy(update={"grant_id": "g-fake-tb"}),
        live_grants={"g-fake-tb": fake_grant},
        interaction_id="int-f4-ok2",
    )
    assert res_fake.status == "refused" and res_fake.error_code == "capability_denied"
    assert wa_service.get("ws1", out.action_id).state == "applied"

    # 3b. grant is None with active non-local grant lacking route_class -> refused.
    non_local_grant = CapabilityGrantRef(
        grant_id="g-nonlocal-tb", capability_id="jarvis.take_back", issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id="ws1", jarvis_thread_id="th-f4"),
        constraints={"is_local": False},
        issued_at=now, expires_at=now + timedelta(minutes=5),
    )
    res_nonlocal = hermes_sup.dispatch_tool(
        call,
        live_grants={"g-nonlocal-tb": non_local_grant},
        interaction_id="int-f4-ok2",
    )
    assert res_nonlocal.status == "refused" and res_nonlocal.error_code == "capability_denied"
    assert wa_service.get("ws1", out.action_id).state == "applied"

    # 3c. Explicit grant with wrong capability_id on real local route -> refused.
    wrong_cap_grant = CapabilityGrantRef(
        grant_id="g-wrong-cap", capability_id="jarvis.queue_read", issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id="ws1", jarvis_thread_id="th-f4"),
        constraints={"route_class": "local:llamacpp", "is_local": True},
        issued_at=now, expires_at=now + timedelta(minutes=5),
    )
    res_wrong_cap = hermes_sup.dispatch_tool(
        call.model_copy(update={"grant_id": "g-wrong-cap"}),
        live_grants={"g-wrong-cap": wrong_cap_grant},
        interaction_id="int-f4-ok2",
    )
    assert res_wrong_cap.status == "refused" and res_wrong_cap.error_code == "capability_denied"
    assert wa_service.get("ws1", out.action_id).state == "applied"

    # 4. Verified direct_human_composer interaction on real local route -> succeeds.
    res_ok = hermes_sup.dispatch_tool(call, live_grants={}, interaction_id="int-f4-ok2")
    assert res_ok.status == "succeeded" and res_ok.result and len(res_ok.result["taken_back"]) == 1
    assert wa_service.get("ws1", out.action_id).state == "undone"


def test_finding5_confirmation_shows_targets_and_supervisor_ignores_retracted_replacements(
    isolated_env: tuple[Path, Path],
) -> None:
    """Finding 5: proposal card lists affected supersedes/replaces IDs; retracted/refused replacements do not suppress earlier directives."""
    data_root, control = isolated_env
    cm = queue_actions._load_commitments()
    devctx = queue_actions._load_devctx()
    env = queue_actions._devctx_env(control)
    sup = _load_relay_supervisor()

    # Record valid directive D1.
    _seed_interaction(thread_id="th-f5", interaction_id="int-f5-d1", request_id="rf5-d1", user_text="Original standing rule D1.")
    d1 = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({"surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}]}),
        ActionOrigin(kind="local", thread_id="th-f5", interaction_id="int-f5-d1", model="local-agent"),
    )
    assert d1.state == "applied" and d1.receipt is not None
    d1_id = d1.receipt["directive_id"]

    # Seed requirement R1 and propose a replacement directive superseding D1 and replacing R1.
    r1_ev, _ = cm.add_requirement(control, kind="task", lane="B", text="Legacy requirement R1", origins=["test"])
    r1_id = r1_ev["id"]
    _seed_interaction(thread_id="th-f5", interaction_id="int-f5-d2", request_id="rf5-d2", user_text="Replace old requirement with updated rule.")
    d2_prop = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({
            "surface": "queue",
            "base_revision": "current",
            "actions": [{
                "op": "directive_record",
                "supersedes": [d1_id],
                "intake_entries": [{
                    "point": "1",
                    "link": "replaces",
                    "replaces": [r1_id],
                    "reason": "Updated rule",
                    "requirement": {"kind": "task", "text": "Replace old requirement with updated rule.", "lane": "B"},
                }],
            }],
        }),
        ActionOrigin(kind="local", thread_id="th-f5", interaction_id="int-f5-d2", model="local-agent"),
    )
    assert d2_prop.state == "proposed" and d2_prop.tier == "confirm"
    changes_blob = json.dumps([c.model_dump() for c in d2_prop.changes])
    assert d1_id in changes_blob and r1_id in changes_blob
    assert d1_id in d2_prop.summary and r1_id in d2_prop.summary
    assert d2_prop.receipt is not None
    assert d2_prop.receipt["supersedes"] == [d1_id]
    assert d2_prop.receipt["replaces"] == [r1_id]
    assert set(d2_prop.receipt["affected_targets"]) == {d1_id, r1_id}

    # Apply D2, verify wake doorbell is suppressed while D2 is active, then undo/retract D2 ->
    # D1 must be delivered again AND _wake_doorbell_triggered must wake for D1.
    from types import SimpleNamespace

    import relay_continuity_common as rc_common

    d2_applied = wa_service.apply("ws1", d2_prop.action_id)
    assert d2_applied.state == "applied" and d2_applied.receipt is not None
    d2_id = d2_applied.receipt["directive_id"]

    rc_common.touch_wake_doorbell(control, d1_id)
    host_stub = SimpleNamespace(
        read_ledger=lambda: devctx.read_ledger(env),
        ledger_control=control,
        read_relay_texts=lambda: [],
        data_root=data_root,
        log=lambda _msg: None,
    )
    supervisor = sup.Supervisor(sup.Store(control / "continuity"), host_stub, control_dir=control)
    supervisor.state["phase"] = "waiting"
    assert supervisor._wake_doorbell_triggered() is False

    wa_service.undo("ws1", d2_applied.action_id)
    assert supervisor._wake_doorbell_triggered() is True

    ledger = devctx.read_ledger(env)
    _block, delivered_ids = sup.new_directives_block(ledger, delivered_ids=set(), data_root=data_root)
    assert d1_id in delivered_ids and d2_id not in delivered_ids

    _ctx_block, ctx_info = sup.session_context_block(control, env, d1_id)
    assert d1_id in ctx_info["directives"] and d2_id not in ctx_info["directives"]


def test_finding6_atomic_batch_and_recovery_for_stranded_queue_states(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding 6: batch apply is atomic on failure; recovery handles stranded proposed/applying/undoing rows."""
    _data_root, control = isolated_env
    cm = queue_actions._load_commitments()
    t1_ev, _ = cm.add_requirement(control, kind="task", lane="B", text="Task one for atomicity", origins=["test"])
    t1 = t1_ev["id"]

    # Subcase A: immediate batch failure mid-batch writes ZERO events.
    _seed_interaction(thread_id="th-f6", interaction_id="int-f6-imm", request_id="rf6-imm", user_text="Move and pause.")
    events_before, _ = cm.read_events(control)
    imm_fail = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({
            "surface": "queue", "base_revision": "current",
            "actions": [
                {"op": "queue_move", "req_id": t1, "lane": "A", "first": True, "reason": "Priorita"},
                {"op": "queue_set_state", "req_id": "req-nonexistent", "queue_state": "paused", "reason": "Fail"},
            ],
        }),
        ActionOrigin(kind="local", thread_id="th-f6", interaction_id="int-f6-imm", model="local-agent"),
    )
    assert imm_fail.state == "refused" and imm_fail.undo_available is False
    events_after, _ = cm.read_events(control)
    assert len(events_after) == len(events_before)
    assert cm.load_state(control)[0]["requirements"][t1]["lane"] == "B"

    # Subcase B: confirm batch failure mid-batch writes ZERO events (no partial queue_add).
    _seed_interaction(thread_id="th-f6", interaction_id="int-f6-cfm", request_id="rf6-cfm", user_text="Add and close.")
    prop = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({
            "surface": "queue", "base_revision": "current",
            "actions": [
                {"op": "queue_add", "lane": "B", "text": "Should never be partially added"},
                {"op": "queue_close", "req_id": t1, "mode": "supersede", "reason": "Obsolete"},
            ],
        }),
        ActionOrigin(kind="local", thread_id="th-f6", interaction_id="int-f6-cfm", model="local-agent"),
    )
    assert prop.state == "proposed"
    # Supersede t1 externally before apply so op 2 fails mid-batch.
    ext_rule, _ = cm.add_requirement(control, kind="rule", text="External replacement", origins=["test"])
    cm.supersede_requirements(control, ext_rule["id"], replaces=[t1], reason="External")
    count_before_apply = len(cm.load_state(control)[0]["requirements"])
    apply_fail = wa_service.apply("ws1", prop.action_id)
    assert apply_fail.state == "refused" and apply_fail.undo_available is False
    assert len(cm.load_state(control)[0]["requirements"]) == count_before_apply

    # Subcase C: legacy stranded proposed+immediate directive row is recovered.
    sha, nbytes = _seed_interaction(thread_id="th-f6", interaction_id="int-f6-str", request_id="rf6-str", user_text="Stranded immediate directive.")
    str_req = ActionRequest.model_validate({"surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}]})
    str_origin = ActionOrigin(kind="local", thread_id="th-f6", interaction_id="int-f6-str", model="local-agent")
    str_idem = queue_actions._directive_idempotency_key("ws1", "th-f6", "int-f6-str", sha)
    str_out = wa_service._outcome("ws1", str_req, str_origin, "proposed", "immediate", "Registrazione...")
    str_out.receipt = {"schema": "directive-receipt.v1", "idempotency_key": str_idem, "interaction_id": "int-f6-str"}
    wa_service._store(
        str_out, str_req, str_origin,
        undo_snapshot={
            "kind": "directive_record", "idempotency_key": str_idem,
            "workspace_id": "ws1", "thread_id": "th-f6", "interaction_id": "int-f6-str",
            "verbatim_sha256": sha, "verbatim_bytes": nbytes,
            "semantics": queue_actions._directive_request_semantics(str_req.actions[0]),
            "stage": "pending_directive",
        },
        db_state="proposed",
    )
    reconciled_c = queue_actions.reconcile_pending_directives("ws1")
    assert str_out.action_id in reconciled_c
    assert wa_service.get("ws1", str_out.action_id).state == "applied"

    # Subcase D: stranded applying queue_batch (both uncommitted and committed) are reconciled cleanly.
    t2_ev, _ = cm.add_requirement(control, kind="task", lane="B", text="Task two for applying recovery", origins=["test"])
    t2 = t2_ev["id"]
    _seed_interaction(thread_id="th-f6", interaction_id="int-f6-app1", request_id="rf6-a1", user_text="Move t2 uncommitted.")
    uncom_req = ActionRequest.model_validate({
        "surface": "queue", "base_revision": "current",
        "actions": [{"op": "queue_move", "req_id": t2, "lane": "A", "first": True, "reason": "Test"}],
    })
    uncom_origin = ActionOrigin(kind="local", thread_id="th-f6", interaction_id="int-f6-app1", model="local-agent")
    uncom_out = wa_service._outcome("ws1", uncom_req, uncom_origin, "proposed", "immediate", "In corso...")
    wa_service._store(
        uncom_out, uncom_req, uncom_origin,
        undo_snapshot={"kind": "queue_batch", "actor": f"local-chat-action:{uncom_out.action_id}"},
        db_state="applying",
    )

    _seed_interaction(thread_id="th-f6", interaction_id="int-f6-app2", request_id="rf6-a2", user_text="Move t2 committed.")
    com_req = ActionRequest.model_validate({
        "surface": "queue", "base_revision": "current",
        "actions": [{"op": "queue_move", "req_id": t2, "lane": "A", "first": True, "reason": "Committed"}],
    })
    com_origin = ActionOrigin(kind="local", thread_id="th-f6", interaction_id="int-f6-app2", model="local-agent")
    com_out = wa_service._outcome("ws1", com_req, com_origin, "proposed", "immediate", "In corso...")
    com_actor = f"local-chat-action:{com_out.action_id}"
    cm.apply_queue_batch(control, queue_actions._queue_op_specs(com_req), actor=com_actor)
    wa_service._store(
        com_out, com_req, com_origin,
        undo_snapshot={"kind": "queue_batch", "actor": com_actor},
        db_state="applying",
    )

    reconciled_d = queue_actions.reconcile_pending_directives("ws1")
    assert uncom_out.action_id in reconciled_d and com_out.action_id in reconciled_d
    assert wa_service.get("ws1", uncom_out.action_id).reason_code == "interrupted_before_commit"
    com_recovered = wa_service.get("ws1", com_out.action_id)
    assert com_recovered.state == "applied" and com_recovered.undo_available is True
    assert wa_service.undo("ws1", com_out.action_id).state == "undone"
    assert cm.load_state(control)[0]["requirements"][t2]["lane"] == "B"

    # Subcase E: post-commit exception in restore_requirements keeps DB state='undoing'
    # so reconcile_pending_directives finalizes it to undone without resetting to applied.
    _seed_interaction(thread_id="th-f6", interaction_id="int-f6-und", request_id="rf6-und", user_text="Pause t2 for undo recovery.")
    p_out = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({
            "surface": "queue", "base_revision": "current",
            "actions": [{"op": "queue_set_state", "req_id": t2, "queue_state": "paused", "reason": "Hold"}],
        }),
        ActionOrigin(kind="local", thread_id="th-f6", interaction_id="int-f6-und", model="local-agent"),
    )
    orig_restore = cm.restore_requirements

    def crash_after_restore(*args: Any, **kwargs: Any) -> Any:
        orig_restore(*args, **kwargs)
        raise RuntimeError("boom after commit")

    monkeypatch.setattr(cm, "restore_requirements", crash_after_restore)
    monkeypatch.setattr(queue_actions, "_load_commitments", lambda: cm)
    with pytest.raises(wa_service.ActionError):
        wa_service.undo("ws1", p_out.action_id)
    with open_sqlite_connection(read_only=True) as conn:
        db_state = conn.execute("SELECT state FROM workspace_actions WHERE id=?", (p_out.action_id,)).fetchone()[0]
    assert db_state == "undoing"
    assert wa_service.get("ws1", p_out.action_id).state == "applied"
    reconciled_e = queue_actions.reconcile_pending_directives("ws1")
    assert p_out.action_id in reconciled_e
    assert wa_service.get("ws1", p_out.action_id).state == "undone"

    # Subcase F: partial restore_snapshot events during undo recovery surface explicit conflict
    # instead of leaving the row stuck in 'undoing' or falsely reporting reconciled.
    ta_ev, _ = cm.add_requirement(control, kind="task", lane="B", text="Partial restore task A", origins=["test"])
    tb_ev, _ = cm.add_requirement(control, kind="task", lane="B", text="Partial restore task B", origins=["test"])
    ta, tb = ta_ev["id"], tb_ev["id"]
    _seed_interaction(thread_id="th-f6", interaction_id="int-f6-part", request_id="rf6-part", user_text="Pause both tasks.")
    monkeypatch.setattr(cm, "restore_requirements", orig_restore)
    batch_out = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({
            "surface": "queue", "base_revision": "current",
            "actions": [
                {"op": "queue_set_state", "req_id": ta, "queue_state": "paused", "reason": "Hold A"},
                {"op": "queue_set_state", "req_id": tb, "queue_state": "paused", "reason": "Hold B"},
            ],
        }),
        ActionOrigin(kind="local", thread_id="th-f6", interaction_id="int-f6-part", model="local-agent"),
    )
    assert batch_out.state == "applied"
    partial_actor = f"local-chat-undo:{batch_out.action_id}"
    with open_sqlite_connection() as conn:
        raw_snap = conn.execute(
            "SELECT undo_snapshot_json FROM workspace_actions WHERE id=?", (batch_out.action_id,)
        ).fetchone()[0]
        conn.execute("UPDATE workspace_actions SET state='undoing' WHERE id=?", (batch_out.action_id,))
        conn.commit()
    batch_snap = json.loads(raw_snap)
    only_a = [item for item in batch_snap["restore_snapshots"] if str(item["id"]) == ta]
    assert len(only_a) == 1
    cm.restore_requirements(
        control, only_a, expected_revisions={ta: int(batch_snap["expected_revisions"][ta])},
        reason="Partial restore A only", actor=partial_actor,
    )
    reconciled_f = queue_actions.reconcile_pending_directives("ws1")
    assert batch_out.action_id not in reconciled_f
    part_res = wa_service.get("ws1", batch_out.action_id)
    assert part_res.state == "refused"
    assert part_res.undo_available is False
    assert part_res.reason_code == "undo_conflict"
    assert tb in (part_res.reason or "")


def test_directive_partial_restore_recovery_does_not_abort_other_rows(
    isolated_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Partial directive undo restore persists undo_conflict and lets later undoing rows reconcile."""
    _data_root, control = isolated_env
    cm = queue_actions._load_commitments()
    r1_ev, _ = cm.add_requirement(control, kind="task", lane="B", text="Replaced target 1", origins=["test"])
    r2_ev, _ = cm.add_requirement(control, kind="task", lane="B", text="Replaced target 2", origins=["test"])
    t3_ev, _ = cm.add_requirement(control, kind="task", lane="B", text="Healthy undoing task", origins=["test"])
    r1, r2, t3 = r1_ev["id"], r2_ev["id"], t3_ev["id"]

    # Directive replacing 2 targets (so undo has 2 restore_snapshots).
    _seed_interaction(thread_id="th-dp", interaction_id="int-dp-1", request_id="rdp-1", user_text="Replace both targets.")
    d_prop = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({
            "surface": "queue",
            "base_revision": "current",
            "actions": [{
                "op": "directive_record",
                "intake_entries": [{
                    "point": "1",
                    "link": "replaces",
                    "replaces": [r1, r2],
                    "reason": "Consolidate",
                    "requirement": {"kind": "task", "text": "Replace both targets.", "lane": "B"},
                }],
            }],
        }),
        ActionOrigin(kind="local", thread_id="th-dp", interaction_id="int-dp-1", model="local-agent"),
    )
    assert d_prop.state == "proposed"
    d_part = wa_service.apply("ws1", d_prop.action_id)
    assert d_part.state == "applied"

    # Healthy second undoing row (p3).
    _seed_interaction(thread_id="th-dp", interaction_id="int-dp-p3", request_id="rdp-p3", user_text="Pause t3.")
    p3 = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({
            "surface": "queue",
            "base_revision": "current",
            "actions": [{"op": "queue_set_state", "req_id": t3, "queue_state": "paused", "reason": "Hold"}],
        }),
        ActionOrigin(kind="local", thread_id="th-dp", interaction_id="int-dp-p3", model="local-agent"),
    )
    assert p3.state == "applied"

    # Simulate partial restore_snapshot for only r1 of {r1, r2} on d_part and a committed restore for p3,
    # then mark both rows undoing.
    with open_sqlite_connection() as conn:
        raw_d_snap = conn.execute(
            "SELECT undo_snapshot_json FROM workspace_actions WHERE id=?", (d_part.action_id,)
        ).fetchone()[0]
        raw_p3_snap = conn.execute(
            "SELECT undo_snapshot_json FROM workspace_actions WHERE id=?", (p3.action_id,)
        ).fetchone()[0]
        conn.execute("UPDATE workspace_actions SET state='undoing' WHERE id IN (?, ?)", (d_part.action_id, p3.action_id))
        conn.commit()
    d_snap = json.loads(raw_d_snap)
    only_r1 = [item for item in d_snap["restore_snapshots"] if str(item["id"]) == r1]
    assert len(only_r1) == 1
    cm.restore_requirements(
        control, only_r1, expected_revisions={r1: int(d_snap["expected_revisions"][r1])},
        reason="Partial restore r1 only", actor=f"local-chat-undo:{d_part.action_id}",
    )
    p3_snap = json.loads(raw_p3_snap)
    cm.restore_requirements(
        control,
        p3_snap["restore_snapshots"],
        expected_revisions={str(k): int(v) for k, v in p3_snap["expected_revisions"].items()},
        reason="Committed restore p3",
        actor=f"local-chat-undo:{p3.action_id}",
    )

    reconciled = queue_actions.reconcile_pending_directives("ws1")
    assert d_part.action_id not in reconciled
    assert p3.action_id in reconciled
    assert wa_service.get("ws1", p3.action_id).state == "undone"

    part_res = wa_service.get("ws1", d_part.action_id)
    assert part_res.state == "refused"
    assert part_res.undo_available is False
    assert part_res.reason_code == "undo_conflict"
    assert part_res.receipt is not None
    assert part_res.receipt["undo_status"] == "conflict"
    assert part_res.receipt["restored_ids"] == [r1]
    assert r2 in part_res.receipt["missing_restore_ids"]

    # ValueError raised after restore_requirements commits keeps db_state='undoing',
    # and reconcile_pending_directives catches ActionError without aborting later rows.
    t4_ev, _ = cm.add_requirement(control, kind="task", lane="B", text="Task for ValueError post-commit", origins=["test"])
    t4 = t4_ev["id"]
    _seed_interaction(thread_id="th-dp", interaction_id="int-dp-ve", request_id="rdp-ve", user_text="Track post-commit ValueError.")
    d_ve = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({"surface": "queue", "base_revision": "current", "actions": [{"op": "directive_record"}]}),
        ActionOrigin(kind="local", thread_id="th-dp", interaction_id="int-dp-ve", model="local-agent"),
    )
    _seed_interaction(thread_id="th-dp", interaction_id="int-dp-p4", request_id="rdp-p4", user_text="Pause t4.")
    p4 = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({
            "surface": "queue",
            "base_revision": "current",
            "actions": [{"op": "queue_set_state", "req_id": t4, "queue_state": "paused", "reason": "Hold"}],
        }),
        ActionOrigin(kind="local", thread_id="th-dp", interaction_id="int-dp-p4", model="local-agent"),
    )
    orig_restore = cm.restore_requirements

    def restore_then_value_error(*args: Any, **kwargs: Any) -> Any:
        orig_restore(*args, **kwargs)
        raise ValueError("post-commit error")

    monkeypatch.setattr(cm, "restore_requirements", restore_then_value_error)
    monkeypatch.setattr(queue_actions, "_load_commitments", lambda: cm)
    with pytest.raises(wa_service.ActionError):
        wa_service.undo("ws1", d_ve.action_id)
    with open_sqlite_connection(read_only=True) as conn:
        assert conn.execute("SELECT state FROM workspace_actions WHERE id=?", (d_ve.action_id,)).fetchone()[0] == "undoing"

    # Also force ActionError during reconcile for d_ve and ensure p4 still reconciles.
    devctx = queue_actions._load_devctx()
    orig_retract = devctx.retract_directive

    def flaky_retract(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("ledger temporarily locked")

    monkeypatch.setattr(cm, "restore_requirements", orig_restore)
    monkeypatch.setattr(devctx, "retract_directive", flaky_retract)
    monkeypatch.setattr(queue_actions, "_load_devctx", lambda: devctx)
    with open_sqlite_connection() as conn:
        raw_p4_snap = conn.execute(
            "SELECT undo_snapshot_json FROM workspace_actions WHERE id=?", (p4.action_id,)
        ).fetchone()[0]
        conn.execute("UPDATE workspace_actions SET state='undoing' WHERE id=?", (p4.action_id,))
        conn.commit()
    p4_snap = json.loads(raw_p4_snap)
    cm.restore_requirements(
        control,
        p4_snap["restore_snapshots"],
        expected_revisions={str(k): int(v) for k, v in p4_snap["expected_revisions"].items()},
        reason="Committed restore p4",
        actor=f"local-chat-undo:{p4.action_id}",
    )
    rec_after = queue_actions.reconcile_pending_directives("ws1")
    assert d_ve.action_id not in rec_after
    assert p4.action_id in rec_after
    assert wa_service.get("ws1", p4.action_id).state == "undone"
    monkeypatch.setattr(devctx, "retract_directive", orig_retract)


def test_legacy_shared_undo_actor_does_not_satisfy_later_undo(isolated_env: tuple[Path, Path]) -> None:
    """A prior restore_snapshot with legacy actor 'local-chat-undo' must not mark a later action undone."""
    _data_root, control = isolated_env
    cm = queue_actions._load_commitments()
    t_ev, _ = cm.add_requirement(control, kind="task", lane="B", text="Task for legacy actor check", origins=["test"])
    tid = t_ev["id"]

    # First pause and restore using the legacy un-scoped actor "local-chat-undo".
    _seed_interaction(thread_id="th-leg", interaction_id="int-leg-1", request_id="rleg-1", user_text="Pause once.")
    first = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({
            "surface": "queue",
            "base_revision": "current",
            "actions": [{"op": "queue_set_state", "req_id": tid, "queue_state": "paused", "reason": "First pause"}],
        }),
        ActionOrigin(kind="local", thread_id="th-leg", interaction_id="int-leg-1", model="local-agent"),
    )
    with open_sqlite_connection(read_only=True) as conn:
        first_snap = json.loads(
            conn.execute("SELECT undo_snapshot_json FROM workspace_actions WHERE id=?", (first.action_id,)).fetchone()[0]
        )
    cm.restore_requirements(
        control,
        first_snap["restore_snapshots"],
        expected_revisions={str(k): int(v) for k, v in first_snap["expected_revisions"].items()},
        reason="Legacy restore",
        actor="local-chat-undo",
    )

    # Second pause on the same requirement, stranded in 'undoing' with no restore for its own actor.
    _seed_interaction(thread_id="th-leg", interaction_id="int-leg-2", request_id="rleg-2", user_text="Pause again.")
    second = wa_service.submit(
        "ws1",
        ActionRequest.model_validate({
            "surface": "queue",
            "base_revision": "current",
            "actions": [{"op": "queue_set_state", "req_id": tid, "queue_state": "paused", "reason": "Second pause"}],
        }),
        ActionOrigin(kind="local", thread_id="th-leg", interaction_id="int-leg-2", model="local-agent"),
    )
    with open_sqlite_connection() as conn:
        conn.execute("UPDATE workspace_actions SET state='undoing' WHERE id=?", (second.action_id,))
        conn.commit()

    reconciled = queue_actions.reconcile_pending_directives("ws1")
    assert second.action_id in reconciled
    res = wa_service.get("ws1", second.action_id)
    assert res.state == "applied"
    assert res.undo_available is True
    assert cm.load_state(control)[0]["requirements"][tid]["queue_state"] == "paused"


def _fake_gh_merged(req_id: str, pr_number: int) -> Any:
    def _gh(_args: list[str]) -> dict[str, Any]:
        return {
            "state": "MERGED",
            "title": f"Complete {req_id}",
            "body": f"Covers {req_id}",
            "headRefName": f"feat/pr-{pr_number}",
            "mergedAt": NOW,
            "mergeCommit": {"oid": "a" * 40},
        }

    return _gh


def test_apply_queue_batch_done_and_partial_done_persist_validated_receipt(
    isolated_env: tuple[Path, Path],
) -> None:
    """apply_queue_batch persists validated-done receipts so reopen + restore back to done succeeds."""
    _data_root, control = isolated_env
    cm = queue_actions._load_commitments()
    test_ref = "backend/tests/test_525_slice2_backend.py::test_apply_queue_batch_done_and_partial_done_persist_validated_receipt"
    guard = "backend/tests/test_commitments_ops.py"

    # Failed batch with mode="done" must not write events or leave an orphan validated-done receipt.
    t_fail_ev, _ = cm.add_requirement(control, kind="task", lane="B", text="Task for failed done batch", origins=["test"])
    t_fail = t_fail_ev["id"]
    with pytest.raises(ValueError):
        cm.apply_queue_batch(
            control,
            [
                {
                    "op": "queue_close",
                    "mode": "done",
                    "req_id": t_fail,
                    "pr": 910,
                    "test_ref": test_ref,
                    "guard": guard,
                },
                {"op": "queue_set_state", "req_id": "req-missing", "queue_state": "paused", "reason": "Fail"},
            ],
            actor="local-chat-action:failed-done-batch",
            gh=_fake_gh_merged(t_fail, 910),
        )
    assert cm.load_state(control)[0]["requirements"][t_fail]["status"] == "open"
    evidence_dir = control / "commitments" / "validated-done"
    assert not evidence_dir.exists() or list(evidence_dir.iterdir()) == []

    # Subcase A: single-op mode="done" with actor.
    t1_ev, _ = cm.add_requirement(control, kind="task", lane="B", text="Task closed via batch done", origins=["test"])
    t1 = t1_ev["id"]
    cm.apply_queue_batch(
        control,
        [
            {
                "op": "queue_close",
                "mode": "done",
                "req_id": t1,
                "pr": 911,
                "test_ref": test_ref,
                "guard": guard,
            },
        ],
        actor="local-chat-action:batch-done-1",
        gh=_fake_gh_merged(t1, 911),
    )
    done_state1, _ = cm.load_state(control)
    assert done_state1["requirements"][t1]["status"] == "done"
    done_snap1 = cm._snapshot_from_req(done_state1["requirements"][t1])
    cm.reopen_requirement(control, t1, reason="Follow-up needed")
    reopened_state1, _ = cm.load_state(control)
    assert reopened_state1["requirements"][t1]["status"] == "open"
    cm.restore_requirements(
        control,
        [done_snap1],
        expected_revisions={t1: int(reopened_state1["revisions"][t1])},
        reason="Restore done after reopen",
        actor="local-chat-undo:batch-done-1",
    )
    assert cm.load_state(control)[0]["requirements"][t1]["status"] == "done"

    # Subcase B: multi-op tx mode="partial_done" with actor (tx stripped by _done_evidence).
    t2_ev, _ = cm.add_requirement(control, kind="task", lane="B", text="Task closed via batch partial_done", origins=["test"])
    t2 = t2_ev["id"]
    _evs2, _warns2, meta2 = cm.apply_queue_batch(
        control,
        [
            {
                "op": "queue_close",
                "mode": "partial_done",
                "req_id": t2,
                "completed_text": "Completed portion of task",
                "remaining_text": "Remaining portion of task",
                "pr": 912,
                "test_ref": test_ref,
                "guard": guard,
            },
        ],
        actor="local-chat-action:batch-partial-1",
        gh=_fake_gh_merged(t2, 912),
    )
    done_id = meta2["op_results"][0]["done_id"]
    done_state2, _ = cm.load_state(control)
    assert done_state2["requirements"][done_id]["status"] == "done"
    done_snap2 = cm._snapshot_from_req(done_state2["requirements"][done_id])
    cm.reopen_requirement(control, done_id, reason="Follow-up needed")
    reopened_state2, _ = cm.load_state(control)
    assert reopened_state2["requirements"][done_id]["status"] == "open"
    cm.restore_requirements(
        control,
        [done_snap2],
        expected_revisions={done_id: int(reopened_state2["revisions"][done_id])},
        reason="Restore partial_done after reopen",
        actor="local-chat-undo:batch-partial-1",
    )
    assert cm.load_state(control)[0]["requirements"][done_id]["status"] == "done"


def test_apply_queue_batch_threads_control_for_restored_done_state(
    isolated_env: tuple[Path, Path],
) -> None:
    """After mark_done -> reopen -> restore back to done, queue_move records accurate undo metadata."""
    _data_root, control = isolated_env
    cm = queue_actions._load_commitments()
    test_ref = "backend/tests/test_525_slice2_backend.py::test_apply_queue_batch_threads_control_for_restored_done_state"
    guard = "backend/tests/test_commitments_ops.py"

    t_ev, _ = cm.add_requirement(control, kind="task", lane="B", text="Task with restored done state", origins=["test"])
    tid = t_ev["id"]
    cm.mark_done(
        control,
        tid,
        pr=920,
        test_ref=test_ref,
        guard=guard,
        gh=_fake_gh_merged(tid, 920),
    )
    done_state, _ = cm.load_state(control)
    done_snap = cm._snapshot_from_req(done_state["requirements"][tid])
    assert done_snap["status"] == "done"

    cm.reopen_requirement(control, tid, reason="Temporary reopen")
    reopened_state, _ = cm.load_state(control)
    cm.restore_requirements(
        control,
        [done_snap],
        expected_revisions={tid: int(reopened_state["revisions"][tid])},
        reason="Restore done",
        actor="local-chat-undo:restore-done",
    )
    restored_state, _ = cm.load_state(control)
    assert restored_state["requirements"][tid]["status"] == "done"
    pre_move_rev = int(restored_state["revisions"][tid])

    actor = "local-chat-action:move-restored-done"
    _evs, _warns, meta = cm.apply_queue_batch(
        control,
        [{"op": "queue_move", "req_id": tid, "lane": "A", "first": True, "reason": "Re-lane restored done"}],
        actor=actor,
    )
    assert meta["expected_revisions"][tid] == pre_move_rev + 1
    assert len(meta["restore_snapshots"]) == 1
    assert meta["restore_snapshots"][0]["status"] == "done"
    assert meta["restore_snapshots"][0]["lane"] == "B"

    recovered_meta = cm.find_queue_batch_metadata(control, actor)
    assert recovered_meta is not None
    assert recovered_meta["expected_revisions"][tid] == pre_move_rev + 1
    assert recovered_meta["restore_snapshots"][0]["status"] == "done"

    # Undoing restores status="done" and lane="B" cleanly without conflict.
    cm.restore_requirements(
        control,
        meta["restore_snapshots"],
        expected_revisions=meta["expected_revisions"],
        reason="Undo move on restored done",
        actor="local-chat-undo:move-restored-done",
    )
    undone_state, _ = cm.load_state(control)
    assert undone_state["requirements"][tid]["status"] == "done"
    assert undone_state["requirements"][tid]["lane"] == "B"
    assert int(undone_state["revisions"][tid]) == pre_move_rev + 2


def test_classify_interaction_origin_and_take_back_allow_real_local_isaac_in_fake_provider_mode(
    isolated_env: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P0/P1 regression: provider_mode='fake' with real local hermes_role_routes['isaac'] allows live origin & undo."""
    from types import SimpleNamespace

    from app.modules.agents.hermes import ip_boundary
    from app.modules.agents.hermes.take_back_tool import _verify_queue_undo_authority
    from app.modules.ai.thread_service import (
        ORIGIN_DIRECT_HUMAN_COMPOSER,
        ORIGIN_SYNTHETIC,
        _classify_interaction_origin,
    )

    monkeypatch.setenv("JARVISOS_LIVE_DIRECTIVES_ENABLED", "1")
    fake_with_real_isaac = SimpleNamespace(
        provider_mode="fake",
        hermes_role_routes={"isaac": "local:llamacpp"},
    )
    monkeypatch.setattr("app.modules.ai.settings.get_ai_settings", lambda: fake_with_real_isaac)

    origin_kind = _classify_interaction_origin(
        composer_verified=True,
        thread_id="th-real-local",
        prompt="Registra questa direttiva.",
        effective_route_class="hermes:agent",
        role_id="isaac",
        provider_mode="fake",
    )
    assert origin_kind == ORIGIN_DIRECT_HUMAN_COMPOSER

    # Conversational undo (grant=None) succeeds with real local Isaac route.
    _seed_interaction(
        thread_id="th-real-local",
        interaction_id="int-real-local",
        request_id="req-real-local",
        user_text="Annulla ultima modifica coda.",
    )
    err_code, err_msg = _verify_queue_undo_authority(
        workspace_id="ws1",
        thread_id="th-real-local",
        grant=None,
        interaction_id="int-real-local",
        live_grants=None,
    )
    assert err_code is None and err_msg is None

    # Negative: empty role routes or local:fake MUST still classify as synthetic and refuse undo.
    for bad_routes in ({}, {"isaac": "local:fake"}, {"isaac": "local:"}):
        bad_settings = SimpleNamespace(provider_mode="fake", hermes_role_routes=bad_routes)
        monkeypatch.setattr("app.modules.ai.settings.get_ai_settings", lambda s=bad_settings: s)
        bad_origin = _classify_interaction_origin(
            composer_verified=True,
            thread_id="th-real-local",
            prompt="Registra questa direttiva.",
            effective_route_class="hermes:agent",
            role_id="isaac",
            provider_mode="fake",
        )
        assert bad_origin != ORIGIN_DIRECT_HUMAN_COMPOSER
        err_code, _ = _verify_queue_undo_authority(
            workspace_id="ws1",
            thread_id="th-real-local",
            grant=None,
            interaction_id="int-real-local",
            live_grants=None,
        )
        assert err_code == "capability_denied"

    assert ip_boundary.is_local_route(route_class="local:", allow_synthetic=False) is False
    # Non-hermes route with provider_mode="fake" still returns ORIGIN_SYNTHETIC.
    monkeypatch.setattr("app.modules.ai.settings.get_ai_settings", lambda: fake_with_real_isaac)
    assert (
        _classify_interaction_origin(
            composer_verified=True,
            thread_id="th-real-local",
            prompt="Registra questa direttiva.",
            effective_route_class="local:llamacpp",
            role_id=None,
            provider_mode="fake",
        )
        == ORIGIN_SYNTHETIC
    )
