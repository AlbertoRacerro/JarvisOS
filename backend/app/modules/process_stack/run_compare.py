"""A run beside the one before it: what was changed in the flowsheet and what moved because of it."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

SAME = 1e-5  # relative: two solutions of the same flowsheet differ by about this much
LOOK_BACK = 20
SHOWN = 40
# How far the solver is from an exact answer says nothing about the plant.
_SOLVER_NOISE = re.compile(r"residual|error|closure|imbalance", re.IGNORECASE)
_LAYOUT = frozenset({"id", "kind", "type", "tag", "x", "y", "route", "flip_x", "flip_y", "params", "spec", "mode", "options",
                     "source", "target"})
_PAGE = frozenset({"schema_version", "name", "objects", "compounds", "property_package", "scan_settings", "groups"})


def _computed(item: Any) -> bool:
    return isinstance(item, dict) and isinstance(item.get("value"), (int, float)) and not isinstance(item["value"], bool)


def _moved(old: float, new: float) -> bool:
    return abs(new - old) > SAME * max(abs(old), abs(new))


def _quantities(view: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """Every computed value of a results view with the words that name it."""
    for tag, row in view["streams"].items():
        nested = {f"{name} fraction": item for name, item in (row.get("mass_fractions") or {}).items()}
        for name, item in {**row, **nested, **(row.get("culture") or {})}.items():
            if _computed(item):
                yield f"{tag} {name.replace('_', ' ')}", item
    for tag, row in view["units"].items():
        for name, item in row["quantities"].items():
            if _computed(item):
                yield f"{tag} {name.replace('_', ' ')}", item
    for item in view["kpis"]:
        if _computed(item):
            yield item["label"], item


def _settings(document: dict[str, Any]) -> dict[str, str]:
    """What the user decides in a flowsheet, by name: values of units and feeds, choices, connections."""
    objects = document["objects"]
    said: dict[str, str] = {}
    for item in objects.values():
        tag = item["tag"]
        said[tag] = "in the flowsheet"
        for group in ("params", "spec"):
            for key, value in (item.get(group) or {}).items():
                nested = {key: value} if isinstance(value, dict) and "si" in value else value if isinstance(value, dict) else {}
                for name, quantity in nested.items():
                    shown = (f"{quantity['value']:.6g} {quantity.get('unit', '')}".strip()
                             if isinstance(quantity, dict) and _computed(quantity) else str(quantity))
                    said[f"{tag} {name.replace('_', ' ')}"] = shown
        for name, value in {"mode": item.get("mode"), **(item.get("options") or {})}.items():
            if value is not None:
                said[f"{tag} {name.replace('_', ' ')}"] = str(value).replace("_", " ")
        for end in ("source", "target"):
            unit = objects.get((item.get(end) or {}).get("unit"))
            if unit is not None:
                said[f"{tag} {'from' if end == 'source' else 'to'}"] = unit["tag"]
        for key, value in item.items():  # limits, model cards, pinned models, reactions of a reactor
            if key not in _LAYOUT:
                said.update(_leaves(f"{tag} {key.replace('_', ' ')}", value))
    for key, value in document.items():  # kinetics, solver settings, controllers, schedules
        if key not in _PAGE:
            said.update(_leaves(key.replace("_", " "), value))
    return {**said, "property package": str(document.get("property_package")),
            "compounds": ", ".join(document.get("compounds") or [])}


def _leaves(name: str, value: Any) -> Iterator[tuple[str, str]]:
    """Every setting inside a nested one, by the words that lead to it."""
    if isinstance(value, dict) and value and not ("si" in value and "value" in value):
        for key, inner in value.items():
            yield from _leaves(f"{name} {str(key).replace('_', ' ')}", inner)
    elif isinstance(value, dict) and value:
        yield name, f"{value['value']} {value.get('unit') or ''}".strip()
    elif value not in (None, {}, [], ""):
        yield name, str(value)[:120]


def changes(before: dict[str, Any], now: dict[str, Any]) -> list[str]:
    old, new = _settings(before), _settings(now)
    return [f"{name}: {old.get(name, 'none')} → {new.get(name, 'none')}" for name in [*new, *(k for k in old if k not in new)]
            if old.get(name) != new.get(name)]


def compare(view: dict[str, Any], document: dict[str, Any], before: dict[str, Any], before_document: dict[str, Any]) -> dict[str, Any]:
    """Write the earlier value beside each one that moved, and say what changed."""
    earlier = dict(_quantities(before))
    moved: list[tuple[float, str]] = []
    same = 0
    for name, item in _quantities(view):
        old = earlier.get(name)
        if old is None or old.get("unit") != item.get("unit") or _SOLVER_NOISE.search(name):
            continue
        if not _moved(old["value"], item["value"]):
            same += 1
            continue
        item["previous"] = old["value"]
        size = abs(item["value"] - old["value"]) / max(abs(old["value"]), abs(item["value"]))
        moved.append((size, f"{name}: {old['value']:.5g} → {item['value']:.5g} {item.get('unit') or ''}".strip()))
    moved.sort(key=lambda row: -row[0])
    warned = {(item.get("object"), item["message"]) for item in before["findings"]}
    changed = changes(before_document, document)
    return {"run_id": before["run_id"], "changes": changed[:SHOWN], "changes_count": len(changed),
            "moved": [text for _, text in moved[:SHOWN]], "moved_count": len(moved), "same_count": same,
            "new_warnings": [f"{item.get('object') or 'flowsheet'}: {item['message']}" for item in view["findings"]
                             if (item.get("object"), item["message"]) not in warned
                             and item.get("severity") in {"blocker", "error", "warning"}]}


def with_previous(directory: Path, run: dict[str, Any], view: dict[str, Any], document: dict[str, Any], *,
                  workspace_id: str) -> dict[str, Any]:
    """The view with the last solved run of a different flowsheet beside it; unchanged when there is none."""
    from app.modules.process_stack import draft, results_view

    if view["label"] != "current":
        return view
    meaning = draft.content_digest({**document, "name": ""})  # another name is the same plant
    earlier = [row for row in draft.list_runs(directory) if row["started_at"] < run["started_at"]
               and row.get("action") == "run" and row["outcome"].get("results_available") == "converged"]
    for row in earlier[:LOOK_BACK]:
        try:
            before_document = draft.load_revision(directory, row["draft_revision"])["document"]
        except draft.DraftError:
            continue
        if draft.content_digest({**before_document, "name": ""}) != meaning:
            before = results_view.build(row, before_document, workspace_id=workspace_id)
            return {**view, "previous": compare(view, document, before, before_document)}
    return view


QUESTIONS = (
    "Before you answer, settle these for yourself; do not write them out:\n"
    "1. Did what the user wanted to improve move the right way, and by how much?\n"
    "2. What got worse for it: energy, pressure, temperature, distance from a limit, size or cost?\n"
    "3. Does each value that moved follow from what was changed? One that does not is a mistake to look for first.\n"
    "4. Is there a warning that was not there before?\n"
    "5. Is the difference larger than the uncertainty of the model and of the inputs?\n"
    "Then tell the user in plain words what improved, what got worse and whether it is worth it; if nothing that matters "
    "changed, say that.")


def for_the_model(view: dict[str, Any]) -> dict[str, Any]:
    """What a conversation reads about the comparison, or nothing when there is no earlier run."""
    row = view.get("previous")
    if not row:
        return {}
    return {"against_the_run_before": {key: row[key] for key in ("changes", "changes_count", "moved", "moved_count", "same_count",
                                                        "new_warnings")},
            "final_check": QUESTIONS}
