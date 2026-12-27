"""Bounded, offline checks of a completed Hermes answer.

Warnings are intentionally generic: neither answer fragments nor tool values enter events.
"""
from __future__ import annotations

import re
from math import isfinite
from typing import Any

from app.modules.process_kernel.units import parse_unit_token, unit_registry

_QUANTITY = re.compile(
    r"(?<![\w.])(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*"
    r"(%|[A-Za-zµ°][A-Za-zµ°0-9/*^.\-·²³]*(?:\([A-Za-zµ°0-9/*^.\-·²³]+\))?[A-Za-zµ°0-9/*^.\-·²³]*)(?!\w)"
)
_ENGINEERING = re.compile(
    r"^(?:kg|mg|g|m|cm|mm|km|L|mL|Pa|kPa|MPa|mPa|bar|K|kelvin|°C|W|kW|MW|GW|J|kJ|MJ|s|h|mol|N|kN|MN|Hz|ppm|psi|[A-Za-z]+/(?:m|s|L))",
    re.I,
)
_UNAMBIGUOUS_SI_PREFIX = re.compile(r"^(?:kg|mg|cm|mm|km|kpa|mpa|kw|mw|gw|kj|mj|kn|mn|hz|psi)", re.I)


def _is_prose_word_not_unit(token: str) -> bool:
    """Ignore ordinary prose words (e.g. '12 mesi', '142 spin-off') and proper nouns (e.g. '2Elena') that share a unit prefix."""
    if len(token) < 2 or _UNAMBIGUOUS_SI_PREFIX.match(token):
        return False
    # Ignore TitleCase proper nouns (length >= 5, e.g. 'Marco', 'Elena') glued after a digit.
    if (
        len(token) >= 5
        and token.isalpha()
        and token[0].isupper()
        and token[1:].islower()
        and not token.startswith("Pa")
        and any(ch in "aeiouàèéìòù" for ch in token[1:])
    ):
        return True
    segments = token.split("-")
    if not all(seg and seg.isalpha() and seg.islower() for seg in segments):
        return False
    return any(ch in "aeiouàèéìòù" for seg in segments for ch in seg)
_NONNEGATIVE = re.compile(r"\b(?:density|volume)\s*(?:is|of|=|:)?\s*(-\d+(?:\.\d+)?)\b", re.I)
_ABSOLUTE_PRESSURE = re.compile(r"\b(?:absolute\s+pressure|pressure\s*\(absolute\))\s*(?:is|of|=|:)?\s*(-\d+(?:\.\d+)?)\b", re.I)
_TOTAL = re.compile(r"\b(?:total|sum|combined|components?)\s*(?:is|of|=|:)?\s*(\d+(?:\.\d+)?)\s*%", re.I)

_ESTIMATE_MARKER = re.compile(
    r"\b(?:back[- ]of[- ]envelope|order[- ]of[- ]magnitude|estimated?|approx(?:imate)?|rough|stima(?:t[oa])?|ordine\s+di\s+grandezza)\b",
    re.I,
)
_CALC_MARKER = re.compile(
    r"\b(?:real\s+calculation|calculated|calculation|computed|final\s+result|final\s+value|calcolat[oa]|calcolo|risultato)\b",
    re.I,
)
_ESTIMATE_OVERRIDE = re.compile(r"\b(?:estimated\s+(?:result|value|calculation)|risultato\s+stimat[oa])\b", re.I)
_SENTENCE_BOUNDARY = re.compile(r"(?<!\bapprox)(?<!\bca)(?<!\be\.g)(?<!\bi\.e)\.\s+|\n+")
_QUANTITY_FILLER_WORDS = frozenset(
    {
        "a",
        "an",
        "amount",
        "approx",
        "approximately",
        "are",
        "as",
        "at",
        "by",
        "ca",
        "con",
        "da",
        "degli",
        "dei",
        "del",
        "della",
        "delle",
        "dello",
        "di",
        "e",
        "equal",
        "equals",
        "era",
        "final",
        "finale",
        "for",
        "from",
        "give",
        "gives",
        "gli",
        "i",
        "il",
        "in",
        "is",
        "la",
        "le",
        "lo",
        "number",
        "of",
        "output",
        "per",
        "quantity",
        "real",
        "reale",
        "result",
        "risultato",
        "sono",
        "the",
        "to",
        "un",
        "una",
        "uno",
        "valore",
        "value",
        "was",
        "were",
        "with",
    }
)
_MAX_PAIR_LOOKAHEAD = 8
_MAX_PAIR_CHAR_DISTANCE = 500

_MARKDOWN_LINK = re.compile(r"\[[^\]]+\]\(([^)]*)\)")
_BARE_URL = re.compile(r"https?://([^\s)\]>\"']*)")

VERIFIED_REFERENCE_VALUES: tuple[dict[str, Any], ...] = (
    {
        "name": "freshwater_density",
        "aliases": (
            "freshwater density",
            "fresh water density",
            "water density",
            "density of water",
            "densita dell'acqua",
            "densità dell'acqua",
        ),
        "value": 1000.0,
        "unit": "kg/m3",
        "tolerance_factor": 10.0,
        "source": "NIST Chemistry WebBook / Perry's Chemical Engineers' Handbook",
    },
    {
        "name": "seawater_density",
        "aliases": (
            "seawater density",
            "sea water density",
            "density of seawater",
            "densita acqua di mare",
            "densità dell'acqua di mare",
        ),
        "value": 1025.0,
        "unit": "kg/m3",
        "tolerance_factor": 10.0,
        "source": "UNESCO / ITS-90 Standard Seawater Properties",
    },
    {
        "name": "water_dynamic_viscosity_20c",
        "aliases": (
            "water dynamic viscosity",
            "dynamic viscosity of water",
            "viscosity of water",
            "water viscosity",
            "viscosita dell'acqua",
            "viscosità dell'acqua",
        ),
        "value": 1.002e-3,
        "unit": "Pa*s",
        "tolerance_factor": 10.0,
        "source": "NIST Chemistry WebBook (IAPWS-95, 20 deg C)",
    },
    {
        "name": "standard_atmospheric_pressure",
        "aliases": (
            "standard atmospheric pressure",
            "atmospheric pressure",
            "standard atmosphere",
            "pressione atmosferica",
        ),
        "value": 101.325,
        "unit": "kPa",
        "tolerance_factor": 10.0,
        "source": "ISO 2533 / NIST Standard Atmosphere",
    },
    {
        "name": "standard_gravity",
        "aliases": (
            "standard gravity",
            "gravitational acceleration",
            "acceleration due to gravity",
            "gravity",
            "accelerazione di gravita",
            "accelerazione di gravità",
        ),
        "value": 9.80665,
        "unit": "m/s2",
        "tolerance_factor": 10.0,
        "source": "CGPM / NIST CODATA (g_n = 9.80665 m/s2)",
    },
    {
        "name": "water_specific_heat",
        "aliases": (
            "water specific heat capacity",
            "specific heat of water",
            "water specific heat",
            "calore specifico dell'acqua",
        ),
        "value": 4184.0,
        "unit": "J/(kg*K)",
        "tolerance_factor": 10.0,
        "source": "NIST Chemistry WebBook / Perry's Chemical Engineers' Handbook",
    },
    {
        "name": "air_density_20c",
        "aliases": (
            "air density",
            "density of air",
            "densita dell'aria",
            "densità dell'aria",
        ),
        "value": 1.204,
        "unit": "kg/m3",
        "tolerance_factor": 10.0,
        "source": "ISO 2533 / NIST Standard Reference Air (20 deg C, 1 atm)",
    },
)

_REFERENCE_ALIAS_INDEX: tuple[tuple[str, dict[str, Any]], ...] = tuple(
    sorted(
        ((alias, entry) for entry in VERIFIED_REFERENCE_VALUES for alias in entry["aliases"]),
        key=lambda item: len(item[0]),
        reverse=True,
    )
)


def _normalize_unit_text(unit: str) -> str:
    return unit.replace("·", "*").replace("²", "2").replace("³", "3")


def _convert_magnitude(registry: Any, value: float, from_unit: str, to_unit: str) -> float | None:
    try:
        src = parse_unit_token(_normalize_unit_text(from_unit))
        dst = parse_unit_token(_normalize_unit_text(to_unit))
        return float((value * registry.Unit(src)).to(dst).magnitude)
    except Exception:
        return None


def _classify_clause(clause: str) -> str | None:
    if _ESTIMATE_OVERRIDE.search(clause):
        return "estimate"
    est_matches = list(_ESTIMATE_MARKER.finditer(clause))
    calc_matches = list(_CALC_MARKER.finditer(clause))
    if not est_matches and not calc_matches:
        return None
    last_est = est_matches[-1].end() if est_matches else -1
    last_calc = calc_matches[-1].end() if calc_matches else -1
    return "estimate" if last_est > last_calc else "calc"


def _extract_quantity_label(clause: str) -> str:
    segment = re.split(r"[;\n]|\.\s+", clause)[-1]
    cleaned = _ESTIMATE_OVERRIDE.sub(" ", segment)
    cleaned = _ESTIMATE_MARKER.sub(" ", cleaned)
    cleaned = _CALC_MARKER.sub(" ", cleaned)
    tokens = [
        tok
        for tok in re.findall(r"[a-zà-ü0-9_]+", cleaned.lower())
        if tok not in _QUANTITY_FILLER_WORDS
    ]
    return " ".join(tokens)


def _labels_compatible(label_a: str, label_b: str) -> bool:
    if not label_a or not label_b:
        return True
    return label_a == label_b


def _has_estimate_calc_mismatch(
    registry: Any,
    items: list[tuple[str, float, str, int, int, str]],
) -> bool:
    """Pair estimate and calc items structurally without reuse and check 10x divergence.

    Each item is (role, value, unit, pos, sentence_id, quantity_label).
    Pass 1 pairs within the same sentence; Pass 2 pairs remaining unpaired items
    within a bounded character distance. Both preserve forward and reverse order.
    """
    n = len(items)
    used = [False] * n

    def pair_pass(*, same_sentence_only: bool) -> bool:
        for i in range(n):
            if used[i]:
                continue
            role_i, val_i, unit_i, pos_i, sent_i, label_i = items[i]
            if val_i == 0:
                continue
            lookahead_end = min(n, i + 1 + _MAX_PAIR_LOOKAHEAD)
            for j in range(i + 1, lookahead_end):
                if used[j]:
                    continue
                role_j, val_j, unit_j, pos_j, sent_j, label_j = items[j]
                if pos_j - pos_i > _MAX_PAIR_CHAR_DISTANCE:
                    break
                if same_sentence_only and sent_j != sent_i:
                    break
                if role_j == role_i or val_j == 0:
                    continue
                if not _labels_compatible(label_i, label_j):
                    continue
                if role_i == "estimate":
                    est_val, est_unit, calc_val, calc_unit = val_i, unit_i, val_j, unit_j
                else:
                    est_val, est_unit, calc_val, calc_unit = val_j, unit_j, val_i, unit_i
                converted_est = _convert_magnitude(registry, est_val, est_unit, calc_unit)
                if converted_est is None or converted_est == 0:
                    continue
                used[i] = True
                used[j] = True
                ratio = abs(calc_val / converted_est)
                if ratio >= 10 or ratio <= 0.1:
                    return True
                break
        return False

    return pair_pass(same_sentence_only=True) or pair_pass(same_sentence_only=False)


def _has_malformed_link(text: str) -> bool:
    for match in _MARKDOWN_LINK.finditer(text):
        target = match.group(1).strip()
        if not target:
            return True
        # Strip optional markdown link title: [label](https://example.com "Title")
        url_part = re.sub(r'\s+(?:"[^"]*"|\'[^\']*\')\s*$', "", target)
        if re.search(r"\s", url_part):
            return True
        if url_part.startswith(("http://", "https://")):
            host = url_part.split("://", 1)[1].split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
            if not host or host.startswith((":", ".")):
                return True
    for match in _BARE_URL.finditer(text):
        rest = match.group(1)
        host = rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        if not host or host.startswith((":", ".")):
            return True
    return False


def verify_answer(final_response: str, turn_tool_outputs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Return event-safe checks; unexpected input only skips checks."""
    checks: list[dict[str, str]] = []

    def warn(kind: str, summary: str) -> None:
        if len(checks) < 20 and not any(c["kind"] == kind and c["summary"] == summary for c in checks):
            checks.append({"kind": kind, "severity": "warning", "summary": summary[:200]})

    try:
        text = final_response[:100_000] if isinstance(final_response, str) else ""
        quantities: list[tuple[float, str, int, int]] = []
        for match in _QUANTITY.finditer(text):
            value, unit = float(match[1]), match[2].rstrip(".")
            if not unit or not isfinite(value):
                continue
            if unit == "%":
                quantities.append((value, unit, match.start(), match.end()))
                continue
            if not _ENGINEERING.match(unit) or len(unit) > 25:
                continue
            try:
                parse_unit_token(_normalize_unit_text(unit))
            except Exception:
                if not _is_prose_word_not_unit(unit):
                    warn("unit", "An engineering unit in the answer is unrecognised or malformed.")
                continue
            quantities.append((value, unit, match.start(), match.end()))
            if value < 0 and unit.lower() in {"k", "kelvin"}:
                warn("physical_bounds", "An absolute Kelvin temperature is negative.")

        if _NONNEGATIVE.search(text) or _ABSOLUTE_PRESSURE.search(text):
            warn("physical_bounds", "An absolute density, volume, or pressure is negative.")
        if any(float(m[1]) > 100 for m in _TOTAL.finditer(text)):
            warn("physical_bounds", "A bounded percentage total exceeds 100%.")
        for match in re.finditer(r"\b(?:components?|fractions?|percentages?)\s*:\s*((?:\d+(?:\.\d+)?\s*%\s*(?:\+\s*)?){2,})", text, re.I):
            if sum(float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*%", match[1])) > 100:
                warn("physical_bounds", "A bounded component percentage sum exceeds 100%.")

        if _has_malformed_link(text):
            warn("links", "The answer contains a malformed URL or broken markdown link target.")

        registry = unit_registry()

        # Check explicitly labelled reference constants.
        for value, unit, pos, _end in quantities:
            if unit == "%":
                continue
            raw_ctx = text[max(0, pos - 70):pos].lower()
            clause_ctx = re.split(r"[\n;]|\.\s+", raw_ctx)[-1]
            best_match: tuple[int, int, dict[str, Any]] | None = None
            for alias, ref in _REFERENCE_ALIAS_INDEX:
                idx = clause_ctx.rfind(alias)
                if idx != -1:
                    candidate = (idx + len(alias), len(alias), ref)
                    if best_match is None or (candidate[0], candidate[1]) > (best_match[0], best_match[1]):
                        best_match = candidate
            if best_match is not None:
                ref = best_match[2]
                converted_ref = _convert_magnitude(registry, ref["value"], ref["unit"], unit)
                if converted_ref is not None and converted_ref != 0:
                    tol = float(ref["tolerance_factor"])
                    if value <= 0 or abs(value / converted_ref) >= tol or abs(value / converted_ref) <= 1.0 / tol:
                        warn(
                            "reference_value",
                            "An explicitly labelled physical constant differs by at least 10x from its verified reference value.",
                        )

        # Check paired back-of-envelope estimates vs calculated results (10x threshold).
        pair_items: list[tuple[str, float, str, int, int, str]] = []
        prev_end = 0
        sentence_id = 0
        for value, unit, pos, end in quantities:
            if _SENTENCE_BOUNDARY.search(text[prev_end:pos]):
                sentence_id += 1
            if unit == "%":
                prev_end = end
                continue
            clause = text[max(prev_end, pos - 80):pos]
            prev_end = end
            role = _classify_clause(clause)
            if role is not None:
                pair_items.append((role, value, unit, pos, sentence_id, _extract_quantity_label(clause)))

        if _has_estimate_calc_mismatch(registry, pair_items):
            warn(
                "estimate_vs_calc",
                "A calculated result differs by at least 10x from its paired back-of-envelope estimate.",
            )

        # Compare only a labelled answer quantity with a numeric value under the
        # same key and unit in a succeeded tool result. This avoids accidental
        # matches between unrelated numbers which happen to share a unit.
        outputs: list[tuple[str, float, str]] = []
        def collect(value: Any, depth: int = 0) -> None:
            if depth > 5 or len(outputs) >= 500:
                return
            if isinstance(value, dict):
                if isinstance(value.get("value"), (int, float)) and isinstance(value.get("unit"), str):
                    name = value.get("name") or value.get("metric") or value.get("label")
                    outputs.append((name.lower() if isinstance(name, str) else "", float(value["value"]), value["unit"]))
                for key, item in value.items():
                    if isinstance(item, dict) and isinstance(item.get("value"), (int, float)) and isinstance(item.get("unit"), str):
                        outputs.append((str(key).lower(), float(item["value"]), item["unit"]))
                    collect(item, depth + 1)
            elif isinstance(value, list):
                for item in value[:100]:
                    collect(item, depth + 1)
        for output in (turn_tool_outputs or [])[:50]:
            collect(output)
        for value, unit, pos, _end in quantities:
            if unit == "%":
                continue
            context = text[max(0, pos - 70):pos].lower()
            same_unit = [item for item in outputs if item[2] == unit]
            for name, tool_value, tool_unit in outputs:
                name_match = bool(name and (name in context or name.replace("_", " ") in context))
                if not (name_match or (len(same_unit) == 1 and (name, tool_value, tool_unit) == same_unit[0])):
                    continue
                if not isfinite(tool_value) or value == 0 or tool_value == 0:
                    continue
                converted = _convert_magnitude(registry, tool_value, tool_unit, unit)
                if converted is None or converted == 0:
                    continue
                ratio = abs(value / converted)
                if ratio >= 10 or ratio <= 0.1:
                    warn("magnitude", "An answer quantity differs by at least 10× from a same-turn tool result.")
                    break
    except Exception:
        pass
    return {"status": "warnings" if checks else "passed", "warning_count": len(checks), "checks": checks}
