"""Offline tests for Spec 523: capability origin, selection vs adoption, boundaries,
derived execution programs, exclusive-subscription CLI gate, weekly tier-0 search,
query safety, governed-call preservation, and read-only runtime projection.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import gen_modules as gm  # noqa: E402


def _load_script(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


wr = _load_script("worker_routing_523_test", "worker_routing.py")
t0 = _load_script("tier0_search_523_test", "tier0_alternative_search.py")


# --- 1. gen_modules origin schema, RADAR coverage, effective tier, wrapper derivation ---


def test_all_eight_radar_slots_are_mapped_and_derived_programs_include_non_worker_routing() -> None:
    manifests = [gm.load_manifest(p, ROOT) for p in gm.find_manifests(ROOT)]
    origin = gm.evaluate_origin_entries(manifests, ROOT)
    assert len(origin["radar_slots"]) == 8
    assert origin["unmapped_radar_slots"] == []
    assert origin["unmapped_capabilities"] == []
    progs = origin["derived_supported_programs"]
    assert any(p["via_worker_routing"] is True for p in progs)
    assert any(p["via_worker_routing"] is False for p in progs)
    # Programs outside scripts/worker_routing.py must be present across multiple slots.
    outside_slots = {p["slot"] for p in progs if p["via_worker_routing"] is False}
    assert "coordinator-workers" in outside_slots
    assert "scientific-reasoning" in outside_slots
    assert "inference-structured-output" in outside_slots
    assert "machines" in outside_slots
    # Wrapper tracing follows scripts/copilot_worker.py -> binary:copilot (with gh preflight),
    # scripts/opencode_worker.py -> provider:*, scripts/local_worker.py -> engine, scripts/agy_worker.py -> binary:agy.
    wr_chains = {" -> ".join(p["wrapper_chain"]) for p in progs if p["via_worker_routing"]}
    assert any("scripts/copilot_worker.py -> binary:copilot" in c for c in wr_chains)
    assert any("scripts/opencode_worker.py -> provider:" in c for c in wr_chains)
    assert any("scripts/local_worker.py -> engine:loopback-openai-compat" in c for c in wr_chains)
    assert any("scripts/agy_worker.py -> binary:agy" in c for c in wr_chains)
    # Reserved manifests are reported explicitly without failing --check.
    by_path = {e["path"]: e for e in origin["entries"]}
    assert by_path["backend/app/modules/ai"]["origin_status"] == "missing"
    assert "origin_manifest:missing (reserved)" in by_path["backend/app/modules/ai"]["evidence_flags"]
    assert by_path["backend/app/modules/engineering_library"]["origin_status"] == "missing"


def test_origin_effective_tier_downgrades_without_failing_check(tmp_path: Path) -> None:
    mod_dir = tmp_path / "backend" / "app" / "modules" / "demo"
    mod_dir.mkdir(parents=True)
    (mod_dir / "module.toml").write_text(
        'purpose = "Demo."\nstatus = "live"\nowner = "maintainer"\n\n'
        '[audit]\npublic_case = "n/a"\nalpha_target = "meets"\nnote = ""\n\n'
        '[origin]\n'
        'slot = "calculation-engines"\n'
        'implementation = "demo-pkg"\n'
        'version = "1.2.3"\n'
        'licence = "MIT"\n'
        'tier = 2\n'
        'admitted = true\n'
        'active_implementation = "demo-pkg"\n'
        'qualification_evidence = "missing"\n'
        'outcome_evidence = "pending"\n'
        'external_provenance = "verified"\n',
        encoding="utf-8",
    )
    manifests = [gm.load_manifest(mod_dir / "module.toml", tmp_path)]
    origin = gm.evaluate_origin_entries(manifests, tmp_path)
    entry = origin["entries"][0]
    assert entry["declared_tier"] == 2
    assert entry["effective_tier"] == 0
    assert entry["tier_downgraded"] is True
    assert "qualification_evidence:missing" in entry["evidence_flags"]
    assert "effective_tier:downgraded_missing_qualification_evidence" in entry["evidence_flags"]

    # Local patch marker forces tier 1 -> 0.
    (mod_dir / "fix.patch").write_text("diff\n", encoding="utf-8")
    (mod_dir / "module.toml").write_text(
        'purpose = "Demo."\nstatus = "live"\nowner = "maintainer"\n\n'
        '[audit]\npublic_case = "n/a"\nalpha_target = "meets"\nnote = ""\n\n'
        '[origin]\n'
        'slot = "calculation-engines"\n'
        'implementation = "demo-pkg"\n'
        'version = "1.2.3"\n'
        'licence = "MIT"\n'
        'tier = 1\n'
        'admitted = true\n'
        'active_implementation = "demo-pkg"\n'
        'qualification_evidence = "docs/q.md"\n'
        'outcome_evidence = "pending"\n'
        'external_provenance = "verified"\n',
        encoding="utf-8",
    )
    manifests2 = [gm.load_manifest(mod_dir / "module.toml", tmp_path)]
    entry2 = gm.evaluate_origin_entries(manifests2, tmp_path)["entries"][0]
    assert entry2["local_modifications"] is True
    assert entry2["effective_tier"] == 0
    assert "local_modifications:detected" in entry2["evidence_flags"]


def test_origin_schema_rejects_unadmitted_active_implementation(tmp_path: Path) -> None:
    mod_dir = tmp_path / "backend" / "app" / "modules" / "bad"
    mod_dir.mkdir(parents=True)
    (mod_dir / "module.toml").write_text(
        'purpose = "Bad."\nstatus = "live"\nowner = "maintainer"\n\n'
        '[audit]\npublic_case = "n/a"\nalpha_target = "meets"\nnote = ""\n\n'
        '[origin]\n'
        'slot = "tool-use"\n'
        'implementation = "bad-impl"\n'
        'version = "local"\n'
        'licence = "unverified"\n'
        'tier = 2\n'
        'admitted = false\n'
        'active_implementation = "bad-impl"\n'
        'qualification_evidence = "missing"\n'
        'outcome_evidence = "pending"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="cannot be active when admitted=false"):
        gm.load_manifest(mod_dir / "module.toml", tmp_path)


def test_unmapped_capability_reported_explicitly(tmp_path: Path) -> None:
    mod_dir = tmp_path / "backend" / "app" / "modules" / "orphan_origin"
    mod_dir.mkdir(parents=True)
    (mod_dir / "module.toml").write_text(
        'purpose = "No origin."\nstatus = "live"\nowner = "maintainer"\n\n'
        '[audit]\npublic_case = "n/a"\nalpha_target = "meets"\nnote = ""\n',
        encoding="utf-8",
    )
    manifests = [gm.load_manifest(mod_dir / "module.toml", tmp_path)]
    origin = gm.evaluate_origin_entries(manifests, tmp_path)
    assert "backend/app/modules/orphan_origin" in origin["unmapped_capabilities"]
    assert "origin_manifest:missing" in origin["entries"][0]["evidence_flags"]


# --- 2. Selection vs adoption split ---


def test_adoption_rejects_unadmitted_candidate_by_tier_alone() -> None:
    # Even tier 2 cannot grant admission without battery + measured gap + win beyond 3-run noise.
    res = wr.evaluate_candidate_adoption({
        "id": "cand-t2",
        "tier": 2,
        "effective_tier": 2,
        "admitted": False,
        "battery_available": False,
        "licence": "MIT",
        "licence_checked": True,
        "cost_added": False,
    })
    assert res["eligible"] is False
    assert res["outcome"] == "WATCH"
    assert res["tier_grants_admission"] is False
    assert "missing_battery" in res["reasons"]

    vendor_only = wr.evaluate_candidate_adoption({
        "id": "cand-vendor",
        "tier": 2,
        "admitted": False,
        "battery_available": True,
        "vendor_claim_only": True,
        "measured_gap": "not measured",
        "win_beyond_noise": False,
        "licence": "Apache-2.0",
        "licence_checked": True,
        "cost_added": False,
    })
    assert vendor_only["eligible"] is False
    assert "vendor_claim_only" in vendor_only["reasons"]
    assert "missing_measured_gap" in vendor_only["reasons"]
    assert "no_win_beyond_three_run_noise" in vendor_only["reasons"]

    # Passes only once measured gap, win beyond 3-run noise, checked licence, zero added cost, and auth are recorded.
    accepted = wr.evaluate_candidate_adoption({
        "id": "cand-ok",
        "tier": 1,
        "admitted": False,
        "battery_available": True,
        "measured_gap": 0.14,
        "noise_runs": 3,
        "win_beyond_noise": True,
        "licence": "Apache-2.0",
        "licence_checked": True,
        "cost_added": False,
        "requires_install": True,
        "user_authorized": True,
    })
    assert accepted["eligible"] is True
    assert accepted["outcome"] == "TRIAL"
    assert accepted["tier_grants_admission"] is False


def test_selection_distinguishes_admitted_proven_vs_higher_tier_and_reopens_on_change() -> None:
    # Sole admitted tier-0 runs unblocked; unadmitted higher-tier candidate is rejected.
    sole = wr.select_slot_implementation(
        "search-memory",
        [
            {"id": "internal-fts", "admitted": True, "available": True, "effective_tier": 0, "version": "1.0"},
            {"id": "new-vendor", "admitted": False, "available": True, "effective_tier": 2, "version": "2.0"},
        ],
    )
    assert sole["status"] == "ok"
    assert sole["selected"]["id"] == "internal-fts"
    assert sole["selected_count"] == 1
    assert sole["selection_reason"] == "sole_admitted_tier0"
    assert sole["rejected_unadmitted"][0]["id"] == "new-vendor"

    # Best proven admitted wins even over higher unmeasured tier.
    proven = wr.select_slot_implementation(
        "calculation-engines",
        [
            {"id": "a", "admitted": True, "available": True, "effective_tier": 0, "proven_win": True, "battery_score": 0.92},
            {"id": "b", "admitted": True, "available": True, "effective_tier": 2, "proven_win": False},
        ],
    )
    assert proven["selected"]["id"] == "a"
    assert proven["selection_reason"] == "best_proven"

    # Without comparative evidence, higher effective tier activates and queues deduplicated comparison.
    unproven = wr.select_slot_implementation(
        "machines",
        [
            {"id": "low", "admitted": True, "available": True, "effective_tier": 0, "version": "1.0"},
            {"id": "high", "admitted": True, "available": True, "effective_tier": 2, "version": "3.0"},
        ],
    )
    assert unproven["selected"]["id"] == "high"
    assert len(unproven["enqueued"]) == 1
    again = wr.select_slot_implementation(
        "machines",
        [
            {"id": "low", "admitted": True, "available": True, "effective_tier": 0, "version": "1.0"},
            {"id": "high", "admitted": True, "available": True, "effective_tier": 2, "version": "3.0"},
        ],
        comparison_queue=unproven["comparison_queue"],
    )
    assert again["enqueued"] == []
    assert len(again["comparison_queue"]) == 1

    # Settled/negative entry reopens on version change.
    settled_queue = [{
        "capability_slot": "machines",
        "candidate_id": "low",
        "version": "1.0",
        "active_version": "3.0",
        "active_outcome": "pending",
        "candidate_outcome": "drop",
        "status": "settled",
    }]
    reopened = wr.select_slot_implementation(
        "machines",
        [
            {"id": "low", "admitted": True, "available": True, "effective_tier": 0, "version": "1.1"},
            {"id": "high", "admitted": True, "available": True, "effective_tier": 2, "version": "3.0"},
        ],
        comparison_queue=settled_queue,
    )
    assert len(reopened["reopened"]) == 1
    assert reopened["reopened"][0]["status"] == "reopened"

    # Zero admitted available rejected cleanly.
    zero = wr.select_slot_implementation("research-office", [{"id": "new", "admitted": False, "available": True}])
    assert zero["status"] == "error"
    assert zero["error"] == "zero_targets"
    assert zero["selected"] is None


# --- 3. Single-target boundaries & dispatch authority ---


def test_single_target_boundaries_reject_zero_and_multiple() -> None:
    with pytest.raises(ValueError, match="zero_targets"):
        wr.assert_single_target([], boundary="test_boundary")
    with pytest.raises(ValueError, match="multiple_targets"):
        wr.assert_single_target(["a", "b"], boundary="test_boundary")
    assert wr.assert_single_target(["only"], boundary="test_boundary") == "only"

    with pytest.raises(ValueError, match="zero_targets"):
        wr.launch_command([])
    with pytest.raises(ValueError, match="multiple_targets"):
        wr.launch_command([wr.MODELS[0], wr.MODELS[1]])

    assert wr.refuse_model_authority_mutation("switch_active", actor="model")["allowed"] is False
    assert wr.refuse_model_authority_mutation("admit_candidate", actor="hermes")["allowed"] is False
    assert wr.refuse_model_authority_mutation("switch_active", actor="maintainer")["allowed"] is True


# --- 4. Exclusive-subscription CLI exception gate (all slots, fail closed) ---


def test_exclusive_subscription_cli_gate_across_slots_and_fail_closed() -> None:
    now = datetime(2026, 12, 31, 9, 0, tzinfo=UTC)
    derived = [
        {"slot": "scientific-reasoning", "program": "adapter:OpenAICompatAdapter", "via_worker_routing": False},
        {"slot": "scientific-reasoning", "program": "binary:agent-relay", "via_worker_routing": False},
    ]
    base_proposal = {
        "cli": "special-cli",
        "capability_slot": "scientific-reasoning",
        "subscription": "sub-exclusive-x",
        "wrapper_derivation_complete": True,
        "official_docs": "https://example.org/docs/exclusive-cli",
        "official_docs_status": "verified",
        "official_docs_proves_exclusive": True,
        "program_reachability": {
            "adapter:OpenAICompatAdapter": False,
            "binary:agent-relay": False,
        },
        "real_call_proof": {
            "succeeded": True,
            "subscription": "sub-exclusive-x",
            "at": (now - timedelta(days=5)).isoformat(),
        },
    }
    ok = wr.check_exclusive_subscription_exception(
        base_proposal, derived_programs=derived, requested_subscription="sub-exclusive-x", now=now
    )
    assert ok["accepted"] is True
    assert ok["restricted_to_subscription"] == "sub-exclusive-x"

    # Reject outside exclusive subscription / general workload.
    wrong_sub = wr.check_exclusive_subscription_exception(
        base_proposal, derived_programs=derived, requested_subscription="other-sub", now=now
    )
    assert wrong_sub["accepted"] is False
    assert "outside_exclusive_subscription" in wrong_sub["reasons"]

    general = wr.check_exclusive_subscription_exception(
        base_proposal,
        derived_programs=derived,
        requested_subscription="sub-exclusive-x",
        requested_workload="general",
        now=now,
    )
    assert general["accepted"] is False
    assert "outside_exclusive_subscription_workload" in general["reasons"]

    # Reject when another derived program (outside worker_routing) can reach it.
    reachable = {
        **base_proposal,
        "program_reachability": {"adapter:OpenAICompatAdapter": True, "binary:agent-relay": False},
    }
    res_reach = wr.check_exclusive_subscription_exception(
        reachable, derived_programs=derived, requested_subscription="sub-exclusive-x", now=now
    )
    assert res_reach["accepted"] is False
    assert "other_program_can_reach:adapter:OpenAICompatAdapter" in res_reach["reasons"]

    # Fail closed on unknown/missing/stale evidence or model-to-subscription binding.
    stale = {
        **base_proposal,
        "real_call_proof": {
            "succeeded": True,
            "subscription": "sub-exclusive-x",
            "at": (now - timedelta(days=120)).isoformat(),
        },
        "official_docs_status": "unknown",
        "model_subscription_binding": {"model-a": "sub-exclusive-x"},
        "program_reachability": {"adapter:OpenAICompatAdapter": "unknown", "binary:agent-relay": False},
    }
    res_stale = wr.check_exclusive_subscription_exception(
        stale, derived_programs=derived, requested_subscription="sub-exclusive-x", now=now
    )
    assert res_stale["accepted"] is False
    assert "real_call_proof_stale" in res_stale["reasons"]
    assert "official_docs_exclusivity_unproven" in res_stale["reasons"]
    assert "model_to_subscription_binding_forbidden" in res_stale["reasons"]
    assert "program_reachability_unknown:adapter:OpenAICompatAdapter" in res_stale["reasons"]


# --- 5. Weekly tier-0 alternative search & query safety ---


def test_tier0_weekly_search_cadence_negative_findings_dedup_and_query_safety(tmp_path: Path) -> None:
    state_path = tmp_path / "search-state.json"
    now = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
    caps = [
        {"path": "mod_t2", "slot": "calculation-engines", "effective_tier": 2, "version": "1.0"},
        {"path": "mod_t1", "slot": "search-memory", "effective_tier": 1, "version": "1.0"},
        {"path": "mod_t0_empty", "slot": "research-office", "effective_tier": 0, "version": "local"},
        {"path": "mod_t0_found", "slot": "tool-use", "effective_tier": 0, "version": "local"},
    ]
    calls: list[dict[str, str]] = []

    def fake_search(query: dict[str, str], sources: list[str]) -> dict[str, object]:
        calls.append(query)
        if query["slot"] == "research-office":
            return {"candidates": [], "negative_reason": "no_open_battery_match"}
        return {
            "candidates": [
                {"id": "open-tool-x", "version": "0.9.0", "source": "openrouter_public", "outcome": "pending"},
                {"id": "open-tool-x", "version": "0.9.0", "source": "openrouter_public", "outcome": "pending"},
            ]
        }

    first = t0.run_weekly_tier0_search(caps, state_path=state_path, search_fn=fake_search, now=now)
    assert first["skipped_tier"] == ["mod_t2", "mod_t1"]
    assert first["checked"] == ["mod_t0_empty", "mod_t0_found"]
    assert len(first["new_negative_findings"]) == 1
    assert first["new_negative_findings"][0]["reason"] == "no_open_battery_match"
    assert first["queued_count"] == 1
    assert len(first["comparison_queue"]) == 1

    # Inside 7-day cadence: skip both tier-0 capabilities.
    inside = t0.run_weekly_tier0_search(
        caps, state_path=state_path, search_fn=fake_search, now=now + timedelta(days=3)
    )
    assert inside["checked"] == []
    assert set(inside["skipped_cadence"]) == {"mod_t0_empty", "mod_t0_found"}

    # After 7 days: runs again; retryable error does not raise.
    def failing_search(query: dict[str, str], sources: list[str]) -> dict[str, object]:
        raise TimeoutError("transient")

    after = t0.run_weekly_tier0_search(
        caps, state_path=state_path, search_fn=failing_search, now=now + timedelta(days=8)
    )
    assert len(after["errors"]) == 2
    assert all(e["retryable"] is True for e in after["errors"])

    # Query builder rejects non-allowlisted / private / path / credential inputs.
    with pytest.raises(ValueError, match="unsafe_query_fields"):
        t0.build_public_query({"slot": "tool-use", "capability_purpose": "tool routing", "project": "secret"})
    with pytest.raises(ValueError, match="unsafe_query_content"):
        t0.build_public_query({"slot": "tool-use", "capability_purpose": "search /home/user/repo"})
    with pytest.raises(ValueError, match="unsafe_query_content"):
        t0.build_public_query({"slot": "tool-use", "capability_purpose": "use api_key sk-12345"})
    with pytest.raises(ValueError, match="tier0_search_requires_zero_paid_budget"):
        t0.run_weekly_tier0_search(caps, state_path=state_path, cost_budget=1.0, now=now)


# --- 6. Read-only runtime API projection ---


def test_capability_origin_route_returns_three_planes(tmp_path: Path, monkeypatch) -> None:
    from app.modules.coding import runtime_routes

    monkeypatch.setenv("JARVISOS_TIER0_SEARCH_STATE", str(tmp_path / "absent.json"))
    app = FastAPI()
    app.include_router(runtime_routes.router)
    with TestClient(app) as client:
        resp = client.get("/api/coding/capability-origin?include_host_local=false")
    assert resp.status_code == 200
    body = resp.json()
    assert body["schema"] == "capability-origin.v1"
    assert body["deterministic_repo"]["plane"] == "deterministic_repo"
    assert body["deterministic_repo"]["unmapped_radar_slots"] == []
    assert body["host_local"]["checked_in_ci"] is False
    assert body["mutable_search"]["checked_in_ci"] is False
    assert body["selection_boundary"]["model_can_mutate_active"] is False
