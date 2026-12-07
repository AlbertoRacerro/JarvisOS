# 451 — Count repeated empty or failed tool calls as no progress

Status: in_review
Depends on: 433, 446

## Goal

Stop the Hermes answer loop from issuing dozens of fruitless tool calls with slightly varied arguments when the same tool repeatedly returns empty, unavailable, blocked, or failed results.

## Why

- Directive `L20261207074652-501e` (§2, §5): during long-chain web evaluation (`lc_web_water_viscosity_pump_chain`), the local model ran 36–45 `jarvis_web_search` calls in one turn. The Spec 433 no-progress detector (`worker_shim.py`) only tracks exact repeated `call_key` (`tool_name:canonical_args`), so varying the query string slightly reset `consecutive_repeat_calls` to `0` on every call and allowed the burst to continue until timeout or runaway ceiling, likely aggravating SearXNG engine rate-limiting.
- Spec 446 (#497) already updated `web_search_tool.py` to report suspended SearXNG engines as `status: "unavailable"` instead of `"empty"`, but the worker loop still needs to treat repeated empty/failed/unavailable outcomes from the same tool as no progress even when arguments differ.
- The optional identical-query cache was dropped: a cache hit before `execute_web_search` would skip the per-call dynamic Zone C outbound query guard, and cached URLs would skip the per-call `read_page` guard.
- Risk is **high** (touches `worker_shim.py` and `supervisor.py`); per `501e` §5, this change and Spec 433 together require an independent second-session tier-3 diff review before merge.

## Code facts checked at `5cc901c3`

- `backend/app/modules/agents/hermes/worker_shim.py`:
  - `NO_PROGRESS_STALL_THRESHOLD = 3` (line 212).
  - `Worker.claim_tool_call` (lines 767–784) increments `self.consecutive_repeat_calls` only when `call_key` is already in `self.tool_results`, and resets `self.consecutive_repeat_calls = 0` on every new `call_key`.
  - `Relay.do_POST` handles `/v1/jarvis/tool` (lines 824–883), receives `tool_res = result["tool_result"]`, and stores `stored_result_text(tool_res)`.
  - `Relay.do_POST` handles `/v1/chat/completions` (lines 895–913): checks `is_stalled = getattr(worker, "consecutive_repeat_calls", 0) >= NO_PROGRESS_STALL_THRESHOLD`; when stalled, strips `tools` and `allowed_tools`, sets `metadata["reasoning_phase"] = "final"`, `metadata["stall_detected"] = True`, and appends `STALL_NOTICE_MESSAGE`.
  - `Worker.run_turn` (lines 1044–1055) resets `turn_step_count`, `turn_research_count`, `consecutive_repeat_calls`, and `tool_results`.
- `backend/app/modules/agents/hermes/supervisor.py`:
  - Line 1638 detects `is_stall_final = isinstance(frame_meta, dict) and frame_meta.get("reasoning_phase") == "final"` and strips tools, and line 1807 records `hermes.turn_guard` for `is_runaway_capped` (but does not yet record `hermes.turn_guard` for `stall_detected`).

## Scope

In scope:
1. **`worker_shim.py` empty/failed result classification and per-tool no-progress tracking**:
   - Add a pure helper `is_empty_or_failed_tool_result(tool_res: Any) -> bool`:
     - Returns `True` if `tool_res` is not a `dict`, or `tool_res.get("status")` is in `{"failed", "refused", "cancelled", "deadline_exceeded", "error", "unavailable", "blocked", "empty"}`, or `tool_res.get("error")` is truthy. The broker's non-success `StructuredToolResult` statuses carry `error_code` and no result content; status is authoritative for this classification.
     - When `payload = tool_res.get("result")` is a `dict`: returns `True` if `payload.get("status")` is in the same failure set, or `payload.get("error")` is truthy, or any collection field in `("results", "items", "hits", "matches", "entries")` is present as an empty `list` (`[]`) without a positive `count` or non-empty sibling collection.
     - Otherwise returns `False`.
   - Normalize tool names (strip leading `mcp__jarvis__` prefix) when comparing consecutive calls to the same tool.
   - Add `self.last_no_progress_tool: str | None = None` and `self.consecutive_empty_tool_calls: int = 0` to `Worker.__init__` and reset both in `Worker.run_turn`.
   - Add `Worker.record_tool_outcome(self, tool_name: str, tool_res: Any, *, is_read_plan: bool = False) -> None` (under `self.tool_results_lock`):
     - Exempt `is_read_plan` (leave counters unchanged).
     - If `is_empty_or_failed_tool_result(tool_res)`: increment `consecutive_empty_tool_calls` when `norm_tool == last_no_progress_tool`, else set `last_no_progress_tool = norm_tool` and `consecutive_empty_tool_calls = 1`.
     - Else: reset `last_no_progress_tool = None` and `consecutive_empty_tool_calls = 0`.
   - Call `worker.record_tool_outcome(tool_name, raw_tool_res, is_read_plan=is_read_plan)` in `Relay.do_POST` after receiving `tool_res` (before context compaction), and record a failed outcome (`{"status": "failed"}`) if the tool call raises before returning a result.
   - In `Relay.do_POST` before `/v1/chat/completions`, trip `is_stalled` when either `consecutive_repeat_calls >= NO_PROGRESS_STALL_THRESHOLD` or `consecutive_empty_tool_calls >= NO_PROGRESS_STALL_THRESHOLD`.
   - When `is_empty_tool_stalled`: set `metadata["stall_detected"] = True`, `metadata["stall_reason"] = "repeated_empty_or_failed_tool"`, `metadata["stalled_tool"] = worker.last_no_progress_tool`, `metadata["consecutive_empty_tool_calls"] = worker.consecutive_empty_tool_calls`, and append a clear `EMPTY_TOOL_STALL_NOTICE_MESSAGE` instructing the model to stop calling tools and answer with stated assumptions or missing-data options.
   - When `is_repeat_stalled` only: preserve `STALL_NOTICE_MESSAGE` and set `metadata["stall_reason"] = "repeated_identical_call"`.
2. **`supervisor.py` stall guard telemetry**:
   - When `is_stall_final` and `isinstance(frame_meta, dict)` and `frame_meta.get("stall_detected")`, emit `record_event("hermes.turn_guard", {"kind": "stall", "step": self.turn_step_count, "stall_reason": frame_meta.get("stall_reason"), "stalled_tool": frame_meta.get("stalled_tool")})`.

Out of scope (binding non-goals):
- Do NOT reintroduce any fixed research or tool-call budget cap (Directive `L20261205154007-9976` §1).
- Do NOT add any third-party dependency.
- Do NOT modify SearXNG host configuration, `mcp_server.py`, or the Zone C guard.

## Files likely touched

- `backend/app/modules/agents/hermes/worker_shim.py`
- `backend/app/modules/agents/hermes/supervisor.py`
- `backend/tests/test_no_progress_empty_tool_451.py` (new)
- `docs/MODULES.md` (regenerated if counts change)

## Acceptance criteria

1. 3 consecutive empty, unavailable, blocked, failed, refused, cancelled, or deadline-exceeded results from the same tool with *different* arguments trip `is_stalled` (`tools == []`, `allowed_tools == []`, `metadata["reasoning_phase"] == "final"`, `metadata["stall_detected"] is True`, `metadata["stall_reason"] == "repeated_empty_or_failed_tool"`, `metadata["stalled_tool"]` set, `EMPTY_TOOL_STALL_NOTICE_MESSAGE` appended).
2. 2 consecutive empty/failed results followed by a successful non-empty result or a different tool resets the counter and does not stall.
3. `jarvis_turn_plan` `read_plan` calls interleaved between empty tool calls do not reset the counter.
4. `Worker.run_turn` resets `consecutive_empty_tool_calls` and `last_no_progress_tool` between turns.
5. `supervisor.py` records `hermes.turn_guard` with `kind == "stall"` when `stall_detected` is True.
6. Existing `test_no_fixed_tool_caps_433.py`, `test_web_search_430.py`, and Hermes loop tests pass; `ruff`, mypy ratchet, `check_spec_status.py`, `check_doc_paths.py`, `check_architecture_enforcement.py`, and `gen_modules.py` pass.
