#!/usr/bin/env python3
"""Isolated real-owner supervisor wake proof for Spec 525.

Runs completely offline in a fresh temporary directory with isolated
``JARVISOS_DATA_ROOT``, ``JARVIS_CONTROL_DIR``, ``RELAY_CONTINUITY_DIR``, and
``JARVISOS_LIVE_DIRECTIVES_ENABLED=1`` — never touching ``~/jarvis-control`` or
port 8000.

Proves all 4 invariants using real ``Supervisor(store, host, control_dir=...)``
via ``make_host(repo)``, real wall-clock ``time.sleep``, real
``devctx.read_ledger``, real SQLite provenance verification against
``JARVISOS_DATA_ROOT/jarvisos.db``, and real on-disk ``Store``/``Lock``/
``wake-doorbell.json`` (stubbing only external relay/network/git-conflict
probes):

1. Verified ``local-chat`` wake: waiting supervisor (``pause_seconds=120``)
   wakes in < 5 s with ``wake_reason == "new_directive"`` after a real
   ``directive_record`` through ``wa_service.submit`` backed by a real SQLite
   ``ai_thread_interactions`` row (``origin_kind="direct_human_composer"``),
   and ``new_directives_block`` delivers the full verbatim text and records its
   ID in ``delivered_directive_ids``.
2. Unverified directive ignored: unverified directive (``source="chat"``, no
   ``direct_human_composer`` row) + ``wake-doorbell.json`` does NOT wake the
   waiting supervisor over a 4 s real-clock wait.
3. No interruption of ``running`` or ``held``: ``_maybe_touch_wake_doorbell``
   returns ``deferred_running`` / ``deferred_held``, and even with a verified
   doorbell present, ``Supervisor._sleep(4.0)`` sleeps the full 4 s.
4. No auto-resume of ``maintainer_stop``: with ``roadmap.json`` =
   ``{"enabled": true, "paused": "maintainer_stop"}``,
   ``_maybe_touch_wake_doorbell`` returns ``suppressed_maintainer_stop``,
   ``Supervisor._sleep(4.0)`` sleeps the full 4 s, and ``roadmap_step(...)``
   returns ``"roadmap:paused:maintainer_stop"``.
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
SCRIPTS_DIR = REPO_ROOT / "scripts"


def _iso_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _make_stub_relay(repo: Path) -> Any:
    class _OfflineRelay:
        def __init__(self, r: Path) -> None:
            self.repo = r

        def available(self, _agent: str) -> bool:
            return True

        def quota_exhausted(self, _agent: str) -> bool:
            return False

        def free_room(self, _agent: str) -> float:
            return 100.0

        def requires_model_record(self, _agent: str, _profile: str) -> bool:
            return False

        def sessions_dir(self) -> Path:
            return self.repo / ".agent-relay" / "sessions"

        def limits(self, **_kwargs: Any) -> dict[str, Any]:
            as_of = _iso_now()
            return {
                agent: {"status": "ok", "as_of": as_of, "windows": [{"label": "5h", "percent_remaining": 100.0}]}
                for agent in ("codex", "claude", "gemini", "argon")
            }

    return _OfflineRelay(repo)


def _seed_verified_interaction(
    *,
    workspace_id: str,
    thread_id: str,
    interaction_id: str,
    request_id: str,
    user_text: str,
) -> tuple[str, int]:
    from app.core.database import open_sqlite_connection
    from app.modules.ai.composer_session import ORIGIN_DIRECT_HUMAN_COMPOSER
    from app.modules.ai.token_flow_service import create_flow_in_transaction

    now = _iso_now()
    raw = user_text.encode("utf-8")
    sha = hashlib.sha256(raw).hexdigest()
    nbytes = len(raw)
    with open_sqlite_connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO ai_threads (id, workspace_id, title, created_at, last_activity_at) "
            "VALUES (?, ?, 'Spec 525 Wake Proof', ?, ?)",
            (thread_id, workspace_id, now, now),
        )
        flow_id = create_flow_in_transaction(
            conn,
            task_kind="general",
            requested_route_class="local:llamacpp",
            workspace_id=workspace_id,
        )
        idx = int(
            conn.execute(
                "SELECT COALESCE(MAX(interaction_index), -1) + 1 FROM ai_thread_interactions WHERE thread_id=?",
                (thread_id,),
            ).fetchone()[0]
        )
        conn.execute(
            "INSERT INTO ai_thread_interactions "
            "(id, thread_id, request_id, request_digest, interaction_index, user_text, flow_id, "
            "persistence_state, origin_kind, verbatim_sha256, verbatim_bytes, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'captured', ?, ?, ?, ?, ?)",
            (
                interaction_id,
                thread_id,
                request_id,
                f"sha256:{sha}",
                idx,
                user_text,
                flow_id,
                ORIGIN_DIRECT_HUMAN_COMPOSER,
                sha,
                nbytes,
                now,
                now,
            ),
        )
        conn.commit()
    return sha, nbytes


def run_proof(evidence_dir: Path) -> dict[str, Any]:
    evidence_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="jarvis-525-wake-") as tmp_str:
        tmp = Path(tmp_str)
        data_root = tmp / "data"
        control_dir = tmp / "control"
        continuity_dir = control_dir / "continuity"
        repo_dir = tmp / "repo"
        data_root.mkdir(parents=True, exist_ok=True)
        continuity_dir.mkdir(parents=True, exist_ok=True)
        repo_dir.mkdir(parents=True, exist_ok=True)

        # Strictly isolate every root before importing backend or continuity modules.
        os.environ["JARVISOS_DATA_ROOT"] = str(data_root)
        os.environ["JARVIS_CONTROL_DIR"] = str(control_dir)
        os.environ["RELAY_CONTINUITY_DIR"] = str(continuity_dir)
        os.environ["JARVISOS_LIVE_DIRECTIVES_ENABLED"] = "1"
        os.environ.pop("JARVISOS_PACK_PATH", None)

        if str(BACKEND_DIR) not in sys.path:
            sys.path.insert(0, str(BACKEND_DIR))
        if str(SCRIPTS_DIR) not in sys.path:
            sys.path.insert(0, str(SCRIPTS_DIR))

        import devctx
        import relay_continuity_common as rc_common
        import relay_continuity_roadmap as rc_roadmap
        import relay_continuity_state as rc_state
        import relay_continuity_supervisor as rc_sup
        import relay_continuity_turns as rc_turns
        from app.core.config import get_settings
        from app.core.database import initialize_database, open_sqlite_connection
        from app.modules.ai.models import AISettingsUpdate
        from app.modules.ai.settings import ensure_ai_settings, update_ai_settings
        from app.modules.coding import activity as coding_activity
        from app.modules.coding import relay_monitor
        from app.modules.workspace_actions import queue_actions
        from app.modules.workspace_actions import service as wa_service
        from app.modules.workspace_actions.models import ActionOrigin, ActionRequest

        get_settings.cache_clear()
        initialize_database()
        ensure_ai_settings()
        update_ai_settings(AISettingsUpdate(provider_mode="local_llamacpp"))

        now_iso = _iso_now()
        ws_id = "ws-525-proof"
        with open_sqlite_connection() as conn:
            conn.execute(
                "INSERT INTO workspaces (id, name, slug, description, created_at, updated_at) "
                "VALUES (?, 'Spec 525 Wake Proof', 'ws-525-proof', 'Isolated wake proof', ?, ?)",
                (ws_id, now_iso, now_iso),
            )
            conn.commit()

        # Verify default_env points strictly at our temp control dir.
        env = devctx.default_env(repo_dir)
        assert env.control.resolve() == control_dir.resolve(), f"unexpected control dir: {env.control}"

        # Stub only external host probes (no relay binary, no network, no git conflicts).
        raw_host = rc_sup.make_host(repo_dir)
        host = dataclasses.replace(
            raw_host,
            relay=_make_stub_relay(repo_dir),
            fingerprint=lambda: "fp-proof",
            conflicts=lambda _own: [],
            permissions_digest=lambda: "perm-proof",
            reachable=lambda: True,
            pr_ci_status=lambda _pr, _sha: {"status": "completed", "conclusion": "success"},
            job_status=lambda _jid: None,
            worker_routing=lambda: "",
            session_context=lambda _auth: "",
            auth_probe=lambda _agent: True,
            log=lambda _msg: None,
        )
        assert host.ledger_control is not None and host.ledger_control.resolve() == control_dir.resolve()
        assert host.data_root is not None and host.data_root.resolve() == data_root.resolve()

        store = rc_state.Store(continuity_dir)
        lock = rc_state.Lock(continuity_dir / "supervisor.lock")
        assert lock.acquire(), "failed to acquire isolated on-disk supervisor Lock"
        try:
            sup = rc_sup.Supervisor(store, host, rc_common.Limits(), control_dir=continuity_dir, allow_renewal=False)
            sup.state = rc_state.default_state()
            sup.state["phase"] = "waiting"
            sup.state["head_session"] = "sess-proof-1"
            sup.state["permissions_digest"] = "perm-proof"
            sup.state["permissions_pinned"] = True
            store.save(sup.state, datetime.now(UTC))

            # Stub relay_monitor.recent_snapshot & activity.read during wa_service.submit
            # so no live host snapshot or port is touched.
            orig_snapshot = relay_monitor.recent_snapshot
            orig_activity_read = coding_activity.read
            current_snapshot: dict[str, Any] = {"phase": "waiting", "state": "waiting"}
            relay_monitor.recent_snapshot = lambda: dict(current_snapshot)
            coding_activity.read = lambda: SimpleNamespace(groups=[])

            try:
                # ---------------------------------------------------------------
                # Invariant 1: Verified local-chat directive wakes waiting supervisor in < 5 s
                # ---------------------------------------------------------------
                verbatim_1 = "Mantieni la verifica deterministica e allega tutte le prove reali del run."
                _seed_verified_interaction(
                    workspace_id=ws_id,
                    thread_id="th-wake-1",
                    interaction_id="int-wake-1",
                    request_id="req-wake-1",
                    user_text=verbatim_1,
                )
                origin_1 = ActionOrigin(
                    kind="local",
                    thread_id="th-wake-1",
                    interaction_id="int-wake-1",
                    model="local-proof",
                )
                req_1 = ActionRequest.model_validate({
                    "surface": "queue",
                    "base_revision": "current",
                    "actions": [{"op": "directive_record", "assistant_advisory": "Nota di supporto non vincolante."}],
                })

                wait_started = datetime.now(UTC)
                wait_1: dict[str, Any] = {
                    "started_at": wait_started.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "pause_seconds": 120,
                    "jobs": [],
                    "ci": [],
                }
                report_1 = rc_turns.TurnReport(outcome="continue", agent="codex", detail="waiting")
                poll_result: dict[str, Any] = {}

                def _poll_worker() -> None:
                    t0 = time.monotonic()
                    poll_result["ret"] = sup._poll_external_wait(wait_1, report_1)
                    poll_result["elapsed_s"] = time.monotonic() - t0

                thread = threading.Thread(target=_poll_worker, daemon=True)
                thread.start()
                # Let the supervisor enter _sleep before delivering the verified directive.
                time.sleep(0.6)

                out_1 = wa_service.submit(ws_id, req_1, origin_1)
                assert out_1.state == "applied", f"expected applied, got {out_1.state}: {out_1.reason}"
                receipt_1 = out_1.receipt or {}
                directive_id_1 = str(receipt_1["directive_id"])
                assert receipt_1["authorizes_operations"] is False
                assert receipt_1["wake_outcome"] == "doorbell_touched", receipt_1["wake_outcome"]

                thread.join(timeout=6.0)
                assert not thread.is_alive(), "waiting supervisor did not wake within 6 s"
                wake_elapsed = float(poll_result["elapsed_s"])
                assert wait_1.get("wake_reason") == "new_directive", f"unexpected wake_reason: {wait_1}"
                assert wake_elapsed < 5.0, f"wake took too long: {wake_elapsed:.3f}s"

                # Verify new_directives_block delivers full verbatim text and records ID in delivered_directive_ids.
                ledger_after_1 = devctx.read_ledger(env)
                block_1, new_ids_1 = rc_sup.new_directives_block(
                    ledger_after_1,
                    wait_1["started_at"],
                    delivered_ids=sup._delivered_directive_ids(),
                    relay_texts=[],
                    data_root=data_root,
                    control=control_dir,
                )
                assert directive_id_1 in new_ids_1, f"{directive_id_1} missing from {new_ids_1}"
                assert verbatim_1 in block_1, "full verbatim text missing from new_directives_block"

                # Record launch + started journal entries as Supervisor._launch does.
                nonce_1 = "nonce-proof-1"
                store.journal({"event": "launch", "nonce": nonce_1, "directives": new_ids_1, "started_at": _iso_now()})
                store.journal({"event": "started", "nonce": nonce_1, "at": _iso_now()})
                sup.state["delivered_directive_ids"] = sorted(set(sup.state.get("delivered_directive_ids") or []) | set(new_ids_1))
                store.save(sup.state, datetime.now(UTC))

                delivered_now = sup._delivered_directive_ids()
                assert directive_id_1 in delivered_now
                assert directive_id_1 in sup.state["delivered_directive_ids"]
                block_after, new_ids_after = rc_sup.new_directives_block(
                    ledger_after_1,
                    wait_1["started_at"],
                    delivered_ids=delivered_now,
                    relay_texts=[],
                    data_root=data_root,
                    control=control_dir,
                )
                assert new_ids_after == [] and block_after == "", "delivered directive re-emitted"

                inv1 = {
                    "status": "PASS",
                    "directive_id": directive_id_1,
                    "wake_reason": wait_1["wake_reason"],
                    "wake_elapsed_seconds": round(wake_elapsed, 3),
                    "wake_outcome": receipt_1["wake_outcome"],
                    "delivered_in_block": directive_id_1 in new_ids_1,
                    "verbatim_delivered": verbatim_1 in block_1,
                    "delivered_directive_ids": sup.state["delivered_directive_ids"],
                }

                # ---------------------------------------------------------------
                # Invariant 2: Unverified directive ignored over 4 s real-clock wait
                # ---------------------------------------------------------------
                sup.state["phase"] = "waiting"
                sup.state["pending"] = None
                sup.state["directives_seen_at"] = wait_1["started_at"]
                store.save(sup.state, datetime.now(UTC))

                unverified_entry = devctx.record_directive(
                    env,
                    "Unverified chat directive with no SQLite provenance row.",
                    source="chat",
                    supersedes=None,
                    author="maintainer (chat)",
                )
                unverified_id = str(unverified_entry["id"])
                rc_common.touch_wake_doorbell(control_dir, unverified_id, ts=unverified_entry.get("ts"))
                assert sup._wake_doorbell_triggered() is False, "unverified doorbell triggered wake"
                t0 = time.monotonic()
                stopped_unv = sup._sleep(4.0, check_doorbell=True)
                elapsed_unv = time.monotonic() - t0
                assert stopped_unv is False
                assert elapsed_unv >= 3.8, f"unverified directive woke supervisor early: {elapsed_unv:.3f}s"

                inv2 = {
                    "status": "PASS",
                    "unverified_directive_id": unverified_id,
                    "doorbell_triggered": False,
                    "sleep_target_seconds": 4.0,
                    "sleep_elapsed_seconds": round(elapsed_unv, 3),
                }

                # ---------------------------------------------------------------
                # Invariant 3: No interruption of running or held
                # ---------------------------------------------------------------
                verbatim_3 = "Seconda direttiva verificata per verificare che running/held non vengano interrotti."
                _seed_verified_interaction(
                    workspace_id=ws_id,
                    thread_id="th-wake-3",
                    interaction_id="int-wake-3",
                    request_id="req-wake-3",
                    user_text=verbatim_3,
                )
                origin_3 = ActionOrigin(
                    kind="local",
                    thread_id="th-wake-3",
                    interaction_id="int-wake-3",
                    model="local-proof",
                )
                req_3 = ActionRequest.model_validate({
                    "surface": "queue",
                    "base_revision": "current",
                    "actions": [{"op": "directive_record"}],
                })
                current_snapshot = {"phase": "running", "state": "running"}
                out_3 = wa_service.submit(ws_id, req_3, origin_3)
                assert out_3.state == "applied", f"expected applied, got {out_3.state}: {out_3.reason}"
                receipt_3 = out_3.receipt or {}
                dir_id_3 = str(receipt_3["directive_id"])
                assert receipt_3["wake_outcome"] == "deferred_running", receipt_3["wake_outcome"]

                # Direct helper checks for both running and held.
                running_outcome = queue_actions._maybe_touch_wake_doorbell(
                    control=control_dir,
                    directive_id=dir_id_3,
                    directive_ts=_iso_now(),
                    provenance_verdict=str(receipt_3["provenance_status"]),
                    supervisor_snapshot={"phase": "running"},
                )
                held_outcome = queue_actions._maybe_touch_wake_doorbell(
                    control=control_dir,
                    directive_id=dir_id_3,
                    directive_ts=_iso_now(),
                    provenance_verdict=str(receipt_3["provenance_status"]),
                    supervisor_snapshot={"phase": "held"},
                )
                assert running_outcome == "deferred_running", running_outcome
                assert held_outcome == "deferred_held", held_outcome

                # Even with a verified doorbell present on disk, running and held sleep full 4 s.
                rc_common.touch_wake_doorbell(control_dir, dir_id_3, ts=_iso_now())
                sup.state["phase"] = "running"
                store.save(sup.state, datetime.now(UTC))
                assert sup._wake_doorbell_triggered() is False
                t0 = time.monotonic()
                sup._sleep(4.0, check_doorbell=True)
                elapsed_running = time.monotonic() - t0
                assert elapsed_running >= 3.8, f"running interrupted early: {elapsed_running:.3f}s"

                sup.state["phase"] = "held"
                store.save(sup.state, datetime.now(UTC))
                assert sup._wake_doorbell_triggered() is False
                t0 = time.monotonic()
                sup._sleep(4.0, check_doorbell=True)
                elapsed_held = time.monotonic() - t0
                assert elapsed_held >= 3.8, f"held interrupted early: {elapsed_held:.3f}s"

                inv3 = {
                    "status": "PASS",
                    "verified_directive_id": dir_id_3,
                    "running_wake_outcome": running_outcome,
                    "held_wake_outcome": held_outcome,
                    "running_sleep_elapsed_seconds": round(elapsed_running, 3),
                    "held_sleep_elapsed_seconds": round(elapsed_held, 3),
                }

                # ---------------------------------------------------------------
                # Invariant 4: No auto-resume of maintainer_stop
                # ---------------------------------------------------------------
                (continuity_dir / "roadmap.json").write_text(
                    json.dumps({"enabled": True, "paused": "maintainer_stop"}),
                    encoding="utf-8",
                )
                stop_outcome = queue_actions._maybe_touch_wake_doorbell(
                    control=control_dir,
                    directive_id=dir_id_3,
                    directive_ts=_iso_now(),
                    provenance_verdict=str(receipt_3["provenance_status"]),
                    supervisor_snapshot={"phase": "waiting", "reason": "maintainer_stop", "maintainer_stop": True},
                )
                assert stop_outcome == "suppressed_maintainer_stop", stop_outcome

                sup.state["phase"] = "waiting"
                store.save(sup.state, datetime.now(UTC))
                assert sup._wake_doorbell_triggered() is False
                t0 = time.monotonic()
                sup._sleep(4.0, check_doorbell=True)
                elapsed_stop = time.monotonic() - t0
                assert elapsed_stop >= 3.8, f"maintainer_stop woke early: {elapsed_stop:.3f}s"

                roadmap_result = rc_roadmap.roadmap_step(
                    continuity_dir,
                    repo_dir,
                    fingerprint=lambda: "fp-proof",
                    submit=lambda *_a, **_kw: (None, "unexpected_submit"),
                )
                assert roadmap_result == "roadmap:paused:maintainer_stop", roadmap_result

                inv4 = {
                    "status": "PASS",
                    "wake_outcome": stop_outcome,
                    "sleep_elapsed_seconds": round(elapsed_stop, 3),
                    "roadmap_step": roadmap_result,
                }
            finally:
                relay_monitor.recent_snapshot = orig_snapshot
                coding_activity.read = orig_activity_read
        finally:
            lock.release()

    summary = {
        "schema": "spec-525-supervisor-wake-proof.v1",
        "overall": "PASS",
        "recorded_at": _iso_now(),
        "isolated": True,
        "touched_live_control_dir": False,
        "invariants": {
            "verified_local_chat_wake": inv1,
            "unverified_directive_ignored": inv2,
            "no_interruption_running_or_held": inv3,
            "no_auto_resume_maintainer_stop": inv4,
        },
    }
    out_file = evidence_dir / "wake_proof.json"
    out_file.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Isolated Spec 525 supervisor wake proof.")
    parser.add_argument("--evidence-dir", required=True, type=Path, help="Directory to write wake_proof.json")
    args = parser.parse_args()
    summary = run_proof(args.evidence_dir.resolve())
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
