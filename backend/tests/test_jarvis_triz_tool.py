"""Tests for deterministic, read-only ``jarvis_triz`` broker tool and Hermes harness wiring."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.modules.agents.hermes import broker_mcp
from app.modules.agents.hermes.supervisor import (
    _TOOL_CAPABILITIES,
    HERMES_TOOL_ALLOWLIST,
    dispatch_tool,
)
from app.modules.agents.hermes.tool_disclosure import TOOL_AREAS, discover_tools
from app.modules.agents.hermes.triz_tool import (
    BIOMIMETIC_MECHANISMS,
    COTS_SECTORS,
    PRINCIPLES,
    dispatch_triz_tool,
    run_triz,
)
from app.modules.agents.hermes.ways import CONVERSATION_RULES, WAYS
from app.modules.agents.hermes.worker_shim import ADMITTED_TOOLS
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall

EXPECTED_PRINCIPLE_IDS = (
    "separation",
    "free_resources",
    "ideal_final_result",
    "inversion",
    "dynamicity",
    "preliminary_action",
    "harm_to_benefit",
    "segmentation_scale",
    "mechanical_substitution",
    "intermediary_sacrificial",
    "local_quality_asymmetry",
    "nine_windows",
)

SESSION = AgentSessionRef(
    jarvis_thread_id="thread-triz",
    hermes_session_id="hermes-triz",
    profile_id="isaac",
    workspace_id="ws-triz",
    generation=1,
    upstream_revision="rev-triz",
)


def _call(arguments: dict[str, object], *, session_ref: AgentSessionRef | None = SESSION) -> StructuredToolCall:
    now = datetime.now(UTC)
    return StructuredToolCall(
        call_id="triz-1",
        capability_id="jarvis.triz",
        grant_id="session-turn",
        correlation_id="triz-1",
        session_ref=session_ref,
        arguments=arguments,
        requested_at=now,
        deadline_at=now + timedelta(seconds=30),
    )


def test_principles_unfiltered_returns_all_twelve_in_canonical_order() -> None:
    assert tuple(item["id"] for item in PRINCIPLES) == EXPECTED_PRINCIPLE_IDS
    result = run_triz()
    assert result["mode"] == "principles"
    assert result["filtered"] is False
    assert result["count"] == 12
    assert [item["id"] for item in result["principles"]] == list(EXPECTED_PRINCIPLE_IDS)
    assert result["top_matches"] == []
    assert "qualitative_field_check" in result
    assert result["qualitative_field_check"]["questions"]


def test_principles_ranking_is_deterministic_and_never_drops_entries() -> None:
    first = run_triz(
        mode="principles",
        improving="corrosion durability",
        worsening="cost maintenance",
        problem="protect housing from wear using sacrificial anode or liner",
    )
    second = run_triz(
        mode="principles",
        improving="corrosion durability",
        worsening="cost maintenance",
        problem="protect housing from wear using sacrificial anode or liner",
    )
    assert first == second
    assert first["filtered"] is True
    assert first["count"] == 12
    assert len(first["principles"]) == 12
    assert set(item["id"] for item in first["principles"]) == set(EXPECTED_PRINCIPLE_IDS)
    assert first["principles"][0]["id"] == "intermediary_sacrificial"
    assert "intermediary_sacrificial" in first["top_matches"]
    assert first["principles"][0]["score"] > first["principles"][-1]["score"]


def test_principles_ranking_handles_italian_engineering_terms_and_unmatched_query() -> None:
    it_ranked = run_triz(problem="precarico preventivo contro fatica e perdita di tenuta")
    assert it_ranked["principles"][0]["id"] == "preliminary_action"

    unmatched = run_triz(problem="xyzzy qqqq")
    assert unmatched["filtered"] is True
    assert unmatched["top_matches"] == []
    assert [item["id"] for item in unmatched["principles"]] == list(EXPECTED_PRINCIPLE_IDS)
    assert "note" in unmatched


def test_nine_windows_returns_full_three_by_three_scaffold() -> None:
    result = run_triz(
        mode="nine_windows",
        system="plate heat exchanger",
        problem="pressure drop growth due to deposits",
    )
    assert result["mode"] == "nine_windows"
    assert result["axes"]["levels"] == ["subsystem", "system", "supersystem"]
    assert result["axes"]["times"] == ["before", "during", "after"]
    matrix = result["matrix"]
    for level in ("subsystem", "system", "supersystem"):
        assert set(matrix[level]) == {"before", "during", "after"}
        for time_key in ("before", "during", "after"):
            cell = matrix[level][time_key]
            assert "plate heat exchanger" in cell["question"] or "pressure drop growth" in cell["question"]
            assert cell["check"]
    assert "qualitative_field_check" in result


@pytest.mark.parametrize("verb", ["clean", "mix", "seal", "cool", "support", "separate", "damp"])
def test_cross_domain_covers_core_verbs_with_cots_and_biomimetics(verb: str) -> None:
    result = run_triz(mode="cross_domain", function=verb)
    assert result["mode"] == "cross_domain"
    assert result["matched_function"] == verb
    assert len(result["analogies"]) == 1
    analogy = result["analogies"][0]
    assert analogy["function"] == verb
    assert analogy["cots_analogies"]
    assert analogy["biomimetic_mechanisms"]
    assert analogy["suggested_principles"]
    assert analogy["physical_field_check"]
    assert {s["sector"] for s in result["sectors"]} == {
        "irrigation",
        "marine_hardware",
        "hvac",
        "medical_fluidics",
        "food_grade_processing",
    }
    assert {m["id"] for m in result["biomimetic_mechanisms"]} == {
        "surface_micro_texture",
        "compliant_structure",
        "passive_flow_guidance",
        "passive_thermal_buoyancy",
    }


def test_cross_domain_aliases_and_unfiltered_overview() -> None:
    aliased = run_triz(mode="cross_domain", function="biofouling")
    assert aliased["matched_function"] == "clean"
    assert aliased["analogies"][0]["function"] == "clean"

    italian = run_triz(mode="cross_domain", function="smorzamento")
    assert italian["matched_function"] == "damp"

    unfiltered = run_triz(mode="cross_domain")
    assert unfiltered["matched_function"] is None
    assert len(unfiltered["analogies"]) == 7
    assert len(COTS_SECTORS) == 5
    assert len(BIOMIMETIC_MECHANISMS) == 4


def test_frontier_brief_produces_three_line_pure_physics_template() -> None:
    clean = run_triz(
        mode="frontier_brief",
        problem="passive heat rejection under intermittent fouling",
        improving="heat transfer rate",
        worsening="pressure drop and cleaning effort",
        constraints="low velocity flow, wide temperature swings",
    )
    assert clean["mode"] == "frontier_brief"
    assert len(clean["lines"]) == 3
    assert clean["template"].count("\n") == 2
    assert clean["contains_numeric_values"] is False
    assert clean["suggested_principles"]
    assert "no private geometry" in clean["lines"][1]

    with_nums = run_triz(
        mode="frontier_brief",
        problem="reduce pressure drop from 45 kPa in 12 mm tube",
    )
    assert with_nums["contains_numeric_values"] is True
    assert "2x" in with_nums["privacy_note"]


def test_dispatch_triz_tool_and_supervisor_dispatch() -> None:
    ok_result, err = dispatch_triz_tool(_call({"mode": "principles", "improving": "buoyancy"}))
    assert err == ""
    assert ok_result is not None and ok_result["count"] == 12

    denied, denied_err = dispatch_triz_tool(_call({"mode": "principles"}, session_ref=None))
    assert denied is None and denied_err == "capability_denied"

    bad_mode, bad_mode_err = dispatch_triz_tool(_call({"mode": "unknown"}))
    assert bad_mode is None and bad_mode_err == "invalid_arguments"

    extra_arg, extra_err = dispatch_triz_tool(_call({"mode": "principles", "bogus": "x"}))
    assert extra_arg is None and extra_err == "invalid_arguments"

    non_str, non_str_err = dispatch_triz_tool(_call({"mode": "principles", "problem": 42}))
    assert non_str is None and non_str_err == "invalid_arguments"

    for args in (
        {"mode": "principles", "improving": "buoyancy"},
        {"mode": "nine_windows", "system": "pump"},
        {"mode": "cross_domain", "function": "cool"},
        {"mode": "frontier_brief", "problem": "passive cooling under fouling"},
    ):
        sup_result = dispatch_tool(_call(args), live_grants={})
        assert sup_result.status == "succeeded"
        assert sup_result.error_code is None
        assert sup_result.result is not None and sup_result.result["mode"] == args["mode"]


def test_broker_disclosure_ways_and_zero_conversation_bloat() -> None:
    listed = broker_mcp._reply({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert listed is not None
    triz_schema = next(tool for tool in listed["result"]["tools"] if tool["name"] == "jarvis_triz")
    assert triz_schema["description"].count(".") == 1
    assert set(triz_schema["inputSchema"]["properties"]["mode"]["enum"]) == {
        "principles",
        "nine_windows",
        "cross_domain",
        "frontier_brief",
    }
    assert triz_schema["inputSchema"]["additionalProperties"] is False

    assert _TOOL_CAPABILITIES["jarvis_triz"] == "jarvis.triz"
    assert _TOOL_CAPABILITIES["mcp__jarvis__jarvis_triz"] == "jarvis.triz"
    assert {"jarvis_triz", "mcp__jarvis__jarvis_triz"} <= HERMES_TOOL_ALLOWLIST
    assert {"jarvis_triz", "mcp__jarvis__jarvis_triz"} <= ADMITTED_TOOLS
    assert "jarvis_triz" in TOOL_AREAS["physics_calc"]["tools"]

    payload, unlocked = discover_tools(broker_mcp._TOOLS, query="triz")
    assert unlocked == {"jarvis_triz"}
    assert [item["name"] for item in payload["tools"]] == ["jarvis_triz"]

    assert "triz" in WAYS["explore"].tools
    assert "triz" in WAYS["brainstorm"].tools
    assert "triz" not in WAYS["advice"].tools
    assert "triz" not in WAYS["deep_research"].tools
    assert "triz" not in CONVERSATION_RULES.lower()
