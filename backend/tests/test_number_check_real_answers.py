"""The number check on what models really wrote: it speaks up for invented numbers, and only for those."""

import random
import time

import pytest

from app.modules.agents.hermes.provenance import (
    NumericEvidence,
    corrected_answer,
    extract_assistant_numbers,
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


def test_a_loss_told_in_words_matches_a_negative_result() -> None:
    evidence = _python("", "-2.4417 30000.0", [])
    assert pre_answer_findings(r"Il 2,44% in meno, a 30\\,000 Pa.", evidence, []) == []
    assert [f["raw"] for f in pre_answer_findings("Il guadagno è 2,44 euro.", evidence, [])] == ["2,44"]


def test_an_invented_number_is_still_flagged() -> None:
    evidence = extract_prompt_numeric_evidence("Tubo da 50 mm e 20 m.")
    raws = [f["raw"] for f in pre_answer_findings("La letteratura riporta 7,42 W e 1.873 ore su 20 m.", evidence, [])]
    assert raws == ["7,42", "1.873"]


def test_a_number_the_model_chose_must_be_called_an_assumption() -> None:
    asked = extract_prompt_numeric_evidence("Tubo da 8 m e 62 mm: che resa?")
    evidence = [*asked, *_python("print(7.42)", "7.42", asked)]
    assert [f["kind"] for f in pre_answer_findings("La resa è 7,42 kg.", evidence, [])] == ["own_choice"]
    assert pre_answer_findings("La resa, stimata, è 7,42 kg.", evidence, []) == []
    assert own_script_constants("eta = 0.8; k = 0.62; L = 0.062", asked) == ("0.8", "0.62")
    assert own_script_constants("eta = 0.62", extract_prompt_numeric_evidence("rendimento 62 %")) == ()


def test_common_values_and_other_units_do_not_cover_inventions() -> None:
    answer = "Resa 64 %, costo 2300 €, 4000 ore, 37 °C, 230 V, 640 mm e −5,31 bar."
    evidence = extract_prompt_numeric_evidence("La pressione è 5,31 bar.")
    assert len(pre_answer_findings(answer, evidence, [])) == 7
    assert pre_answer_findings("Servono 2000 W.", _python("print(1)", "1612.9", []), [])
    pressure = extract_prompt_numeric_evidence("Pressione 12 500 Pa, volume 1.234.567 L")
    assert pre_answer_findings("A 12 500 Pa (12,5 kPa) e 1234567 L.", pressure, []) == []


def test_few_invented_numbers_pass_among_hundreds_of_results() -> None:
    dice = random.Random(1)

    def number() -> float:
        return float(f"{dice.uniform(1, 10) * 10 ** dice.randint(-4, 4):.6g}")

    evidence = [NumericEvidence(number(), "r", "jarvis_process_read", "c") for _ in range(300)]
    invented = [f"{float(f'{number():.3g}'):f}".rstrip("0").rstrip(".") for _ in range(300)]
    missed = sum(not pre_answer_findings(f"Vale {text} kg.", evidence, []) for text in invented)
    assert missed < 0.25 * len(invented)


def test_corrections_change_only_their_words() -> None:
    draft = "Answer: Servono **1613 W** a 15 L/s.\n\n| P | 1613 W |"
    for reply in ("OK", "OK, tutto a posto.", "", "Ho controllato: 1613 è giusto.", "1613 W =>", "5 L/s => 6 L/s"):
        assert corrected_answer(draft, reply) == draft
    reply = 'Ecco:\n```\n1. "1613 W" => "1613 W (rendimento assunto 0,62)"\n<non presente> => <altro>\n```'
    assert corrected_answer(draft, reply) == draft.replace("1613 W", "1613 W (rendimento assunto 0,62)")
    again = "Answer: Servono 1500 W.\n\nHo rifatto il conto."
    assert corrected_answer(draft, again) == again


def test_a_link_to_a_source_holds_no_measures() -> None:
    answer = ("Per il nastro vale la correlazione di Manglik e Bergles "
              "([parte I](https://asmedigitalcollection.asme.org/heattransfer/article/115/4/881/411420/Heat-Transfer), "
              "doi:10.1115/1.2911383).")
    assert pre_answer_findings(answer, [], []) == []


def test_every_result_of_a_long_answer_stays_known() -> None:
    pages = " ".join(f"{index}.25" for index in range(20_000)) + " " * 100_000 + "saved in /home/user/run/out.csv, Nu = 38.83"
    evidence = extract_tool_numeric_evidence(tool_name="jarvis_python", call_id="c", result={"text": pages})
    assert pre_answer_findings("Nu vale 38,83; prima era 19999,25.", evidence, []) == []


def test_every_doubt_is_told() -> None:
    answer = ", ".join(f"{index}.37 W" for index in range(11, 41))
    assert len(pre_answer_findings(answer, [], [])) == 30


def test_a_link_in_a_table_does_not_hide_the_next_cell() -> None:
    assert [raw for raw, _ in extract_assistant_numbers("|https://x.org/a/411420|45 bar|doi:10.1000/7|3 m|")] == ["45", "3"]


def test_a_check_against_a_very_long_result_stays_quick() -> None:
    known = _python("print(1)", " ".join(f"{7 + i * 0.013:.3f}" for i in range(200_000)), [])
    started = time.perf_counter()
    findings = pre_answer_findings("Escono 1313.006 kg/h, 0.0581 m e 9999999 Pa.", known, [])
    assert time.perf_counter() - started < 2 and [finding["raw"] for finding in findings] == ["9999999"]
