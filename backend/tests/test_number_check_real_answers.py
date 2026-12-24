"""The number check on what models really wrote: it speaks up for invented numbers, and only for those."""

import pytest

from app.modules.agents.hermes.provenance import (
    NumericEvidence,
    corrected_answer,
    extract_prompt_numeric_evidence,
    extract_tool_numeric_evidence,
    own_script_constants,
    pre_answer_findings,
)


def _python(code: str, output: str, known: list[NumericEvidence]) -> list[NumericEvidence]:
    constants = own_script_constants(code, known)
    found = extract_tool_numeric_evidence(tool_name="jarvis_python", call_id="c", result={"text": output})
    return [NumericEvidence(e.value, e.source_ref, e.tool_name, e.tool_call_id, None, constants) for e in found]


@pytest.mark.parametrize("answer", [
    "0,3 bar equivalgono a **3,06 m** (con ρ = 1000 kg/m³ e g = 9,81 m/s²).",
    "30 000 Pa / (1000 kg/m³ × 9,80665 m/s²) = 3,059148638933785 m",
    r"$h=\frac{\Delta p}{\rho g}$, $\rho=998{,}2\ \mathrm{kg/m^3}$, $g=9{,}80665\ \text{m/s}^2$: $h = 3{,}065$ m, $0{,}3\cdot10^{5}$ Pa",
])
def test_known_constants_and_formulas_raise_no_doubt(answer: str) -> None:
    asked = extract_prompt_numeric_evidence("Quanti metri di colonna d'acqua sono 0,3 bar?")
    calculated = _python("p = 0.3e5; print(p / (1000 * 9.80665), p / (998.2 * 9.80665))",
                         "3.059148638933785 3.064665035998582", asked)
    assert pre_answer_findings(answer, [*asked, *calculated], []) == []


def test_flowsheet_results_and_revision_codes_raise_no_doubt() -> None:
    result = {"units": [{"id": "P1", "shaft_kw": 0.286768, "outlet_bar": 3.0, "flow_m3_h": 3.61309}]}
    evidence = extract_tool_numeric_evidence(tool_name="jarvis_process_act", call_id="c", result=result)
    answer = "La pompa assorbe 286,8 W (0.286768 kW) a 3 bar, 3,6 m³/h (revisione 5:039106b9b30e0eb2, ISO 2768-f)."
    assert pre_answer_findings(answer, evidence, []) == []


def test_an_assumption_is_flagged_only_when_the_answer_hides_it() -> None:
    asked = extract_prompt_numeric_evidence("Potenza per 5 L/s con 2 bar?")
    evidence = [*asked, *_python("eta = 0.62; print(5e-3 * 2e5 / eta)", "1612.9", asked)]
    hidden = pre_answer_findings("Servono 1613 W.", evidence, [])
    assert [(f["raw"], f["own_constants"]) for f in hidden] == [("1613", ["0.62"])]
    assert pre_answer_findings("Servono 1,6 kW, assumendo un rendimento di 0,62.", evidence, []) == []


def test_an_invented_number_is_still_flagged() -> None:
    evidence = extract_prompt_numeric_evidence("Tubo da 50 mm e 20 m.")
    raws = [f["raw"] for f in pre_answer_findings("La letteratura riporta 7,42 W e 1.873 ore su 20 m.", evidence, [])]
    assert raws == ["7,42", "1.873"]


def test_corrections_change_only_their_words() -> None:
    draft = "Answer: Servono **1613 W**.\n\nLa portata è 5 L/s."
    assert corrected_answer(draft, "OK") == draft
    reply = 'Answer: "**1613 W**" => "**1613 W** (rendimento assunto 0,62)"\n<non presente> => <altro>'
    assert corrected_answer(draft, reply) == draft.replace("**1613 W**", "**1613 W** (rendimento assunto 0,62)")
    assert corrected_answer(draft, "Servono 1500 W.\n\nHo rifatto il conto.") is None
    assert corrected_answer(draft, '{"tool_calls":[{"name":"jarvis_python","arguments":{}}]}') is None
