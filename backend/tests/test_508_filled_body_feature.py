"""Spec 508: filled bodies in the Design feature history."""

from __future__ import annotations

import hashlib

from app.modules.bluecad.feature_history import compile_feature_sequence
from app.modules.bluecad.spec import canonical_json


def _hollow_sequence() -> dict:
    return {
        "parameters": [{"name": "outer_d_mm", "value": 50.0}, {"name": "wall_t_mm", "value": 2.0}],
        "features": [
            {"feature_id": "tube", "kind": "tube_run", "params": {
                "outer_d_mm": {"$param": "outer_d_mm"}, "wall_t_mm": {"$param": "wall_t_mm"}, "length_mm": 1000},
             "frame": {"origin": [1, 2, 3], "direction": [1, 0, 1]}},
            {"feature_id": "curve", "kind": "bend", "params": {
                "outer_d_mm": 50, "wall_t_mm": 2, "bend_radius_mm": 60, "angle_deg": 90},
             "connect_to": {"from_port": "port_a", "to_feature_id": "tube", "to_port": "port_b"}},
            {"feature_id": "off", "kind": "tube_run", "enabled": False, "params": {}},
            {"feature_id": "header", "kind": "manifold", "params": {
                "outer_d_mm": 100, "wall_t_mm": 3, "length_mm": 1000, "branch_count": 2, "branch_outer_d_mm": 20}},
            {"feature_id": "loop", "kind": "serpentine", "params": {
                "outer_d_mm": 50, "wall_t_mm": 2, "segment_length_mm": 1000, "segment_count": 3,
                "bend_radius_mm": 60}},
        ],
    }


def test_sequence_without_filled_body_keeps_the_master_spec_and_digest() -> None:
    # Criterion 6: both literals were recorded by running the unmodified code at f005ccb2.
    _, spec, digest = compile_feature_sequence(_hollow_sequence())
    assert "sha256:" + hashlib.sha256(canonical_json(spec).encode()).hexdigest() == (
        "sha256:b9c7aa6e7bfccb80a4c983df807336193fe681e9e2d2a96b4977bdfd6f9f9892")
    assert digest == "sha256:3ac74f3304f3865edbbdca9d6e1a6eaca79a6524624d8597b97d9941cea15dd7"
