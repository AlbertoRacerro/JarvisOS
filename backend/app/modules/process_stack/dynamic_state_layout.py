"""Immutable named positions for a dynamic Process run's state vector."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

CULTURE_FIELDS = ("X", "N", "O2")
_UNIT_INTEGRALS = ("growth_X", "growth_N", "oxygen_transfer")
_BOUNDARY_FIELDS = ("X", "N", "O2", "harvest_X")


@dataclass(frozen=True)
class StateLayout:
    unit_count: int
    thermal_mode: str = "prescribed"
    carbon_mode: str = "off"
    culture_fields: tuple[str, ...] = CULTURE_FIELDS
    names: tuple[str, ...] = field(init=False)
    _positions: Mapping[str, int] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "culture_fields", tuple(self.culture_fields))
        if self.unit_count < 1 or self.thermal_mode not in {"prescribed", "state"} or self.carbon_mode not in {"off", "state"}:
            raise ValueError("Invalid dynamic state layout modes or unit count")
        if len(set(self.culture_fields)) != len(self.culture_fields) or not set(CULTURE_FIELDS) <= set(self.culture_fields):
            raise ValueError("Culture fields must be unique and include X, N and O2")
        tail = "T" if self.thermal_mode == "state" else "harvest_X"
        names = [f"unit:{i}:{name}" for i in range(self.unit_count)
                 for name in (*self.culture_fields, *_UNIT_INTEGRALS, tail)]
        names.extend(f"boundary:{name}" for name in _BOUNDARY_FIELDS)
        if self.carbon_mode == "state":
            names.extend(f"unit:{i}:{name}" for i in range(self.unit_count) for name in ("dic", "alkalinity"))
        if len(set(names)) != len(names):
            raise ValueError("Dynamic state names must be unique")
        object.__setattr__(self, "names", tuple(names))
        object.__setattr__(self, "_positions", MappingProxyType({name: i for i, name in enumerate(names)}))

    @property
    def length(self) -> int:
        return len(self.names)

    def position(self, name: str) -> int:
        return self._positions[name]

    def unit(self, index: int, name: str) -> int:
        if not 0 <= index < self.unit_count:
            raise IndexError(index)
        return self.position(f"unit:{index}:{name}")

    def boundary(self, name: str) -> int:
        return self.position(f"boundary:{name}")

    def culture(self, index: int) -> tuple[int, ...]:
        return tuple(self.unit(index, name) for name in self.culture_fields)

    def boundary_culture(self) -> tuple[int, ...]:
        return tuple(self.boundary(name) for name in CULTURE_FIELDS)
