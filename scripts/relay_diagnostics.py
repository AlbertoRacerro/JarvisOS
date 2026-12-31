#!/usr/bin/env python3
"""Bounded, read-only Linux Relay liveness evidence; never cancel or retry work.

Only process metadata and explicitly selected journal metadata are inspected.
CPU activity and changed metadata are observations, not proof of useful work.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from itertools import pairwise
from pathlib import Path
from typing import Any

IO_FIELDS = ("rchar", "wchar", "read_bytes", "write_bytes")
CRITICAL_MEM_AVAILABLE_RATIO = 0.08
CRITICAL_LOAD_RATIO = 2.0
STARVATION_UTILIZATION_RATIO = 0.5
IO_WAIT_DOMINANT_RATIO = 0.5


def apply_low_priority(increment: int = 10) -> int | None:
    """Lower observer scheduling priority (best-effort ``os.nice(10)``); never raises."""
    if not hasattr(os, "nice"):
        return None
    try:
        return os.nice(increment)
    except OSError:
        return None


def parse_cpu_list(spec: str) -> int | None:
    """Count distinct logical CPUs in a Linux cpulist string such as ``0-3,6,8-9``."""
    cleaned = spec.strip()
    if not cleaned:
        return None
    cpus: set[int] = set()
    for part in cleaned.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            bounds = token.split("-", 1)
            try:
                lo, hi = int(bounds[0]), int(bounds[1])
            except ValueError:
                return None
            if lo < 0 or hi < lo:
                return None
            cpus.update(range(lo, hi + 1))
        else:
            try:
                cpu = int(token)
            except ValueError:
                return None
            if cpu < 0:
                return None
            cpus.add(cpu)
    return len(cpus) if cpus else None


def _read_cgroup_v2_cpu_max(
    pid: int,
    proc_root: Path = Path("/proc"),
    cgroup_root: Path = Path("/sys/fs/cgroup"),
) -> tuple[float | None, str | None]:
    """Walk the process's cgroup v2 hierarchy upward to find the nearest finite ``cpu.max`` quota/period."""
    cg_file = proc_root / str(pid) / "cgroup"
    try:
        lines = cg_file.read_text(encoding="ascii", errors="replace").splitlines()
    except OSError:
        return None, None
    rel_path: str | None = None
    for line in lines:
        parts = line.split(":", 2)
        if len(parts) == 3 and parts[0] == "0" and parts[1] == "":
            rel_path = parts[2].strip().lstrip("/")
            break
    if rel_path is None:
        return None, None
    root_norm = cgroup_root.resolve(strict=False)
    current = (root_norm / rel_path) if rel_path else root_norm
    while True:
        cpu_max_path = current / "cpu.max"
        try:
            raw = cpu_max_path.read_text(encoding="ascii", errors="replace").strip()
        except OSError:
            raw = ""
        if raw:
            tokens = raw.split()
            if len(tokens) >= 2 and tokens[0] != "max":
                try:
                    quota, period = int(tokens[0]), int(tokens[1])
                except ValueError:
                    quota, period = 0, 0
                if quota > 0 and period > 0:
                    return quota / period, str(current)
        if current == root_norm or current == current.parent:
            break
        current = current.parent
    return None, None


def _read_affinity_cores(
    pid: int,
    proc_root: Path = Path("/proc"),
    affinity_fn: Any | None = None,
) -> tuple[int | None, str | None]:
    """Read effective CPU affinity via ``os.sched_getaffinity`` or ``/proc/<pid>/status`` ``Cpus_allowed_list``."""
    getter = affinity_fn if affinity_fn is not None else getattr(os, "sched_getaffinity", None)
    if getter is not None and proc_root == Path("/proc"):
        try:
            cpus = getter(pid)
            if cpus:
                return len(cpus), "sched_getaffinity"
        except OSError:
            pass
    status_path = proc_root / str(pid) / "status"
    try:
        for line in status_path.read_text(encoding="ascii", errors="replace").splitlines():
            if line.startswith("Cpus_allowed_list:"):
                count = parse_cpu_list(line.split(":", 1)[1])
                if count is not None:
                    return count, "proc_status_cpus_allowed_list"
    except OSError:
        pass
    if getter is not None and proc_root != Path("/proc"):
        try:
            cpus = getter(pid)
            if cpus:
                return len(cpus), "sched_getaffinity"
        except OSError:
            pass
    return None, None


def effective_cpu_entitlement(
    pid: int,
    proc_root: Path = Path("/proc"),
    cgroup_root: Path = Path("/sys/fs/cgroup"),
    affinity_fn: Any | None = None,
) -> dict[str, Any]:
    """Determine effective CPU cores available to ``pid`` with explicit provenance."""
    cgroup_cores, cgroup_dir = _read_cgroup_v2_cpu_max(pid, proc_root=proc_root, cgroup_root=cgroup_root)
    affinity_cores, affinity_method = _read_affinity_cores(pid, proc_root=proc_root, affinity_fn=affinity_fn)
    if cgroup_cores is not None and affinity_cores is not None:
        effective = min(float(affinity_cores), float(cgroup_cores))
        source = "cgroup_cpu_max" if cgroup_cores <= affinity_cores else "affinity"
    elif cgroup_cores is not None:
        effective = float(cgroup_cores)
        source = "cgroup_cpu_max"
    elif affinity_cores is not None:
        effective = float(affinity_cores)
        source = "affinity"
    else:
        effective = None
        source = "unavailable"
    return {
        "entitlement_source": source,
        "effective_cores": round(effective, 4) if effective is not None else None,
        "cgroup_cpu_max_cores": round(cgroup_cores, 4) if cgroup_cores is not None else None,
        "cgroup_cpu_max_dir": cgroup_dir,
        "affinity_cores": affinity_cores,
        "affinity_method": affinity_method,
    }


def host_demand(proc_root: Path = Path("/proc"), active_jobs: int | None = None) -> dict[str, Any]:
    """Read host load average, runnable tasks, memory availability, and optional active-job count."""
    load_1m = load_5m = load_15m = None
    runnable = total_tasks = None
    try:
        tokens = (proc_root / "loadavg").read_text(encoding="ascii", errors="replace").split()
        if len(tokens) >= 4:
            load_1m, load_5m, load_15m = float(tokens[0]), float(tokens[1]), float(tokens[2])
            run_s, tot_s = tokens[3].split("/", 1)
            runnable, total_tasks = int(run_s), int(tot_s)
    except (OSError, ValueError):
        pass

    mem_total_kb = mem_available_kb = None
    try:
        for line in (proc_root / "meminfo").read_text(encoding="ascii", errors="replace").splitlines():
            if line.startswith("MemTotal:"):
                mem_total_kb = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                mem_available_kb = int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    mem_ratio = (
        round(mem_available_kb / mem_total_kb, 4)
        if mem_total_kb and mem_total_kb > 0 and mem_available_kb is not None
        else None
    )
    online_cpus: int | None = None
    try:
        online_cpus = os.cpu_count()
    except OSError:
        online_cpus = None
    return {
        "load_1m": load_1m,
        "load_5m": load_5m,
        "load_15m": load_15m,
        "runnable_tasks": runnable,
        "total_tasks": total_tasks,
        "active_jobs": active_jobs,
        "mem_total_kb": mem_total_kb,
        "mem_available_kb": mem_available_kb,
        "mem_available_ratio": mem_ratio,
        "online_cpus": online_cpus,
    }


def host_pressure_critical(
    demand: dict[str, Any] | None,
    entitlement: dict[str, Any] | None = None,
) -> tuple[bool, str | None]:
    """Return ``(True, reason)`` when host memory or CPU pressure is too high for advisory AI calls."""
    if not isinstance(demand, dict):
        return False, None
    mem_ratio = demand.get("mem_available_ratio")
    if isinstance(mem_ratio, (int, float)) and mem_ratio < CRITICAL_MEM_AVAILABLE_RATIO:
        return True, "critical_memory_pressure"
    load_1m = demand.get("load_1m")
    capacity = demand.get("online_cpus")
    if not isinstance(capacity, (int, float)) or capacity <= 0:
        capacity = (entitlement or {}).get("effective_cores")
    if (
        isinstance(load_1m, (int, float))
        and isinstance(capacity, (int, float))
        and capacity > 0
        and load_1m >= capacity * CRITICAL_LOAD_RATIO
    ):
        return True, "critical_cpu_pressure"
    return False, None


def assess_cpu_starvation(
    before: dict[str, Any],
    after: dict[str, Any],
    hertz: int,
    *,
    entitlement: dict[str, Any] | None = None,
    demand: dict[str, Any] | None = None,
    solver_progress_delta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare measured solver deltas against effective CPU entitlement, demand, progress, and wait state.

    Never asserts CPU starvation when entitlement or competing demand is unavailable: reports
    ``classification="inconclusive"`` and ``uncertainty="high"``.
    """
    comparison = compare(before, after, hertz)
    interval_s = float(comparison.get("interval_s") or 0.0)
    ent = entitlement if isinstance(entitlement, dict) else {"entitlement_source": "unavailable", "effective_cores": None}
    ent_source = str(ent.get("entitlement_source") or "unavailable")
    if ent_source not in ("cgroup_cpu_max", "affinity", "unavailable"):
        ent_source = "unavailable"
    effective_cores = ent.get("effective_cores")
    has_entitlement = ent_source != "unavailable" and isinstance(effective_cores, (int, float)) and effective_cores > 0

    dem = demand if isinstance(demand, dict) else {}
    load_1m = dem.get("load_1m")
    runnable = dem.get("runnable_tasks")
    active_jobs = dem.get("active_jobs")
    has_demand = isinstance(load_1m, (int, float)) and isinstance(runnable, (int, float))

    if comparison.get("classification") == "exited_or_identity_changed":
        return {
            "classification": "inconclusive",
            "starvation_suspected": False,
            "entitlement_source": ent_source,
            "effective_cores": effective_cores,
            "uncertainty": "high",
            "reason": "exited_or_identity_changed",
            "interval_s": interval_s,
            "measured_cores": None,
            "utilization_ratio": None,
            "runnable_thread_count": 0,
            "io_wait_thread_count": 0,
            "wchan_counts": {},
            "forward_progress_observed": False,
            "competing_demand": dem,
        }

    # Aggregate root + descendant deltas and thread wait states.
    deltas: list[dict[str, Any]] = []
    if isinstance(comparison.get("root_delta"), dict):
        deltas.append(comparison["root_delta"])
    for item in comparison.get("descendant_deltas") or ():
        if isinstance(item, dict) and not item.get("identity_changed"):
            deltas.append(item)

    total_ticks = sum(int(item.get("cpu_ticks_delta") or 0) for item in deltas)
    measured_cores = (total_ticks / hertz / interval_s) if (hertz > 0 and interval_s > 0) else 0.0
    r_count = 0
    d_count = 0
    other_count = 0
    wchan_counts: dict[str, int] = {}
    for item in deltas:
        for thread in item.get("threads") or ():
            st = str(thread.get("state") or "")
            if st == "R":
                r_count += 1
            elif st == "D":
                d_count += 1
            else:
                other_count += 1
            wchan = thread.get("wchan")
            if isinstance(wchan, str) and wchan and wchan != "0":
                wchan_counts[wchan] = wchan_counts.get(wchan, 0) + 1

    # Forward progress: either explicit solver progress (iterations / simulated time) or changed journals.
    iter_delta = 0.0
    sim_time_delta = 0.0
    if isinstance(solver_progress_delta, dict):
        raw_iter = solver_progress_delta.get("iterations_delta")
        raw_sim = solver_progress_delta.get("sim_time_delta")
        if isinstance(raw_iter, (int, float)):
            iter_delta = float(raw_iter)
        if isinstance(raw_sim, (int, float)):
            sim_time_delta = float(raw_sim)
    changed_journals = list(comparison.get("changed_journals") or ())
    forward_progress = iter_delta > 0 or sim_time_delta > 0 or bool(changed_journals)

    total_threads = r_count + d_count + other_count
    d_ratio = (d_count / total_threads) if total_threads > 0 else 0.0
    utilization_ratio = (
        round(measured_cores / float(effective_cores), 4)
        if has_entitlement and effective_cores is not None
        else None
    )

    if not has_entitlement or not has_demand:
        uncertainty = "high"
        missing_parts = []
        if not has_entitlement:
            missing_parts.append("entitlement_unavailable")
        if not has_demand:
            missing_parts.append("demand_unavailable")
        return {
            "classification": "inconclusive",
            "starvation_suspected": False,
            "entitlement_source": ent_source,
            "effective_cores": effective_cores,
            "uncertainty": uncertainty,
            "reason": ",".join(missing_parts),
            "interval_s": interval_s,
            "measured_cores": round(measured_cores, 4),
            "utilization_ratio": utilization_ratio,
            "runnable_thread_count": r_count,
            "io_wait_thread_count": d_count,
            "wchan_counts": wchan_counts,
            "forward_progress_observed": forward_progress,
            "changed_journals_count": len(changed_journals),
            "iterations_delta": iter_delta,
            "sim_time_delta": sim_time_delta,
            "competing_demand": dem,
        }

    # Both entitlement and host demand are present.
    assert effective_cores is not None and load_1m is not None and runnable is not None
    uncertainty = "low" if isinstance(active_jobs, int) else "medium"
    competing = (
        load_1m > float(effective_cores)
        or runnable > float(effective_cores)
        or (isinstance(active_jobs, int) and active_jobs > 1)
    )
    if d_count > 0 and d_ratio >= IO_WAIT_DOMINANT_RATIO and d_count >= r_count:
        classification = "io_wait_dominant"
        suspected = False
        reason = "threads_in_uninterruptible_io_wait"
    elif forward_progress:
        classification = "progress_observed"
        suspected = False
        reason = "solver_or_journal_progress_observed"
    elif (
        utilization_ratio is not None
        and utilization_ratio < STARVATION_UTILIZATION_RATIO
        and competing
        and r_count > 0
    ):
        classification = "cpu_starvation_suspected"
        suspected = True
        reason = "low_cpu_relative_to_entitlement_with_contention_and_no_progress"
    elif utilization_ratio is not None and utilization_ratio < STARVATION_UTILIZATION_RATIO and competing:
        classification = "inconclusive"
        suspected = False
        uncertainty = "high" if uncertainty != "high" else uncertainty
        reason = "low_cpu_with_contention_but_no_runnable_wait_evidence"
    else:
        classification = "healthy"
        suspected = False
        reason = "within_entitlement_or_no_contention"

    return {
        "classification": classification,
        "starvation_suspected": suspected,
        "entitlement_source": ent_source,
        "effective_cores": round(float(effective_cores), 4),
        "uncertainty": uncertainty,
        "reason": reason,
        "interval_s": interval_s,
        "measured_cores": round(measured_cores, 4),
        "utilization_ratio": utilization_ratio,
        "runnable_thread_count": r_count,
        "io_wait_thread_count": d_count,
        "wchan_counts": wchan_counts,
        "forward_progress_observed": forward_progress,
        "changed_journals_count": len(changed_journals),
        "iterations_delta": iter_delta,
        "sim_time_delta": sim_time_delta,
        "competing_demand": dem,
    }


def identity(pid: int, proc_root: Path = Path("/proc")) -> dict[str, Any] | None:
    try:
        fields = (proc_root / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
        return {"pid": pid, "ppid": int(fields[1]), "state": fields[0],
                "start_ticks": int(fields[19]), "cpu_ticks": int(fields[11]) + int(fields[12])}
    except (OSError, ValueError, IndexError):
        return None


def process(pid: int, proc_root: Path = Path("/proc"), deadline: float = float("inf")) -> dict[str, Any] | None:
    row = identity(pid, proc_root)
    if row is None:
        return None
    folder = proc_root / str(pid)
    row.update({"io": {}, "fds": {}, "threads": [], "children": []})
    try:
        for line in (folder / "io").read_text().splitlines():
            name, value = line.split(":", 1)
            if name in IO_FIELDS:
                row["io"][name] = int(value)
    except (OSError, ValueError):
        pass
    for fd in ("0", "1", "2"):
        try:
            row["fds"][fd] = os.readlink(folder / "fd" / fd)
        except OSError:
            row["fds"][fd] = None
    try:
        tasks = list((folder / "task").iterdir())
    except OSError:
        tasks = []
    for task in tasks:
        if time.monotonic() >= deadline:
            row["incomplete"] = True
            break
        thread = identity(int(task.name), folder / "task")
        if thread is None:
            continue
        try:
            thread["wchan"] = (task / "wchan").read_text().strip()
        except OSError:
            thread["wchan"] = None
        row["threads"].append(thread)
        try:
            row["children"].extend(int(value) for value in (task / "children").read_text().split())
        except (OSError, ValueError):
            pass
    row["children"] = sorted(set(row["children"]))
    # Do not combine metadata from a reused PID or a process that exited mid-read.
    after = identity(pid, proc_root)
    return row if after and after["start_ticks"] == row["start_ticks"] else None


def journal_metadata(path: Path) -> dict[str, Any]:
    row: dict[str, Any] = {"path": str(path)}
    try:
        stat = path.stat()
        row.update({"exists": True, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
                    "device": stat.st_dev, "inode": stat.st_ino})
    except OSError:
        row["exists"] = False
    return row


def snapshot(pid: int, journals: list[Path], proc_root: Path = Path("/proc"),
             deadline: float = float("inf")) -> dict[str, Any]:
    started = time.monotonic()
    root = process(pid, proc_root, deadline)
    descendants = []
    seen = {pid}
    pending = list(root["children"]) if root else []
    while pending and time.monotonic() < deadline:
        child = pending.pop()
        if child in seen:
            continue
        seen.add(child)
        row = process(child, proc_root, deadline)
        if row:
            descendants.append(row)
            pending.extend(row["children"])
    ancestry = []
    parent = root["ppid"] if root else 0
    while parent > 0 and parent not in seen and len(ancestry) < 32 and time.monotonic() < deadline:
        seen.add(parent)
        row = identity(parent, proc_root)
        if row is None:
            break
        ancestry.append(row)
        parent = row["ppid"]
    metadata = []
    for path in journals:
        if time.monotonic() >= deadline:
            break
        metadata.append(journal_metadata(path))
    return {"monotonic_s": started, "root": root, "ancestry": ancestry,
            "descendants": descendants, "journals": metadata,
            "incomplete": time.monotonic() >= deadline or bool(root and root.get("incomplete"))}


def delta(before: dict[str, Any], after: dict[str, Any], seconds: float, hertz: int) -> dict[str, Any]:
    same = before["pid"] == after["pid"] and before["start_ticks"] == after["start_ticks"]
    if not same:
        return {"pid": after["pid"], "identity_changed": True}
    io = {key: max(0, after["io"][key] - before["io"][key])
          for key in IO_FIELDS if key in before["io"] and key in after["io"]}
    old_threads = {(row["pid"], row["start_ticks"]): row for row in before["threads"]}
    threads = []
    for row in after["threads"]:
        old = old_threads.get((row["pid"], row["start_ticks"]))
        threads.append({"tid": row["pid"], "start_ticks": row["start_ticks"], "state": row["state"],
                        "wchan": row["wchan"], "cpu_percent": round(
                            100 * max(0, row["cpu_ticks"] - old["cpu_ticks"]) / hertz / seconds, 3
                        ) if old else None})
    ticks = max(0, after["cpu_ticks"] - before["cpu_ticks"])
    return {"pid": after["pid"], "start_ticks": after["start_ticks"], "cpu_ticks_delta": ticks,
            "cpu_percent": round(100 * ticks / hertz / seconds, 3), "io_delta": io, "threads": threads}


def compare(before: dict[str, Any], after: dict[str, Any], hertz: int) -> dict[str, Any]:
    seconds = max(after["monotonic_s"] - before["monotonic_s"], 0.000001)
    old, new = before["root"], after["root"]
    result: dict[str, Any] = {"interval_s": round(seconds, 6), "root_delta": None, "descendant_deltas": [],
                              "changed_journals": [], "new_descendants": []}
    if old is None or new is None or (old["pid"], old["start_ticks"]) != (new["pid"], new["start_ticks"]):
        return dict(result, classification="exited_or_identity_changed")
    result["root_delta"] = delta(old, new, seconds, hertz)
    old_children = {(row["pid"], row["start_ticks"]): row for row in before["descendants"]}
    active = False
    for row in after["descendants"]:
        previous = old_children.get((row["pid"], row["start_ticks"]))
        if previous is None:
            result["new_descendants"].append({"pid": row["pid"], "start_ticks": row["start_ticks"]})
            active = True
        else:
            change = delta(previous, row, seconds, hertz)
            result["descendant_deltas"].append(change)
            active |= change["cpu_ticks_delta"] > 0 or any(change["io_delta"].values())
    old_journals = {row["path"]: row for row in before["journals"]}
    for row in after["journals"]:
        if row["exists"] and old_journals.get(row["path"]) != row:
            result["changed_journals"].append(row["path"])
    result["classification"] = (
        "observed_journal_progress" if result["changed_journals"] else
        "observed_descendant_activity" if active else "no_observed_progress_requires_investigation"
    )
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--journal", type=Path, action="append", default=[])
    parser.add_argument("--interval", type=float, default=1)
    parser.add_argument("--samples", type=int, default=2)
    parser.add_argument("--cgroup-root", type=Path, default=Path("/sys/fs/cgroup"))
    parser.add_argument("--active-jobs", type=int, default=None)
    parser.add_argument("--check-starvation", action="store_true")
    args = parser.parse_args(argv)
    if args.pid <= 0 or not 0.1 <= args.interval <= 10 or not 2 <= args.samples <= 6:
        parser.error("PID must be positive; interval must be 0.1..10; samples must be 2..6")
    if args.active_jobs is not None and args.active_jobs < 0:
        parser.error("active-jobs must be non-negative")
    if not Path("/proc/self/stat").exists():
        parser.error("Linux /proc is required")
    nice_value = apply_low_priority(10)
    started = time.monotonic()
    deadline = started + 60
    snapshots = [snapshot(args.pid, args.journal, deadline=deadline)]
    for _ in range(args.samples - 1):
        remaining = deadline - time.monotonic()
        if remaining <= args.interval:
            break
        time.sleep(args.interval)
        snapshots.append(snapshot(args.pid, args.journal, deadline=deadline))
    hertz = os.sysconf("SC_CLK_TCK")
    intervals = [compare(a, b, hertz) for a, b in pairwise(snapshots)]
    entitlement = effective_cpu_entitlement(args.pid, cgroup_root=args.cgroup_root)
    demand = host_demand(active_jobs=args.active_jobs)
    pressure_critical, pressure_reason = host_pressure_critical(demand, entitlement)
    output: dict[str, Any] = {
        "schema": "relay_diagnostics.v1",
        "pid": args.pid,
        "hertz": hertz,
        "observer_nice": nice_value,
        "elapsed_s": round(time.monotonic() - started, 6),
        "entitlement": entitlement,
        "host_demand": demand,
        "host_pressure_critical": pressure_critical,
        "host_pressure_reason": pressure_reason,
        "snapshots": snapshots,
        "intervals": intervals,
        "sampling_deadline_s": 60,
        "limits": "Metadata only. Activity does not prove useful progress; no observed progress does not prove a stall. "
                  "CPU alone never authorizes termination. No signals, retries, or recovery actions are performed. "
                  "Sampling stops at its deadline; individual kernel/filesystem reads can be delayed externally.",
    }
    if args.check_starvation:
        output["starvation"] = [
            assess_cpu_starvation(a, b, hertz, entitlement=entitlement, demand=demand)
            for a, b in pairwise(snapshots)
        ]
    print(json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
