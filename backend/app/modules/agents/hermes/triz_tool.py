"""Hermes broker tool ``jarvis_triz``: deterministic TRIZ principles and cross-domain triggers.

Pure, offline, read-only, and session-scoped (no grant required, reads no project data, sends nothing out).
Provides the 12 selected TRIZ principles, a 9-Windows scaffold, cross-domain COTS/biomimetic analogies,
and a 3-line pure-physics brief template ready for Frontier escalation.
"""

from __future__ import annotations

import re
from typing import Any

from app.modules.ai.agent_contracts import StructuredToolCall

TRIZ_TOOL_NAMES = frozenset({"jarvis_triz", "mcp__jarvis__jarvis_triz"})
VALID_MODES = ("principles", "nine_windows", "cross_domain", "frontier_brief")
_ARGUMENTS = frozenset({
    "mode",
    "improving",
    "worsening",
    "contradiction",
    "problem",
    "system",
    "subsystem",
    "supersystem",
    "function",
    "constraints",
})
_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_NUMBER_RE = re.compile(r"\b\d+(?:[.,]\d+)?\b")

QUALITATIVE_FIELD_CHECK: dict[str, Any] = {
    "rule": "Read the physical fields qualitatively before writing equations.",
    "fields": (
        "mechanical_load",
        "pressure_and_flow",
        "thermal",
        "buoyancy_and_gravity",
        "chemical_and_fouling",
        "acoustic_and_vibration",
        "electromagnetic",
    ),
    "questions": (
        "Where does energy enter, accumulate, and dissipate?",
        "Which gradient drives the desired effect versus the harmful effect?",
        "What dominates at the interface or boundary layer?",
        "What shifts between steady state, startup/shutdown, and peak events?",
    ),
}

COTS_SECTORS: tuple[dict[str, Any], ...] = (
    {
        "sector": "irrigation",
        "components": (
            "drip emitters",
            "pressure-compensating diaphragms",
            "Venturi injectors",
            "backflush screen filters",
            "air-release valves",
        ),
    },
    {
        "sector": "marine_hardware",
        "components": (
            "sacrificial anodes",
            "fairlead rollers",
            "gimballed shackles",
            "quick-release snap hooks",
            "passive non-return flap valves",
        ),
    },
    {
        "sector": "hvac",
        "components": (
            "plate heat exchangers",
            "louver dampers",
            "condensate traps",
            "expansion bellows",
            "acoustic silencers",
        ),
    },
    {
        "sector": "medical_fluidics",
        "components": (
            "peristaltic tubing",
            "duckbill check valves",
            "quick-disconnect couplings",
            "micro-channel static mixers",
            "compliance chambers",
        ),
    },
    {
        "sector": "food_grade_processing",
        "components": (
            "sanitary clamp couplings",
            "clean-in-place spray balls",
            "scraped-surface channels",
            "diaphragm pressure seals",
            "helical static mixers",
        ),
    },
)

BIOMIMETIC_MECHANISMS: tuple[dict[str, str], ...] = (
    {
        "id": "surface_micro_texture",
        "label": "Surface micro-textures",
        "physics": "Boundary-layer control, drag reduction, passive self-cleaning, and adhesion control via micro-scale geometry.",
    },
    {
        "id": "compliant_structure",
        "label": "Compliant structures",
        "physics": "Elastic deformation sheds peak fluid or mechanical loads passively instead of resisting them rigidly.",
    },
    {
        "id": "passive_flow_guidance",
        "label": "Passive flow guidance",
        "physics": "Curved vanes, spiral channels, or vortex-shedding features direct flow and mixing with zero moving parts.",
    },
    {
        "id": "passive_thermal_buoyancy",
        "label": "Passive thermal and buoyancy regulation",
        "physics": "Counter-current exchange, phase change, or density stratification stabilize temperature and vertical position passively.",
    },
)

PRINCIPLES: tuple[dict[str, Any], ...] = (
    {
        "id": "separation",
        "rank": 1,
        "title": "Separation of contradictions",
        "summary": "Separate conflicting requirements in time, in space, or across scales.",
        "prompt": "Can property A exist in one place, moment, or scale while opposite property B exists in another?",
        "examples": (
            "A valve that stays wide open for low pressure drop during flow and closes tightly only during reverse surge (separation in time).",
            "A smooth inner bore for low friction paired with ribbed outer fins for stiffness and heat rejection (separation in space).",
        ),
        "physical_field_check": "Identify which zone, phase, or time window actually carries the conflicting constraint.",
        "contradiction_axes": ("strength", "flexibility", "stiffness", "flow", "pressure_drop", "space", "time", "scale"),
        "keywords": (
            "contradiction", "conflict", "tradeoff", "opposite", "separate", "space", "time", "scale",
            "phase", "zone", "spazio", "tempo", "scala", "compromesso", "conflitto", "opposto",
        ),
    },
    {
        "id": "free_resources",
        "rank": 2,
        "title": "Exploiting free resources",
        "summary": "Use energy, mass, gradients, or geometry already present in the system or environment.",
        "prompt": "Which available ambient flow, gravity, buoyancy, thermal gradient, or waste stream can perform this function for free?",
        "examples": (
            "Using natural density difference (thermosiphon) to circulate fluid instead of adding a pump.",
            "Using ambient flow velocity across a passive fin or hydrofoil to drive mixing or self-cleaning.",
        ),
        "physical_field_check": "Inventory existing fluids, surfaces, pressure heads, solar/thermal gradients, and unused motion.",
        "contradiction_axes": ("energy", "power", "cost", "complexity", "weight", "buoyancy"),
        "keywords": (
            "free", "resource", "ambient", "passive", "gravity", "buoyancy", "waste", "gradient",
            "existing", "natural", "energia", "risorse", "passivo", "gravita", "galleggiamento", "gratis",
        ),
    },
    {
        "id": "ideal_final_result",
        "rank": 3,
        "title": "Ideal Final Result",
        "summary": "Merge or eliminate intermediate parts so the function happens directly with minimal hardware.",
        "prompt": "What if the intermediate component disappeared and the working fluid, wall, or load-bearing part performed the job itself?",
        "examples": (
            "Using a structural channel wall itself as the heat-exchange surface instead of adding a separate coil.",
            "Combining sensing and actuation in a wax or bimetallic element with no controller or wiring.",
        ),
        "physical_field_check": "Ask which parts only exist to compensate for weaknesses of other parts.",
        "contradiction_axes": ("complexity", "cost", "mass", "weight", "reliability", "parts_count"),
        "keywords": (
            "ideal", "eliminate", "merge", "simplify", "intermediate", "part", "combine", "minimal",
            "semplificare", "eliminare", "unire", "complessita", "costo", "peso",
        ),
    },
    {
        "id": "inversion",
        "rank": 4,
        "title": "Inversion",
        "summary": "Swap fixed and moving parts, turn the assembly inside out, or reverse process direction.",
        "prompt": "What happens if the stationary part moves, the moving part stays fixed, or flow/pressure runs in reverse?",
        "examples": (
            "Backflushing a filter in the opposite direction to dislodge trapped solids without disassembly.",
            "Holding a rigid core still while flexing an outer sleeve, or placing external pressure outside instead of internal tension.",
        ),
        "physical_field_check": "Check whether reversing the sign of stress, velocity, or curvature flips failure into stability.",
        "contradiction_axes": ("cleaning", "fouling", "maintenance", "pressure", "stability", "access"),
        "keywords": (
            "invert", "reverse", "swap", "inside", "outside", "backflush", "flip", "fixed", "moving",
            "invertire", "rovesciare", "scambiare", "controlavaggio", "direzione",
        ),
    },
    {
        "id": "dynamicity",
        "rank": 5,
        "title": "Dynamicity and controlled compliance",
        "summary": "Make rigid elements adaptive, hinged, or elastically compliant so they match changing conditions.",
        "prompt": "Which fixed geometry or rigid joint can flex, pivot, or reconfigure under load to avoid peak stress?",
        "examples": (
            "A flexible diaphragm or bellows that absorbs thermal expansion and pressure spikes without high bending stress.",
            "A hinged fairing or compliant vane that bends flat under extreme flow to limit drag and root moment.",
        ),
        "physical_field_check": "Compare steady load versus transient spikes where rigidity multiplies force.",
        "contradiction_axes": ("fatigue", "stress", "flexibility", "stiffness", "vibration", "damping", "stability"),
        "keywords": (
            "dynamic", "compliant", "flexible", "adaptive", "hinge", "elastic", "bellows", "bend",
            "load", "peak", "dinamico", "flessibile", "adattivo", "fatica", "vibrazione", "smorzamento",
        ),
    },
    {
        "id": "preliminary_action",
        "rank": 6,
        "title": "Preliminary action or counter-action",
        "summary": "Pre-load, pre-stress, pre-condition, or introduce an opposing bias before the harmful event arrives.",
        "prompt": "Can you apply a controlled pre-load or opposite bias ahead of time so the operating load brings the part near neutral?",
        "examples": (
            "Pre-tensioned tie rods or pre-compressed elastomeric seals that maintain clamping force across thermal cycling.",
            "Adding a surge damper or accumulator pre-charged to absorb startup water-hammer before peak pressure reaches fittings.",
        ),
        "physical_field_check": "Check the operating range midpoint and startup/shutdown transients before peak duty.",
        "contradiction_axes": ("fatigue", "sealing", "leakage", "stress", "reliability", "time", "startup"),
        "keywords": (
            "preliminary", "preload", "prestress", "counter", "bias", "prepare", "before", "precharge",
            "accumulator", "prevent", "precarico", "preventivo", "compensazione", "transitorio",
        ),
    },
    {
        "id": "harm_to_benefit",
        "rank": 7,
        "title": "Turning a harmful factor into a benefit",
        "summary": "Redirect a negative effect, load, waste stream, or constraint so it performs useful work.",
        "prompt": "How can this unwanted force, vibration, fouling, or pressure drop be harnessed instead of merely fought?",
        "examples": (
            "Using unavoidable pressure drop across a restriction to drive Venturi entrainment or passive aeration.",
            "Using ambient oscillation or vortex shedding to scour deposits and enhance boundary-layer mixing.",
        ),
        "physical_field_check": "Trace where the harmful energy or substance currently goes and what useful task shares that vector.",
        "contradiction_axes": ("fouling", "vibration", "pressure_drop", "energy", "waste", "heat_transfer", "mixing"),
        "keywords": (
            "harm", "benefit", "constraint", "waste", "vortex", "harness", "exploit", "problem", "turn",
            "danno", "beneficio", "scarto", "vincolo", "sfruttare", "perdita",
        ),
    },
    {
        "id": "segmentation_scale",
        "rank": 8,
        "title": "Segmentation and change of scale",
        "summary": "Divide a monolith into smaller independent modules, or jump to micro/macro scale to change governing ratios.",
        "prompt": "What changes if you split one large unit into modular segments, or alter characteristic length to shift the dimensionless ratio?",
        "examples": (
            "Replacing one thick pressure wall with parallel smaller-diameter tubes to lower bending stress and shorten replacement time.",
            "Moving from one large chamber to stacked thin channels to increase surface-area-to-volume ratio for heat or mass transfer.",
        ),
        "physical_field_check": "Watch how area, volume, inertia, and Reynolds/Biot/aspect ratios scale with characteristic dimension L.",
        "contradiction_axes": ("scale", "mass", "weight", "strength", "maintenance", "heat_transfer", "mixing", "cost"),
        "keywords": (
            "segment", "modular", "split", "scale", "array", "parallel", "micro", "macro", "size",
            "surface", "volume", "ratio", "modulare", "scala", "dividere", "parallelo", "dimensione",
        ),
    },
    {
        "id": "mechanical_substitution",
        "rank": 9,
        "title": "Mechanical substitution",
        "summary": "Replace direct mechanical contact, linkages, or rigid actuation with magnetic, acoustic, thermal, pressure, or buoyancy fields.",
        "prompt": "Can a field (magnetic, acoustic, thermal, pressure, or buoyancy) replace the shaft, seal, wiper, or linkage?",
        "examples": (
            "Magnetic coupling through a solid wall to transmit torque with zero rotating shaft seal.",
            "Acoustic cavitation or pressure pulses for non-contact cleaning where brushes cannot reach.",
        ),
        "physical_field_check": "Check which field penetrates the barrier cleanly without adding wear points or penetrations.",
        "contradiction_axes": ("sealing", "leakage", "wear", "friction", "cleaning", "reliability", "complexity"),
        "keywords": (
            "field", "magnetic", "acoustic", "ultrasonic", "thermal", "pressure", "buoyancy", "noncontact",
            "contact", "seal", "shaft", "campo", "magnetico", "acustico", "termico", "pressione", "contatto",
        ),
    },
    {
        "id": "intermediary_sacrificial",
        "rank": 10,
        "title": "Intermediary and sacrificial elements",
        "summary": "Insert a temporary, cheap, easily replaced intermediary or sacrificial layer to protect expensive core hardware.",
        "prompt": "What low-cost, disposable sleeve, liner, anode, or carrier can absorb wear, fouling, or corrosion instead of the primary structure?",
        "examples": (
            "A sacrificial zinc or aluminum anode protecting submerged steel hardware from galvanic corrosion.",
            "A peel-off liner or replaceable wear bushing that isolates an expensive housing from abrasion or deposits.",
        ),
        "physical_field_check": "Separate long-life structural duty from short-life surface degradation.",
        "contradiction_axes": ("corrosion", "wear", "fouling", "cost", "maintenance", "durability", "reliability"),
        "keywords": (
            "intermediary", "sacrificial", "liner", "anode", "sleeve", "consumable", "disposable", "cheap",
            "wear", "corrosion", "protect", "sacrificale", "corrosione", "usura", "protezione", "intermedio",
        ),
    },
    {
        "id": "local_quality_asymmetry",
        "rank": 11,
        "title": "Local quality and asymmetry",
        "summary": "Make geometry, material, or treatment non-uniform so enhanced properties exist strictly where needed.",
        "prompt": "Instead of uniform thickness, coating, or shape everywhere, where is the real hotspot—and how does asymmetry simplify function?",
        "examples": (
            "Thickening or reinforcing only a stress-concentrated corner while keeping low-load spans thin and light.",
            "Asymmetric keyed profiles or directional surface textures that self-orient parts and bias flow in one direction.",
        ),
        "physical_field_check": "Locate peaks in stress, shear, flux, or fouling rather than designing for the worst point everywhere.",
        "contradiction_axes": ("weight", "mass", "cost", "strength", "uniformity", "drag", "precision"),
        "keywords": (
            "local", "asymmetry", "asymmetric", "nonuniform", "gradient", "hotspot", "coat", "reinforce",
            "directional", "locale", "asimmetria", "nonuniforme", "rinforzo", "direzionale",
        ),
    },
    {
        "id": "nine_windows",
        "rank": 12,
        "title": "9 Windows",
        "summary": "Map Subsystem / System / Supersystem across Past / Present / Future to uncover overlooked levers.",
        "prompt": "Have you checked upstream/downstream lifecycle phases and sub-/super-system boundaries before changing the core part?",
        "examples": (
            "Preventing fouling in the upstream intake (supersystem, before) instead of scrubbing inside the exchanger (system, during).",
            "Designing snap-fit features for fast inspection and end-of-life disassembly (subsystem, after).",
        ),
        "physical_field_check": "Look one level up, one level down, and one phase earlier/later for the cheapest lever.",
        "contradiction_axes": ("complexity", "maintenance", "cost", "reliability", "time", "scale", "lifecycle"),
        "keywords": (
            "window", "windows", "subsystem", "supersystem", "past", "present", "future", "before",
            "during", "after", "lifecycle", "finestre", "sottosistema", "sovrasistema", "passato", "futuro",
        ),
    },
)

_FUNCTION_ALIASES: dict[str, str] = {
    "clean": "clean",
    "cleaning": "clean",
    "decontaminate": "clean",
    "descale": "clean",
    "defoul": "clean",
    "fouling": "clean",
    "biofouling": "clean",
    "scour": "clean",
    "wash": "clean",
    "pulizia": "clean",
    "pulire": "clean",
    "mix": "mix",
    "mixing": "mix",
    "blend": "mix",
    "agitate": "mix",
    "stir": "mix",
    "aerate": "mix",
    "miscelazione": "mix",
    "miscelare": "mix",
    "seal": "seal",
    "sealing": "seal",
    "gasket": "seal",
    "leak": "seal",
    "tight": "seal",
    "contain": "seal",
    "tenuta": "seal",
    "sigillare": "seal",
    "cool": "cool",
    "cooling": "cool",
    "heat": "cool",
    "thermal": "cool",
    "dissipate": "cool",
    "chilling": "cool",
    "raffreddamento": "cool",
    "raffreddare": "cool",
    "support": "support",
    "hold": "support",
    "mount": "support",
    "carry": "support",
    "brace": "support",
    "anchor": "support",
    "supporto": "support",
    "sostenere": "support",
    "separate": "separate",
    "separation": "separate",
    "filter": "separate",
    "screen": "separate",
    "sort": "separate",
    "clarify": "separate",
    "separazione": "separate",
    "separare": "separate",
    "filtrare": "separate",
    "damp": "damp",
    "damping": "damp",
    "absorb": "damp",
    "isolate": "damp",
    "vibration": "damp",
    "shock": "damp",
    "surge": "damp",
    "smorzamento": "damp",
    "smorzare": "damp",
    "vibrazione": "damp",
}

FUNCTIONAL_ANALOGIES: tuple[dict[str, Any], ...] = (
    {
        "function": "clean",
        "physical_field_check": "Determine whether deposit adhesion is mechanical, chemical, or biological and whether shear, thermal shock, or reverse flow releases it first.",
        "cots_analogies": (
            {"sector": "food_grade_processing", "component": "clean-in-place spray balls", "mechanism": "Targeted impinging jets remove deposits inside closed vessels without disassembly."},
            {"sector": "irrigation", "component": "backflush screen filters", "mechanism": "Momentary flow reversal detaches trapped debris from filter media."},
            {"sector": "marine_hardware", "component": "sacrificial anodes", "mechanism": "Low-cost consumable material absorbs electrochemical attack to protect the core surface."},
        ),
        "biomimetic_mechanisms": ("surface_micro_texture", "passive_flow_guidance"),
        "suggested_principles": ("inversion", "intermediary_sacrificial", "mechanical_substitution"),
    },
    {
        "function": "mix",
        "physical_field_check": "Check whether mixing is limited by macro-circulation (bulk transport), shear rate (dispersion), or molecular diffusion (residence time).",
        "cots_analogies": (
            {"sector": "food_grade_processing", "component": "helical static mixers", "mechanism": "Fixed alternating twists split and recombine laminar or turbulent streams with zero moving parts."},
            {"sector": "irrigation", "component": "Venturi injectors", "mechanism": "Local pressure drop entrains a secondary stream automatically from main-line flow."},
            {"sector": "medical_fluidics", "component": "micro-channel static mixers", "mechanism": "Small-scale serpentine turns force rapid secondary vortices at low Reynolds number."},
        ),
        "biomimetic_mechanisms": ("passive_flow_guidance", "surface_micro_texture"),
        "suggested_principles": ("free_resources", "harm_to_benefit", "segmentation_scale"),
    },
    {
        "function": "seal",
        "physical_field_check": "Identify pressure differential, cyclic movement, thermal expansion mismatch, and whether a non-contact field or compliance barrier can replace a sliding seal.",
        "cots_analogies": (
            {"sector": "medical_fluidics", "component": "duckbill check valves", "mechanism": "Elastomeric lips stay closed passively and open proportionally to forward pressure."},
            {"sector": "food_grade_processing", "component": "diaphragm pressure seals", "mechanism": "Flexible barrier isolates process fluid completely from sensors or actuators."},
            {"sector": "hvac", "component": "condensate traps", "mechanism": "Static liquid column seals gas pressure without mechanical contact or wear."},
        ),
        "biomimetic_mechanisms": ("compliant_structure", "surface_micro_texture"),
        "suggested_principles": ("mechanical_substitution", "preliminary_action", "dynamicity"),
    },
    {
        "function": "cool",
        "physical_field_check": "Locate the dominant thermal resistance (conduction, convective boundary layer, or radiation) before enlarging heat-transfer area.",
        "cots_analogies": (
            {"sector": "hvac", "component": "plate heat exchangers", "mechanism": "Corrugated thin sheets maximize surface-to-volume ratio and promote boundary-layer breakup."},
            {"sector": "hvac", "component": "louver dampers", "mechanism": "Passive or low-force vanes steer cool ambient air only where heat flux peaks."},
            {"sector": "irrigation", "component": "evaporative misting nozzles", "mechanism": "Phase-change enthalpy rejects large heat loads with low mass flow."},
        ),
        "biomimetic_mechanisms": ("passive_thermal_buoyancy", "passive_flow_guidance"),
        "suggested_principles": ("segmentation_scale", "free_resources", "local_quality_asymmetry"),
    },
    {
        "function": "support",
        "physical_field_check": "Separate continuous dead weight from transient peak loads, buckling paths, and stress concentrations at joints.",
        "cots_analogies": (
            {"sector": "marine_hardware", "component": "gimballed shackles", "mechanism": "Articulated degrees of freedom eliminate parasitic bending moments at load attachments."},
            {"sector": "marine_hardware", "component": "fairlead rollers", "mechanism": "Low-friction guiding surfaces redirect tension forces smoothly without chafing."},
            {"sector": "food_grade_processing", "component": "sanitary clamp couplings", "mechanism": "Uniform circumferential clamping enables rapid tool-free load bearing and maintenance."},
        ),
        "biomimetic_mechanisms": ("compliant_structure", "passive_thermal_buoyancy"),
        "suggested_principles": ("local_quality_asymmetry", "dynamicity", "ideal_final_result"),
    },
    {
        "function": "separate",
        "physical_field_check": "Compare density, size, wettability, electrical charge, and inertia differences to pick the widest separation gradient.",
        "cots_analogies": (
            {"sector": "irrigation", "component": "backflush screen filters", "mechanism": "Staged pore sizing traps coarse solids first and reverses flow to clear the screen."},
            {"sector": "hvac", "component": "condensate traps", "mechanism": "Phase and density separation lets heavy liquid drain while blocking gas bypass."},
            {"sector": "irrigation", "component": "air-release valves", "mechanism": "Buoyancy-driven float vents trapped gas pockets passively at high points."},
        ),
        "biomimetic_mechanisms": ("passive_flow_guidance", "surface_micro_texture"),
        "suggested_principles": ("separation", "free_resources", "segmentation_scale"),
    },
    {
        "function": "damp",
        "physical_field_check": "Check excitation frequency versus natural frequency and identify whether energy must be stored elastically, shifted off-resonance, or dissipated as heat.",
        "cots_analogies": (
            {"sector": "medical_fluidics", "component": "compliance chambers", "mechanism": "Compressible gas pocket smooths pulsating flow spikes before downstream hardware."},
            {"sector": "hvac", "component": "expansion bellows", "mechanism": "Corrugated flexible span decouples thermal or mechanical motion from rigid mounts."},
            {"sector": "hvac", "component": "acoustic silencers", "mechanism": "Reactive baffles cancel targeted frequencies without blocking mean flow."},
        ),
        "biomimetic_mechanisms": ("compliant_structure", "passive_thermal_buoyancy"),
        "suggested_principles": ("dynamicity", "preliminary_action", "harm_to_benefit"),
    },
)

_BIOMIMETICS_BY_ID = {item["id"]: item for item in BIOMIMETIC_MECHANISMS}


def _tokens(*parts: str | None) -> set[str]:
    found: set[str] = set()
    for part in parts:
        if not part:
            continue
        for token in _TOKEN_RE.findall(part.lower()):
            if len(token) > 2:
                found.add(token)
    return found


def _has_numbers(*parts: str | None) -> bool:
    return any(part and _NUMBER_RE.search(part) for part in parts)


def _score_principle(principle: dict[str, Any], query_tokens: set[str], raw_query: str) -> tuple[int, list[str]]:
    if not query_tokens:
        return 0, []
    score = 0
    matched: set[str] = set()
    axes = set(principle["contradiction_axes"])
    keywords = set(principle["keywords"])
    pid = str(principle["id"])
    pid_tokens = _tokens(pid)
    haystack = " ".join([
        str(principle["title"]),
        str(principle["summary"]),
        str(principle["prompt"]),
        " ".join(principle["examples"]),
    ]).lower()

    for token in sorted(query_tokens):
        if token == pid or token in pid_tokens or token in axes:
            score += 3
            matched.add(token)
        elif token in keywords:
            score += 2
            matched.add(token)
        elif token in haystack:
            score += 1
            matched.add(token)

    if pid.replace("_", " ") in raw_query.lower():
        score += 3
        matched.add(pid)
    return score, sorted(matched)


def _qualitative_field_check() -> dict[str, Any]:
    return {
        "rule": str(QUALITATIVE_FIELD_CHECK["rule"]),
        "fields": list(QUALITATIVE_FIELD_CHECK["fields"]),
        "questions": list(QUALITATIVE_FIELD_CHECK["questions"]),
    }


def _principles_result(
    *,
    improving: str | None = None,
    worsening: str | None = None,
    contradiction: str | None = None,
    problem: str | None = None,
) -> dict[str, Any]:
    raw_query = " ".join(part for part in (improving, worsening, contradiction, problem) if part and part.strip())
    query_tokens = _tokens(improving, worsening, contradiction, problem)
    ranked: list[dict[str, Any]] = []
    for principle in PRINCIPLES:
        score, matched = _score_principle(principle, query_tokens, raw_query)
        ranked.append({
            **principle,
            "examples": list(principle["examples"]),
            "contradiction_axes": list(principle["contradiction_axes"]),
            "keywords": list(principle["keywords"]),
            "score": score,
            "matched_terms": matched,
        })
    if query_tokens:
        ranked.sort(key=lambda item: (-item["score"], item["rank"]))
    top_matches = [item["id"] for item in ranked if item["score"] > 0]
    payload: dict[str, Any] = {
        "mode": "principles",
        "filtered": bool(query_tokens),
        "query": {
            "improving": improving or "",
            "worsening": worsening or "",
            "contradiction": contradiction or "",
            "problem": problem or "",
        },
        "top_matches": top_matches,
        "count": len(ranked),
        "principles": ranked,
        "qualitative_field_check": _qualitative_field_check(),
    }
    if query_tokens and not top_matches:
        payload["note"] = "No direct keyword match; all 12 principles are returned in canonical order."
    return payload


def _nine_windows_result(
    *,
    problem: str | None = None,
    system: str | None = None,
    subsystem: str | None = None,
    supersystem: str | None = None,
) -> dict[str, Any]:
    sys_name = (system or "").strip() or "the system"
    sub_name = (subsystem or "").strip() or f"the key parts/interfaces inside {sys_name}"
    sup_name = (supersystem or "").strip() or f"the environment, utilities, and neighbors around {sys_name}"
    prob_clause = f" regarding '{problem.strip()}'" if problem and problem.strip() else ""

    matrix = {
        "subsystem": {
            "before": {
                "label": "Subsystem / Before",
                "question": f"How were {sub_name} fabricated, coated, assembled, or pre-conditioned before operation{prob_clause}?",
                "check": "Residual stress, surface finish, tolerances, cleanliness.",
            },
            "during": {
                "label": "Subsystem / During",
                "question": f"Which local interface or element in {sub_name} sees the peak load, gradient, or wear{prob_clause}?",
                "check": "Hotspots, boundary layer, micro-motion, fatigue crack origin.",
            },
            "after": {
                "label": "Subsystem / After",
                "question": f"How do {sub_name} degrade, foul, relax, or separate for replacement after duty{prob_clause}?",
                "check": "Inspection access, sacrificial layers, disassembly cost.",
            },
        },
        "system": {
            "before": {
                "label": "System / Before",
                "question": f"What happens during startup, filling, priming, or transport of {sys_name}{prob_clause}?",
                "check": "Transient spikes, trapped air, thermal ramp, pre-loading.",
            },
            "during": {
                "label": "System / During",
                "question": f"What primary contradiction limits {sys_name} during normal and extreme duty{prob_clause}?",
                "check": "Coupled energy/mass balances and governing physical fields.",
            },
            "after": {
                "label": "System / After",
                "question": f"What happens during shutdown, draining, cleaning, or end-of-life of {sys_name}{prob_clause}?",
                "check": "Backflush/drainability, recyclability, residual hazard.",
            },
        },
        "supersystem": {
            "before": {
                "label": "Supersystem / Before",
                "question": f"What upstream conditions in {sup_name} create the problem before reaching {sys_name}{prob_clause}?",
                "check": "Feed quality, ambient swings, upstream filtration, supply stability.",
            },
            "during": {
                "label": "Supersystem / During",
                "question": f"Which free energy, flow, gravity, buoyancy, or support exists in {sup_name} during operation{prob_clause}?",
                "check": "Free resources, external loads, mounting compliance, adjacent heat sinks.",
            },
            "after": {
                "label": "Supersystem / After",
                "question": f"Where do waste streams, rejected heat, or downstream impacts go in {sup_name}{prob_clause}?",
                "check": "Closed-loop reuse, buffering, downstream fouling/noise.",
            },
        },
    }
    return {
        "mode": "nine_windows",
        "axes": {
            "levels": ["subsystem", "system", "supersystem"],
            "times": ["before", "during", "after"],
        },
        "context": {
            "problem": (problem or "").strip(),
            "system": sys_name,
            "subsystem": sub_name,
            "supersystem": sup_name,
        },
        "matrix": matrix,
        "qualitative_field_check": _qualitative_field_check(),
    }


def _expand_analogy(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "function": entry["function"],
        "physical_field_check": entry["physical_field_check"],
        "cots_analogies": [dict(item) for item in entry["cots_analogies"]],
        "biomimetic_mechanisms": [dict(_BIOMIMETICS_BY_ID[mid]) for mid in entry["biomimetic_mechanisms"]],
        "suggested_principles": list(entry["suggested_principles"]),
    }


def _cross_domain_result(
    *,
    function: str | None = None,
    problem: str | None = None,
) -> dict[str, Any]:
    raw_fn = (function or "").strip().lower()
    canonical: str | None = None
    if raw_fn:
        canonical = _FUNCTION_ALIASES.get(raw_fn)
        if canonical is None:
            for token in _tokens(raw_fn):
                if token in _FUNCTION_ALIASES:
                    canonical = _FUNCTION_ALIASES[token]
                    break

    matched_entries: list[dict[str, Any]] = []
    if canonical is not None:
        matched_entries = [_expand_analogy(entry) for entry in FUNCTIONAL_ANALOGIES if entry["function"] == canonical]
    else:
        query_tokens = _tokens(function, problem)
        if query_tokens:
            scored: list[tuple[int, int, dict[str, Any]]] = []
            for idx, entry in enumerate(FUNCTIONAL_ANALOGIES):
                text = " ".join([
                    entry["function"],
                    entry["physical_field_check"],
                    " ".join(f"{a['sector']} {a['component']} {a['mechanism']}" for a in entry["cots_analogies"]),
                ]).lower()
                score = sum(
                    2 if token in _FUNCTION_ALIASES and _FUNCTION_ALIASES[token] == entry["function"] else 1
                    for token in query_tokens
                    if token in text or (_FUNCTION_ALIASES.get(token) == entry["function"])
                )
                if score > 0:
                    scored.append((score, idx, entry))
            scored.sort(key=lambda item: (-item[0], item[1]))
            matched_entries = [_expand_analogy(entry) for _, _, entry in scored]
            if matched_entries:
                canonical = matched_entries[0]["function"]
        if not matched_entries:
            matched_entries = [_expand_analogy(entry) for entry in FUNCTIONAL_ANALOGIES]

    return {
        "mode": "cross_domain",
        "requested_function": (function or "").strip(),
        "matched_function": canonical,
        "available_functions": [entry["function"] for entry in FUNCTIONAL_ANALOGIES],
        "sectors": [{"sector": s["sector"], "components": list(s["components"])} for s in COTS_SECTORS],
        "biomimetic_mechanisms": [dict(item) for item in BIOMIMETIC_MECHANISMS],
        "analogies": matched_entries,
        "qualitative_field_check": _qualitative_field_check(),
    }


def _frontier_brief_result(
    *,
    problem: str | None = None,
    improving: str | None = None,
    worsening: str | None = None,
    contradiction: str | None = None,
    constraints: str | None = None,
    function: str | None = None,
    system: str | None = None,
) -> dict[str, Any]:
    target = (contradiction or "").strip()
    if not target and (improving or worsening):
        target = f"improving {(improving or '<target quantity>').strip()} without worsening {(worsening or '<penalized quantity>').strip()}"
    phenomenon = (problem or "").strip() or (system or "").strip() or "<abstract physical phenomenon>"
    if function and function.strip():
        phenomenon = f"{phenomenon} (core function: {function.strip()})"
    if not target:
        target = "improving <primary target quantity> without worsening <penalized quantity>"
    limits = (constraints or "").strip() or "<generic operating regime with >=2x wide ranges, ambient free resources, hard physical limits>"

    line1 = f"Physics: {phenomenon}; trade-off is {target}."
    line2 = f"Regime & constraints: {limits}; no private geometry, names, or exact project numbers."
    line3 = "Ask: Propose distinct physical mechanisms (TRIZ, COTS from unrelated industries, functional biomimetics), first failure mode for each, and one cheap discriminating test."

    principles_ranked = _principles_result(
        improving=improving,
        worsening=worsening,
        contradiction=contradiction,
        problem=problem or function,
    )
    suggested = principles_ranked["top_matches"] or ["separation", "free_resources", "ideal_final_result"]
    has_nums = _has_numbers(problem, improving, worsening, contradiction, constraints, function, system)
    privacy_note = (
        "Input contains numeric values: replace exact design numbers with wide order-of-magnitude ranges "
        "(spanning at least 2x) and remove names/geometry before sending to jarvis_frontier_ask or jarvis_consult."
        if has_nums
        else "Keep only abstract physics and wide ranges (at least 2x span); never paste project names, geometry, or exact numbers."
    )
    return {
        "mode": "frontier_brief",
        "lines": [line1, line2, line3],
        "template": "\n".join((line1, line2, line3)),
        "contains_numeric_values": has_nums,
        "privacy_note": privacy_note,
        "suggested_principles": suggested,
        "qualitative_field_check": _qualitative_field_check(),
    }


def run_triz(
    *,
    mode: str = "principles",
    improving: str | None = None,
    worsening: str | None = None,
    contradiction: str | None = None,
    problem: str | None = None,
    system: str | None = None,
    subsystem: str | None = None,
    supersystem: str | None = None,
    function: str | None = None,
    constraints: str | None = None,
) -> dict[str, Any]:
    """Run the pure deterministic TRIZ tool for the requested mode."""
    normalized = (mode or "principles").strip().lower()
    if normalized == "principles":
        return _principles_result(
            improving=improving,
            worsening=worsening,
            contradiction=contradiction,
            problem=problem,
        )
    if normalized == "nine_windows":
        return _nine_windows_result(
            problem=problem,
            system=system,
            subsystem=subsystem,
            supersystem=supersystem,
        )
    if normalized == "cross_domain":
        return _cross_domain_result(function=function, problem=problem)
    if normalized == "frontier_brief":
        return _frontier_brief_result(
            problem=problem,
            improving=improving,
            worsening=worsening,
            contradiction=contradiction,
            constraints=constraints,
            function=function,
            system=system,
        )
    raise ValueError(f"unsupported mode: {mode}")


def dispatch_triz_tool(call: StructuredToolCall) -> tuple[dict[str, Any] | None, str]:
    """Dispatch a session-scoped read-only ``jarvis_triz`` broker tool call."""
    if call.session_ref is None or not call.session_ref.workspace_id:
        return None, "capability_denied"
    arguments = dict(call.arguments)
    arguments.pop("tool_name", None)
    arguments.pop("grant_id", None)
    if not set(arguments) <= _ARGUMENTS:
        return None, "invalid_arguments"
    for value in arguments.values():
        if value is not None and not isinstance(value, str):
            return None, "invalid_arguments"
    mode = (arguments.get("mode") or "principles").strip().lower()
    if mode not in VALID_MODES:
        return None, "invalid_arguments"
    return run_triz(
        mode=mode,
        improving=arguments.get("improving"),
        worsening=arguments.get("worsening"),
        contradiction=arguments.get("contradiction"),
        problem=arguments.get("problem"),
        system=arguments.get("system"),
        subsystem=arguments.get("subsystem"),
        supersystem=arguments.get("supersystem"),
        function=arguments.get("function"),
        constraints=arguments.get("constraints"),
    ), ""
