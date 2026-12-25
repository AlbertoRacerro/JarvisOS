"""Method sheets: for a calculation that comes back often, when it holds, usual sizes, common mistakes, a second route.

The answer is written with them and the check after it is made against them. Usual values are orders of magnitude from
the handbook named in each sheet: they show that a number is odd, they do not replace the data of the case.
"""

from __future__ import annotations

import re
from typing import Any


def _sheet(sheet_id: str, title: str, words: str, holds: str, usual: str, mistakes: str, second_route: str,
           source: str) -> dict[str, Any]:
    return {"id": sheet_id, "source": "builtin", "title": title, "domain": "process", "situation_tags": tuple(words.split()),
            "summary": f"Holds when: {holds}",
            "checklist": (f"Usual sizes: {usual}", f"Common mistakes: {mistakes}", f"Second route: {second_route}",
                          f"Handbook: {source}")}


METHOD_SHEETS: tuple[dict[str, Any], ...] = (
    _sheet(
        "method-pressure-drop", "Pressure drop in pipes",
        "pressure drop pipe pipes tube tubes friction head loss losses hydraulic velocity reynolds darcy flow "
        "perdita perdite carico tubo tubi tubazione tubazioni attrito pressione velocità portata idraulica curve raccordi",
        "the pipe is full, one phase, steady flow, water-like fluid. Laminar below Re 2300, turbulent above 4000; in "
        "between give a range.",
        "liquids run at 0.5–2.5 m/s; Darcy friction factor about 0.02–0.03 in small smooth pipes; roughness 0.0015 mm "
        "plastic, 0.045 mm steel; K about 0.3–0.9 for a 90° bend, 0.5 sharp inlet, 1 outlet.",
        "mixing Darcy and Fanning factors (4 times); nominal instead of inner diameter (the loss goes with about D to "
        "minus 5); counting height in a closed full loop, where it cancels; leaving out bends, valves and nodes, which "
        "often dominate a short loop; ignoring trapped gas.",
        "Blasius, f = 0.316/Re^0.25, for smooth pipes with Re 4000–100000; the loss must grow about with v^1.75–2.",
        "Crane TP-410; White, Fluid Mechanics"),
    _sheet(
        "method-pump", "Pump size and power",
        "pump pumps pumping power head flow circulation recirculation turnover energy efficiency npsh "
        "pompa pompe pompaggio potenza prevalenza portata ricircolo circolazione consumo energia efficienza rendimento",
        "the operating point is where the pump curve meets the curve of the circuit, not the catalogue maximum.",
        "hydraulic power is 28 W for 1 m³/h at 1 bar; from socket to water about 5–25% below 100 W, 20–50% below 1 kW, "
        "60–80% for large pumps.",
        "adding the static height of a closed loop; using the best efficiency away from its point; a turnover time that "
        "leaves out tanks and nodes from the volume; tubes in parallel share the flow, tubes in series add their losses; "
        "suction too low (cavitation).",
        "power = flow × pressure / efficiency, then flow = whole volume / turnover time and velocity = flow / open area: "
        "the three must agree.",
        "Perry's Chemical Engineers' Handbook; Karassik, Pump Handbook"),
    _sheet(
        "method-heat", "Heating, cooling and temperature",
        "heat cooling heating temperature thermal exchanger exchange convection insulation evaporation solar radiator fan "
        "calore termico termica scambio scambiatore raffreddare raffreddamento riscaldare riscaldamento temperatura "
        "convezione isolamento evaporazione sole solare ventola",
        "the energy balance is closed first: what comes in, what leaves, what is stored. The exchange formula comes after.",
        "h in W/(m² K): still air 2–10 (about 5 more by radiation), blown air 10–100, still water 50–1000, moving water "
        "500–10000. Full sun up to 1000 W/m². Evaporating 1 kg of water takes 0.68 kWh. 1 kW warms 1 m³ of water by "
        "0.86 °C per hour.",
        "the worst side sets the whole exchange, so improving the other changes little; plastic walls insulate (0.2 W/(m K)); "
        "forgetting sun, radiation or evaporation; a cooler can never go below the air it uses, unless water evaporates; "
        "a steady formula for something that warms over hours.",
        "time constant = mass × heat capacity / (U × area), and heat = flow × heat capacity × temperature change.",
        "Incropera, Fundamentals of Heat and Mass Transfer"),
    _sheet(
        "method-gas-exchange", "Gas exchange between bubbles or air and water",
        "gas oxygen co2 kla degassing stripping bubble bubbles sparger aeration dissolved transfer absorption carbon "
        "ossigeno anidride carbonica degasaggio degassamento bolle bolla insufflazione aerazione disciolto trasferimento "
        "assorbimento carbonio gorgogliamento",
        "rate = kLa × (concentration at equilibrium − concentration in the water), with kLa measured in a similar "
        "geometry, gas flow and liquid.",
        "oxygen in equilibrium with air at 25 °C: 8.3 mg/L fresh water, 6.8 mg/L sea water; kLa about 0.001–0.01 1/s in "
        "gently bubbled columns and tubes, up to 0.1 in stirred tanks; photosynthesis gives about 1.5–2 g of oxygen and "
        "takes about 1.8 g of CO2 per gram of dry biomass; kLa of CO2 is about 0.9 of that of oxygen.",
        "a kLa taken from another scale or geometry; equilibrium for air when the gas is pure or under pressure (it "
        "scales with partial pressure); forgetting that CO2 reacts in water and shifts pH; judging a tube by its average "
        "when the gas builds up along its length.",
        "a balance along the tube: longest length = velocity × allowed rise of oxygen / production per volume.",
        "Garcia-Ochoa and Gomez, Biotechnology Advances 27 (2009); Chisti, Airlift Bioreactors"),
    _sheet(
        "method-buoyancy", "Floating, sinking and stability",
        "buoyancy floating float floats sink draft ballast stability weight displacement mooring submerged "
        "galleggiamento galleggiante galleggiare galleggia galleggianti affonda affondare spinta zavorra stabilità peso "
        "pescaggio immersione immerso ormeggio",
        "weight equals displaced water at the waterline, and the centre of weight is checked against the metacentre; still "
        "water only.",
        "kg/m³: sea water 1025, fresh 1000, HDPE 950, PMMA 1190, PVC 1400, steel 7850. One litre of trapped air lifts "
        "about 1 kg.",
        "a tube full of the same water neither lifts nor sinks: only its wall counts; leaving out nodes, sensors, water "
        "taken up, fouling and the downward pull of the moorings; enough lift but no stability; free water moving inside "
        "a half-full volume; calm-water numbers used for waves.",
        "GM = KB + I/V − KG must be positive with a margin, and the reserve of buoyancy is stated as a choice.",
        "Biran and López-Pulido, Ship Hydrostatics and Stability"),
)


def method_sheets_for(text: str, *, limit: int = 2) -> list[dict[str, Any]]:
    """The sheets this text is about: at least two of a sheet's words, the best first."""
    words = set(re.findall(r"[a-zà-ÿ0-9]+", text.lower()))
    scored = [(len(words & set(sheet["situation_tags"])), sheet) for sheet in METHOD_SHEETS]
    return [sheet for hits, sheet in sorted(scored, key=lambda item: -item[0]) if hits >= 2][:limit]


def method_sheets_text(text: str) -> str | None:
    found = method_sheets_for(text)
    if not found:
        return None
    return "\n\n".join(["Method sheets for this kind of calculation (reference, not the data of the case):",
                        *("\n".join([sheet["title"], f"- {sheet['summary']}", *(f"- {line}" for line in sheet["checklist"])])
                          for sheet in found)])
