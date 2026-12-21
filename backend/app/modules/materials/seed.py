"""Lean source-attributed seed materials for the Materials Library (spec 500)."""
from __future__ import annotations

from app.modules.events.service import utc_now
from app.modules.materials.models import (
    CANONICAL_PROPERTY_BY_KEY,
    MaterialCard,
    MaterialFamily,
    MaterialPropertyEntry,
)


def _seed_prop(
    key: str,
    value: float | str,
    *,
    source: str,
    conditions: str = "",
    now: str,
    unit: str | None = None,
) -> MaterialPropertyEntry:
    canonical = CANONICAL_PROPERTY_BY_KEY[key]
    resolved_unit = unit if unit is not None else canonical.default_unit
    return MaterialPropertyEntry(
        key=key,
        category=canonical.category,
        label=canonical.label,
        value=value,
        unit=resolved_unit,
        source=source,
        filled_by="seed",
        conditions=conditions,
        updated_at=now,
    )


def _card(
    material_id: str,
    name: str,
    family: MaterialFamily,
    notes: str,
    props: list[MaterialPropertyEntry],
    now: str,
) -> MaterialCard:
    return MaterialCard(
        material_id=material_id,
        name=name,
        family=family,
        notes=notes,
        properties={prop.key: prop for prop in props},
        provenance_badge=None,
        undo_token=None,
        updated_at=now,
    )


def build_default_seed_materials() -> list[MaterialCard]:
    """Return the 7 lean generic engineering prototype materials with textbook/datasheet sources."""
    now = utc_now()
    return [
        _card(
            "pet",
            "PET",
            "polymer",
            "Polyethylene terephthalate (biaxially oriented film / engineering grade).",
            [
                _seed_prop(
                    "density",
                    1380.0,
                    source="Polymer Handbook, 4th ed. (Brandrup et al.) — amorphous/semi-crystalline PET",
                    conditions="23 C",
                    now=now,
                ),
                _seed_prop(
                    "youngs_modulus",
                    2.9e9,
                    source="CES EduPack / MatWeb generic PET",
                    conditions="23 C",
                    now=now,
                ),
                _seed_prop(
                    "poisson_ratio",
                    0.38,
                    source="CES EduPack generic PET",
                    conditions="23 C",
                    now=now,
                ),
                _seed_prop(
                    "yield_strength",
                    5.5e7,
                    source="MatWeb generic unreinforced PET",
                    conditions="23 C",
                    now=now,
                ),
                _seed_prop(
                    "par_transmittance",
                    0.88,
                    source="Optical Plastics Handbook — clear PET film (0.1 mm)",
                    conditions="400-700 nm",
                    now=now,
                ),
                _seed_prop(
                    "refractive_index",
                    1.575,
                    source="Polymer Handbook, 4th ed. (Brandrup et al.)",
                    conditions="589 nm, 23 C",
                    now=now,
                ),
                _seed_prop(
                    "o2_permeability",
                    2.0,
                    source="Massey, Permeability Properties of Plastics and Elastomers (2nd ed.)",
                    conditions="23 C, 0% RH",
                    now=now,
                ),
                _seed_prop(
                    "co2_permeability",
                    8.0,
                    source="Massey, Permeability Properties of Plastics and Elastomers (2nd ed.)",
                    conditions="23 C, 0% RH",
                    now=now,
                ),
            ],
            now,
        ),
        _card(
            "etfe",
            "ETFE",
            "polymer",
            "Ethylene tetrafluoroethylene fluoropolymer film.",
            [
                _seed_prop(
                    "density",
                    1700.0,
                    source="Fluoropolymer datasheet (ASTM D792, generic ETFE)",
                    conditions="23 C",
                    now=now,
                ),
                _seed_prop(
                    "youngs_modulus",
                    8.0e8,
                    source="CES EduPack / ASTM D638 generic ETFE",
                    conditions="23 C",
                    now=now,
                ),
                _seed_prop(
                    "poisson_ratio",
                    0.45,
                    source="Structural Membrane Engineering Handbook — ETFE foil",
                    conditions="23 C",
                    now=now,
                ),
                _seed_prop(
                    "yield_strength",
                    2.4e7,
                    source="ASTM D638 generic ETFE film",
                    conditions="23 C",
                    now=now,
                ),
                _seed_prop(
                    "par_transmittance",
                    0.94,
                    source="ETFE architectural foil datasheet (clear 200 um)",
                    conditions="400-700 nm",
                    now=now,
                ),
                _seed_prop(
                    "refractive_index",
                    1.40,
                    source="Polymer Handbook, 4th ed. (Brandrup et al.)",
                    conditions="589 nm, 23 C",
                    now=now,
                ),
                _seed_prop(
                    "uv_resistance",
                    "High (fluoropolymer backbone, >15 yr outdoor stability)",
                    source="Fluoropolymer weathering datasheet (ASTM G154)",
                    now=now,
                ),
            ],
            now,
        ),
        _card(
            "borosilicate-glass",
            "Borosilicate Glass",
            "glass",
            "Low-expansion borosilicate 3.3 glass.",
            [
                _seed_prop(
                    "density",
                    2230.0,
                    source="ISO 3585 Borosilicate glass 3.3 specification",
                    conditions="20 C",
                    now=now,
                ),
                _seed_prop(
                    "youngs_modulus",
                    6.4e10,
                    source="ISO 3585 Borosilicate glass 3.3 specification",
                    conditions="20 C",
                    now=now,
                ),
                _seed_prop(
                    "poisson_ratio",
                    0.20,
                    source="ISO 3585 Borosilicate glass 3.3 specification",
                    conditions="20 C",
                    now=now,
                ),
                _seed_prop(
                    "par_transmittance",
                    0.92,
                    source="ISO 3585 / Schott Duran 3.3 optical datasheet (2 mm)",
                    conditions="400-700 nm",
                    now=now,
                ),
                _seed_prop(
                    "refractive_index",
                    1.473,
                    source="ISO 3585 Borosilicate glass 3.3 specification",
                    conditions="587.6 nm",
                    now=now,
                ),
                _seed_prop(
                    "uv_resistance",
                    "Excellent (inorganic silicate network)",
                    source="ISO 3585 Borosilicate glass 3.3 specification",
                    now=now,
                ),
            ],
            now,
        ),
        _card(
            "polycarbonate",
            "Polycarbonate",
            "polymer",
            "Transparent bisphenol-A polycarbonate.",
            [
                _seed_prop(
                    "density",
                    1200.0,
                    source="Polymer Handbook, 4th ed. (Brandrup et al.)",
                    conditions="23 C",
                    now=now,
                ),
                _seed_prop(
                    "youngs_modulus",
                    2.35e9,
                    source="ISO 527 generic unreinforced polycarbonate",
                    conditions="23 C",
                    now=now,
                ),
                _seed_prop(
                    "poisson_ratio",
                    0.37,
                    source="CES EduPack generic polycarbonate",
                    conditions="23 C",
                    now=now,
                ),
                _seed_prop(
                    "yield_strength",
                    6.0e7,
                    source="ISO 527 generic unreinforced polycarbonate",
                    conditions="23 C",
                    now=now,
                ),
                _seed_prop(
                    "par_transmittance",
                    0.89,
                    source="ASTM D1003 clear polycarbonate sheet (3 mm)",
                    conditions="400-700 nm",
                    now=now,
                ),
                _seed_prop(
                    "refractive_index",
                    1.586,
                    source="Polymer Handbook, 4th ed. (Brandrup et al.)",
                    conditions="589 nm, 23 C",
                    now=now,
                ),
                _seed_prop(
                    "uv_resistance",
                    "Moderate uncoated (requires UV-stabilized cap layer outdoors)",
                    source="Plastics Engineering Handbook — polycarbonate weathering",
                    now=now,
                ),
            ],
            now,
        ),
        _card(
            "aisi-316l",
            "AISI 316L Stainless Steel",
            "metal",
            "Austenitic molybdenum-alloyed stainless steel (EN 1.4404).",
            [
                _seed_prop(
                    "density",
                    8000.0,
                    source="EN 10088-1 / ASM Handbook Vol. 1 (316L annealed)",
                    conditions="20 C",
                    now=now,
                ),
                _seed_prop(
                    "youngs_modulus",
                    1.93e11,
                    source="ASM Handbook Vol. 1 (AISI 316L annealed)",
                    conditions="20 C",
                    now=now,
                ),
                _seed_prop(
                    "poisson_ratio",
                    0.29,
                    source="ASM Handbook Vol. 1 (austenitic stainless steel)",
                    conditions="20 C",
                    now=now,
                ),
                _seed_prop(
                    "yield_strength",
                    2.05e8,
                    source="ASTM A240 / EN 10088-2 minimum 0.2% proof strength",
                    conditions="20 C, annealed",
                    now=now,
                ),
                _seed_prop(
                    "ultimate_tensile_strength",
                    5.15e8,
                    source="ASTM A240 / EN 10088-2 annealed sheet",
                    conditions="20 C",
                    now=now,
                ),
            ],
            now,
        ),
        _card(
            "aisi-304",
            "AISI 304 Stainless Steel",
            "metal",
            "General-purpose austenitic stainless steel (EN 1.4301).",
            [
                _seed_prop(
                    "density",
                    7930.0,
                    source="EN 10088-1 / ASM Handbook Vol. 1 (304 annealed)",
                    conditions="20 C",
                    now=now,
                ),
                _seed_prop(
                    "youngs_modulus",
                    1.93e11,
                    source="ASM Handbook Vol. 1 (AISI 304 annealed)",
                    conditions="20 C",
                    now=now,
                ),
                _seed_prop(
                    "poisson_ratio",
                    0.29,
                    source="ASM Handbook Vol. 1 (austenitic stainless steel)",
                    conditions="20 C",
                    now=now,
                ),
                _seed_prop(
                    "yield_strength",
                    2.05e8,
                    source="ASTM A240 / EN 10088-2 minimum 0.2% proof strength",
                    conditions="20 C, annealed",
                    now=now,
                ),
                _seed_prop(
                    "ultimate_tensile_strength",
                    5.15e8,
                    source="ASTM A240 / EN 10088-2 annealed sheet",
                    conditions="20 C",
                    now=now,
                ),
            ],
            now,
        ),
        _card(
            "s235",
            "S235 Structural Carbon Steel",
            "metal",
            "Non-alloy structural steel (EN 10025-2 S235JR).",
            [
                _seed_prop(
                    "density",
                    7850.0,
                    source="EN 1993-1-1 (Eurocode 3) structural steel",
                    conditions="20 C",
                    now=now,
                ),
                _seed_prop(
                    "youngs_modulus",
                    2.10e11,
                    source="EN 1993-1-1 (Eurocode 3) structural steel",
                    conditions="20 C",
                    now=now,
                ),
                _seed_prop(
                    "poisson_ratio",
                    0.30,
                    source="EN 1993-1-1 (Eurocode 3) structural steel",
                    conditions="20 C",
                    now=now,
                ),
                _seed_prop(
                    "yield_strength",
                    2.35e8,
                    source="EN 10025-2 S235JR nominal yield strength (t <= 16 mm)",
                    conditions="20 C",
                    now=now,
                ),
                _seed_prop(
                    "ultimate_tensile_strength",
                    3.60e8,
                    source="EN 10025-2 S235JR minimum tensile strength",
                    conditions="20 C",
                    now=now,
                ),
            ],
            now,
        ),
    ]
