"""Flowsheet group-into-node and series/parallel duplication (spec 475)."""

from __future__ import annotations

import copy
import re
from typing import Any

from app.modules.process_stack.draft_models import (
    ID_PATTERN,
    MAX_OBJECTS,
    TAG_PATTERN,
    DuplicateGroup,
    GroupUnits,
    StudioPinError,
    ToggleGroupCollapsed,
    UngroupUnits,
    spec_for,
)

_ID_RE = re.compile(ID_PATTERN)
_TAG_RE = re.compile(TAG_PATTERN)


def _draft_error(code: str, message: str, **detail: Any) -> Exception:
    from app.modules.process_stack.draft import DraftError

    return DraftError(code, message, **detail)


def _stream_kind(stream: dict[str, Any]) -> str:
    return "energy" if stream.get("type") == "EnergyStream" else "material"


def _unit_spec(unit: dict[str, Any]) -> Any:
    try:
        return spec_for(unit)
    except StudioPinError as exc:
        raise _draft_error("studio_pin_mismatch", str(exc)) from exc


def _port_count(unit: dict[str, Any], role: str, kind: str) -> int:
    spec = _unit_spec(unit)
    if role == "entry":
        return len(spec.energy_inlets if kind == "energy" else spec.inlets)
    return len(spec.energy_outlets if kind == "energy" else spec.outlets)


def _matches_port(endpoint: dict[str, Any] | None, target: dict[str, Any], stream_kind: str) -> bool:
    return (
        endpoint is not None
        and endpoint.get("unit") == target["unit"]
        and endpoint.get("port") == target["port"]
        and stream_kind == target["kind"]
    )


def _new_group_id(groups: dict[str, dict[str, Any]]) -> str:
    index = 1
    while f"g_{index}" in groups:
        index += 1
    return f"g_{index}"


def check_connect_boundary(
    document: dict[str, Any],
    stream: dict[str, Any],
    end: str,
    unit_id: str,
    port: int,
) -> None:
    """Refuse connecting a group member to a non-member on any port other than entry/exit."""
    groups = document.get("groups") or {}
    if not groups:
        return
    other_end = "target" if end == "source" else "source"
    other_ep = stream.get(other_end)
    if other_ep is None:
        return
    other_unit_id = other_ep["unit"]
    stream_kind = _stream_kind(stream)
    new_ep = {"unit": unit_id, "port": port}

    for grp in groups.values():
        members = set(grp["members"])
        unit_in = unit_id in members
        other_in = other_unit_id in members
        if not unit_in and not other_in:
            continue
        if unit_in and other_in:
            for ep, ep_end in ((new_ep, end), (other_ep, other_end)):
                if ep_end == "target" and _matches_port(ep, grp["entry"], stream_kind):
                    raise _draft_error(
                        "group_boundary_stream",
                        f"Internal stream {stream['tag']} occupies the declared group entry port",
                        field="port",
                    )
                if ep_end == "source" and _matches_port(ep, grp["exit"], stream_kind):
                    raise _draft_error(
                        "group_boundary_stream",
                        f"Internal stream {stream['tag']} occupies the declared group exit port",
                        field="port",
                    )
            continue
        if unit_in:
            boundary = grp["entry"] if end == "target" else grp["exit"]
            if not _matches_port(new_ep, boundary, stream_kind):
                raise _draft_error(
                    "group_boundary_stream",
                    f"Stream {stream['tag']} crosses group '{grp['name']}' outside its declared "
                    f"{'entry' if end == 'target' else 'exit'} port",
                    field="port",
                )
        else:
            boundary = grp["entry"] if other_end == "target" else grp["exit"]
            if not _matches_port(other_ep, boundary, stream_kind):
                raise _draft_error(
                    "group_boundary_stream",
                    f"Stream {stream['tag']} crosses group '{grp['name']}' outside its declared "
                    f"{'entry' if other_end == 'target' else 'exit'} port",
                    field="port",
                )


def cleanup_groups_on_unit_delete(document: dict[str, Any], unit_id: str) -> None:
    """Remove or shrink any group referencing a deleted unit."""
    groups = document.get("groups")
    if not groups:
        return
    for gid, grp in list(groups.items()):
        if unit_id not in grp["members"]:
            continue
        if (
            unit_id == grp["entry"]["unit"]
            or unit_id == grp["exit"]["unit"]
            or len(grp["members"]) <= 1
        ):
            del groups[gid]
        else:
            grp["members"] = [m for m in grp["members"] if m != unit_id]
    if not groups:
        document.pop("groups", None)


def group_units(document: dict[str, Any], op: GroupUnits) -> dict[str, Any]:
    """Create a named group of disjoint units with typed entry/exit boundary ports."""
    objects = document["objects"]
    groups = document.setdefault("groups", {})
    name = op.name.strip()
    if not name:
        raise _draft_error("group_name_conflict", "Group name must be non-empty", field="name")
    if any(existing["name"] == name for existing in groups.values()):
        raise _draft_error("group_name_conflict", f"Group name {name!r} already exists", field="name")

    if not op.members or len(set(op.members)) != len(op.members):
        raise _draft_error("group_member_invalid", "Group members must be non-empty unique unit IDs", field="members")

    existing_members = {uid for grp in groups.values() for uid in grp["members"]}
    for uid in op.members:
        item = objects.get(uid)
        if item is None or item.get("kind") != "unit":
            raise _draft_error("group_member_invalid", f"Member {uid!r} is not a unit in the draft", field="members")
        if uid in existing_members:
            raise _draft_error("group_member_invalid", f"Unit {item['tag']} already belongs to another group", field="members")

    member_set = set(op.members)
    for role, port_ref in (("entry", op.entry), ("exit", op.exit)):
        if port_ref.unit not in member_set:
            raise _draft_error("group_port_invalid", f"Group {role} unit must be a member of the group", field=role)
        unit = objects[port_ref.unit]
        count = _port_count(unit, role, port_ref.kind)
        if port_ref.port < 0 or port_ref.port >= count:
            raise _draft_error(
                "group_port_invalid",
                f"{unit['tag']} has no {port_ref.kind} {'inlet' if role == 'entry' else 'outlet'} port {port_ref.port}",
                field=role,
            )

    entry_dict = op.entry.model_dump()
    exit_dict = op.exit.model_dump()
    for item in objects.values():
        if item.get("kind") != "stream":
            continue
        src = item.get("source")
        tgt = item.get("target")
        src_in = src is not None and src["unit"] in member_set
        tgt_in = tgt is not None and tgt["unit"] in member_set
        skind = _stream_kind(item)
        if src_in and tgt_in:
            if _matches_port(tgt, entry_dict, skind):
                raise _draft_error(
                    "group_boundary_stream",
                    f"Internal stream {item['tag']} occupies the declared group entry port",
                    field="entry",
                )
            if _matches_port(src, exit_dict, skind):
                raise _draft_error(
                    "group_boundary_stream",
                    f"Internal stream {item['tag']} occupies the declared group exit port",
                    field="exit",
                )
            continue
        if not src_in and not tgt_in:
            continue
        if src_in and tgt is not None and not _matches_port(src, exit_dict, skind):
            raise _draft_error(
                "group_boundary_stream",
                f"Stream {item['tag']} leaves the group from a non-exit port",
                field="members",
            )
        if tgt_in and src is not None and not _matches_port(tgt, entry_dict, skind):
            raise _draft_error(
                "group_boundary_stream",
                f"Stream {item['tag']} enters the group on a non-entry port",
                field="members",
            )

    gid = _new_group_id(groups)
    record = {
        "id": gid,
        "name": name,
        "members": list(op.members),
        "entry": entry_dict,
        "exit": exit_dict,
        "collapsed": bool(op.collapsed),
    }
    groups[gid] = record
    return record


def ungroup_units(document: dict[str, Any], op: UngroupUnits) -> None:
    """Remove a group record while leaving all member units and streams intact."""
    groups = document.get("groups") or {}
    if op.group_id not in groups:
        raise _draft_error("group_not_found", f"Group {op.group_id!r} was not found", field="group_id")
    del groups[op.group_id]
    if not groups:
        document.pop("groups", None)


def toggle_group_collapsed(document: dict[str, Any], op: ToggleGroupCollapsed) -> None:
    """Update the visual collapsed flag of a group."""
    groups = document.get("groups") or {}
    if op.group_id not in groups:
        raise _draft_error("group_not_found", f"Group {op.group_id!r} was not found", field="group_id")
    groups[op.group_id]["collapsed"] = bool(op.collapsed)


def _cascade_node_count(k: int) -> int:
    if k <= 1:
        return 0
    if k <= 3:
        return 1
    sizes = [k // 3 + (1 if i < k % 3 else 0) for i in range(3)]
    return 1 + sum(_cascade_node_count(s) for s in sizes)


def parallel_wiring_counts(branches: int) -> tuple[int, int, int]:
    """Return (num_splitters, num_mixers, num_header_branch_streams) for N parallel branches."""
    num_splitters = _cascade_node_count(branches)
    num_mixers = num_splitters
    num_header_branch_streams = 2 * (branches + num_splitters - 1)
    return num_splitters, num_mixers, num_header_branch_streams


def duplicate_group(document: dict[str, Any], op: DuplicateGroup) -> dict[str, Any]:
    """Duplicate a group or eligible single unit in series or parallel."""
    if op.copies < 1:
        raise _draft_error("duplicate_count_invalid", "copies must be at least 1", field="copies")
    if bool(op.source_group_id) == bool(op.source_unit_id):
        raise _draft_error(
            "duplicate_source_invalid",
            "Specify exactly one of source_group_id or source_unit_id",
            field="source_group_id",
        )

    objects = document["objects"]
    if op.source_group_id is not None:
        groups = document.get("groups") or {}
        grp = groups.get(op.source_group_id)
        if grp is None:
            raise _draft_error("group_not_found", f"Group {op.source_group_id!r} was not found", field="source_group_id")
        members = list(grp["members"])
        entry = dict(grp["entry"])
        exit_ = dict(grp["exit"])
    else:
        assert op.source_unit_id is not None
        unit = objects.get(op.source_unit_id)
        if unit is None or unit.get("kind") != "unit":
            raise _draft_error("object_not_found", f"unit {op.source_unit_id!r} is not in the draft", field="source_unit_id")
        for grp in (document.get("groups") or {}).values():
            if op.source_unit_id in grp["members"]:
                raise _draft_error(
                    "duplicate_source_invalid",
                    f"Unit {unit['tag']} belongs to group {grp['name']!r}; duplicate the group or ungroup it first",
                    field="source_unit_id",
                )
        spec = _unit_spec(unit)
        if len(spec.inlets) != 1 or len(spec.outlets) != 1 or spec.required_inlets > 1:
            raise _draft_error(
                "duplicate_source_invalid",
                f"{unit['tag']} has multiple ports; group it with its connected sub-network first",
                field="source_unit_id",
            )
        members = [op.source_unit_id]
        entry = {"unit": op.source_unit_id, "port": 0, "kind": "material"}
        exit_ = {"unit": op.source_unit_id, "port": 0, "kind": "material"}
        for item in objects.values():
            if item.get("kind") != "stream":
                continue
            skind = _stream_kind(item)
            src = item.get("source")
            tgt = item.get("target")
            if src and src["unit"] == op.source_unit_id and not _matches_port(src, exit_, skind) and tgt is not None:
                raise _draft_error(
                    "duplicate_source_invalid",
                    f"{unit['tag']} has a connected secondary stream ({item['tag']}); group it with its connected sub-network first",
                    field="source_unit_id",
                )
            if tgt and tgt["unit"] == op.source_unit_id and not _matches_port(tgt, entry, skind) and src is not None:
                raise _draft_error(
                    "duplicate_source_invalid",
                    f"{unit['tag']} has a connected secondary stream ({item['tag']}); group it with its connected sub-network first",
                    field="source_unit_id",
                )

    if op.mode == "series" and entry["kind"] != exit_["kind"]:
        raise _draft_error(
            "group_port_invalid",
            f"Series duplication requires matching entry and exit port kinds (got {entry['kind']} and {exit_['kind']})",
            field="mode",
        )
    if op.mode == "parallel" and (entry["kind"] != "material" or exit_["kind"] != "material"):
        raise _draft_error(
            "group_port_invalid",
            "Parallel duplication requires material entry and exit ports (Splitter and Mixer only have material ports)",
            field="mode",
        )

    member_set = set(members)
    internal_streams: list[dict[str, Any]] = []
    utility_side_streams: list[dict[str, Any]] = []
    entry_stream: dict[str, Any] | None = None
    exit_stream: dict[str, Any] | None = None

    for item in objects.values():
        if item.get("kind") != "stream":
            continue
        skind = _stream_kind(item)
        src = item.get("source")
        tgt = item.get("target")
        src_in = src is not None and src["unit"] in member_set
        tgt_in = tgt is not None and tgt["unit"] in member_set
        if src_in and tgt_in:
            internal_streams.append(item)
            continue
        if not src_in and not tgt_in:
            continue
        if _matches_port(tgt, entry, skind):
            entry_stream = item
            continue
        if _matches_port(src, exit_, skind):
            exit_stream = item
            continue
        if (src_in and tgt is None) or (tgt_in and src is None):
            utility_side_streams.append(item)

    cloned_streams = internal_streams + utility_side_streams
    if op.mode == "series":
        wiring_objects = op.copies
    else:
        sp_n, mx_n, br_n = parallel_wiring_counts(op.copies + 1)
        wiring_objects = sp_n + mx_n + br_n

    needed = op.copies * (len(members) + len(cloned_streams)) + wiring_objects
    current_objects = len(objects)
    if current_objects + needed > MAX_OBJECTS:
        remaining = max(0, MAX_OBJECTS - current_objects)
        raise _draft_error(
            "draft_too_large",
            f"Duplication needs {needed} objects, but only {remaining} of {MAX_OBJECTS} slots remain",
            needed=needed,
            remaining=remaining,
        )

    used_ids = set(objects.keys())
    used_tags = {item["tag"] for item in objects.values()}

    def alloc_copy(orig_id: str, orig_tag: str) -> tuple[str, str]:
        index = 1
        while True:
            cid = f"{orig_id}_c{index}"
            ctag = f"{orig_tag}-{index}"
            # cap: matches ID_PATTERN (40 chars) format contract in draft_models.py
            if len(cid) > 40 or not _ID_RE.fullmatch(cid):
                raise _draft_error("id_invalid_length", f"Generated ID {cid!r} exceeds 40 characters", id=cid)
            # cap: matches TAG_PATTERN (32 chars) format contract in draft_models.py
            if len(ctag) > 32 or not _TAG_RE.fullmatch(ctag):
                raise _draft_error("tag_invalid_length", f"Generated tag {ctag!r} exceeds 32 characters", tag=ctag)
            if cid not in used_ids and ctag not in used_tags:
                used_ids.add(cid)
                used_tags.add(ctag)
                return cid, ctag
            index += 1

    def alloc_wiring(id_prefix: str, tag_prefix: str) -> tuple[str, str]:
        index = 1
        while True:
            wid = f"{id_prefix}{index}"
            wtag = f"{tag_prefix}{index}"
            # cap: matches ID_PATTERN (40 chars) format contract in draft_models.py
            if len(wid) > 40 or not _ID_RE.fullmatch(wid):
                raise _draft_error("id_invalid_length", f"Generated ID {wid!r} exceeds 40 characters", id=wid)
            # cap: matches TAG_PATTERN (32 chars) format contract in draft_models.py
            if len(wtag) > 32 or not _TAG_RE.fullmatch(wtag):
                raise _draft_error("tag_invalid_length", f"Generated tag {wtag!r} exceeds 32 characters", tag=wtag)
            if wid not in used_ids and wtag not in used_tags:
                used_ids.add(wid)
                used_tags.add(wtag)
                return wid, wtag
            index += 1

    xs = [objects[uid]["x"] for uid in members]
    ys = [objects[uid]["y"] for uid in members]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    bbox_w = (max_x - min_x) + 80
    bbox_h = (max_y - min_y) + 60
    step_x = bbox_w + 80
    step_y = bbox_h + 80

    new_objects: dict[str, dict[str, Any]] = {}
    branches: list[tuple[str, str]] = [(entry["unit"], exit_["unit"])]
    created_unit_ids: list[str] = []

    for copy_idx in range(1, op.copies + 1):
        dx = copy_idx * step_x if op.mode == "series" else 0
        dy = copy_idx * step_y if op.mode == "parallel" else 0
        unit_map: dict[str, str] = {}
        for orig_uid in members:
            orig_unit = objects[orig_uid]
            new_uid, new_tag = alloc_copy(orig_uid, orig_unit["tag"])
            unit_map[orig_uid] = new_uid
            copied = copy.deepcopy(orig_unit)
            copied["id"] = new_uid
            copied["tag"] = new_tag
            copied["x"] = max(-5000, min(5000, orig_unit["x"] + dx))
            copied["y"] = max(-5000, min(5000, orig_unit["y"] + dy))
            for key in copied.pop("cfd_bindings", {}):  # spec 505: a copy has no CFD link and no linked value
                copied["params"].pop(key, None)
            new_objects[new_uid] = copied
            created_unit_ids.append(new_uid)

        for orig_stream in cloned_streams:
            new_sid, new_stag = alloc_copy(orig_stream["id"], orig_stream["tag"])
            copied_s = copy.deepcopy(orig_stream)
            copied_s["id"] = new_sid
            copied_s["tag"] = new_stag
            copied_s["x"] = max(-5000, min(5000, orig_stream["x"] + dx))
            copied_s["y"] = max(-5000, min(5000, orig_stream["y"] + dy))
            copied_s.pop("route", None)
            if copied_s.get("source") is not None:
                copied_s["source"] = {"unit": unit_map[copied_s["source"]["unit"]], "port": copied_s["source"]["port"]}
            if copied_s.get("target") is not None:
                copied_s["target"] = {"unit": unit_map[copied_s["target"]["unit"]], "port": copied_s["target"]["port"]}
            new_objects[new_sid] = copied_s

        branches.append((unit_map[entry["unit"]], unit_map[exit_["unit"]]))

    def _unit_pos(uid: str) -> tuple[int, int]:
        u = new_objects.get(uid) or objects[uid]
        return u["x"], u["y"]

    if op.mode == "series":
        stream_type = "EnergyStream" if exit_["kind"] == "energy" else "MaterialStream"
        for idx in range(op.copies):
            prev_exit_uid = branches[idx][1]
            next_entry_uid = branches[idx + 1][0]
            px, py = _unit_pos(prev_exit_uid)
            nx, ny = _unit_pos(next_entry_uid)
            join_id, join_tag = alloc_wiring("s_join_", "J-")
            new_objects[join_id] = {
                "id": join_id,
                "kind": "stream",
                "type": stream_type,
                "tag": join_tag,
                "x": (px + nx) // 2,
                "y": (py + ny) // 2,
                "source": {"unit": prev_exit_uid, "port": exit_["port"]},
                "target": {"unit": next_entry_uid, "port": entry["port"]},
                "spec": {},
            }
        objects.update(new_objects)
        if exit_stream is not None:
            exit_stream["source"] = {"unit": branches[-1][1], "port": exit_["port"]}
    else:
        def _split_tree(branch_slice: list[tuple[str, str]], depth: int) -> tuple[str, int]:
            k = len(branch_slice)
            if k == 1:
                return branch_slice[0][0], entry["port"]
            sizes = [k // 3 + (1 if i < k % 3 else 0) for i in range(3)]
            sp_id, sp_tag = alloc_wiring("u_psplit_", "PS-")
            ys_slice = [_unit_pos(b[0])[1] for b in branch_slice]
            sp_x = max(-5000, min(5000, min_x - 160 * (depth + 1)))
            sp_y = max(-5000, min(5000, sum(ys_slice) // len(ys_slice)))
            new_objects[sp_id] = {
                "id": sp_id,
                "kind": "unit",
                "type": "Splitter",
                "tag": sp_tag,
                "x": sp_x,
                "y": sp_y,
                "mode": "split_ratios",
                "params": {
                    "split_ratio_1": {"si": sizes[0] / k, "value": sizes[0] / k, "unit": "dimensionless"},
                    "split_ratio_2": {"si": sizes[1] / k, "value": sizes[1] / k, "unit": "dimensionless"},
                },
                "options": {},
                "reactions": [],
            }
            offset = 0
            for port_idx, size in enumerate(sizes):
                if size == 0:
                    continue
                sub = branch_slice[offset : offset + size]
                offset += size
                child_uid, child_port = _split_tree(sub, depth + 1)
                cx, cy = _unit_pos(child_uid)
                br_id, br_tag = alloc_wiring("s_pbr_", "PB-")
                new_objects[br_id] = {
                    "id": br_id,
                    "kind": "stream",
                    "type": "MaterialStream",
                    "tag": br_tag,
                    "x": (sp_x + cx) // 2,
                    "y": (sp_y + cy) // 2,
                    "source": {"unit": sp_id, "port": port_idx},
                    "target": {"unit": child_uid, "port": child_port},
                    "spec": {},
                }
            return sp_id, 0

        def _mix_tree(branch_slice: list[tuple[str, str]], depth: int) -> tuple[str, int]:
            k = len(branch_slice)
            if k == 1:
                return branch_slice[0][1], exit_["port"]
            sizes = [k // 3 + (1 if i < k % 3 else 0) for i in range(3)]
            mx_id, mx_tag = alloc_wiring("u_pmix_", "PM-")
            ys_slice = [_unit_pos(b[1])[1] for b in branch_slice]
            mx_x = max(-5000, min(5000, max_x + 160 * (depth + 1)))
            mx_y = max(-5000, min(5000, sum(ys_slice) // len(ys_slice)))
            new_objects[mx_id] = {
                "id": mx_id,
                "kind": "unit",
                "type": "Mixer",
                "tag": mx_tag,
                "x": mx_x,
                "y": mx_y,
                "mode": None,
                "params": {},
                "options": {},
                "reactions": [],
            }
            offset = 0
            for port_idx, size in enumerate(sizes):
                if size == 0:
                    continue
                sub = branch_slice[offset : offset + size]
                offset += size
                child_uid, child_port = _mix_tree(sub, depth + 1)
                cx, cy = _unit_pos(child_uid)
                br_id, br_tag = alloc_wiring("s_pbr_", "PB-")
                new_objects[br_id] = {
                    "id": br_id,
                    "kind": "stream",
                    "type": "MaterialStream",
                    "tag": br_tag,
                    "x": (cx + mx_x) // 2,
                    "y": (cy + mx_y) // 2,
                    "source": {"unit": child_uid, "port": child_port},
                    "target": {"unit": mx_id, "port": port_idx},
                    "spec": {},
                }
            return mx_id, 0

        head_splitter_id, head_port = _split_tree(branches, 0)
        tail_mixer_id, tail_port = _mix_tree(branches, 0)
        objects.update(new_objects)
        if entry_stream is not None:
            entry_stream["target"] = {"unit": head_splitter_id, "port": head_port}
        if exit_stream is not None:
            exit_stream["source"] = {"unit": tail_mixer_id, "port": tail_port}

    return {"created_units": created_unit_ids, "needed": needed}
