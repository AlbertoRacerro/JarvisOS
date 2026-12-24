"""Deterministic engineering heuristics catalog and read-only consult retrieval (spec 412)."""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from app.modules.consult.method_sheets import METHOD_SHEETS

_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")
_POSIX_PATH_RE = re.compile(
    r"(?:^|(?<=[\s(\"'=,:]))(?:/(?:Users|home|var|tmp|etc|opt|srv|mnt|root|app|data)[^\s\"'`<>|),;]*|/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+){2,})"
)
_WIN_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'`<>|),;]+")
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)\b(api[_-]?key|token|secret|password|passwd|auth[_-]?token|bearer)\b(\s*[:=]\s*|\s+)['\"]?[A-Za-z0-9._/+=-]{8,}['\"]?"
)
_SECRET_PREFIX_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{12,}|xox[baprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{20,}|AKIA[0-9A-Z]{16})\b"
)

_MAX_EXCERPT_CHARS = 400
_ACCEPTED_CONSULT_BOOST = 2.5

BUILTIN_HEURISTICS: tuple[dict[str, Any], ...] = (
    {
        "id": "model-choice-over-parameters",
        "source": "builtin",
        "title": "Model choice matters more than parameter tuning",
        "domain": "general",
        "situation_tags": (
            "model",
            "parameters",
            "calibration",
            "tuning",
            "equations",
            "physics",
            "mismatch",
            "fit",
            "assumptions",
        ),
        "summary": (
            "Structural model choice and governing equations usually dominate accuracy over fine-tuning "
            "empirical parameters. When predictions drift across operating regimes, revisit the model structure first."
        ),
        "checklist": (
            "Check whether the governing equations capture the dominant physical mechanism in this regime.",
            "Test an alternative model structure before spending cycles fitting secondary coefficients.",
            "Verify whether fitted parameters are compensating for a missing term or boundary condition.",
        ),
    },
    {
        "id": "active-constraint-first",
        "source": "builtin",
        "title": "Identify the active constraint before optimizing",
        "domain": "general",
        "situation_tags": (
            "constraint",
            "bottleneck",
            "limiting",
            "optimization",
            "capacity",
            "margin",
            "tradeoff",
            "design",
        ),
        "summary": (
            "Find the active constraint or limiting factor before tuning secondary variables. "
            "Improving non-binding steps wastes effort and can worsen the true bottleneck."
        ),
        "checklist": (
            "List the hard physical, safety, and regulatory limits and check which one has the smallest margin.",
            "Confirm that proposed design levers actually move the limiting constraint.",
            "Re-check which constraint becomes active after the first bottleneck is relieved.",
        ),
    },
    {
        "id": "sensitivity-times-uncertainty",
        "source": "builtin",
        "title": "Prioritize inputs by sensitivity times uncertainty",
        "domain": "general",
        "situation_tags": (
            "sensitivity",
            "uncertainty",
            "measurement",
            "data",
            "experiments",
            "error",
            "variance",
            "robustness",
        ),
        "summary": (
            "Value of information scales with sensitivity multiplied by input uncertainty. "
            "Focus measurement, literature lookup, or refinement on inputs that are both influential and uncertain."
        ),
        "checklist": (
            "Rank key inputs by normalized output sensitivity multiplied by plausible uncertainty range.",
            "Avoid refining inputs that are already tightly known or have negligible KPI leverage.",
            "Propagate top uncertain inputs across operating scenarios before locking a nominal point.",
        ),
    },
    {
        "id": "controllable-vs-imposed",
        "source": "builtin",
        "title": "Separate controllable levers from imposed conditions",
        "domain": "general",
        "situation_tags": (
            "controllable",
            "imposed",
            "levers",
            "boundary",
            "environment",
            "ambient",
            "regulation",
            "feedstock",
        ),
        "summary": (
            "Explicitly separate controllable design and operating levers from imposed environmental, "
            "feedstock, or regulatory conditions so robustness is evaluated against what you cannot choose."
        ),
        "checklist": (
            "Partition all problem variables into design/operating levers versus imposed boundary conditions.",
            "Keep imposed disturbances fixed or varied as scenarios rather than optimization variables.",
            "Verify the chosen design remains feasible across worst-case imposed conditions.",
        ),
    },
    {
        "id": "dimensionless-regime-before-scale",
        "source": "builtin",
        "title": "Check dimensionless groups and regime crossings before scaling",
        "domain": "cfd",
        "situation_tags": (
            "dimensionless",
            "reynolds",
            "peclet",
            "nusselt",
            "damkohler",
            "scale",
            "regime",
            "laminar",
            "turbulent",
        ),
        "summary": (
            "Evaluate key dimensionless numbers (Re, Pe, Nu, Da, St) before scaling geometry or extrapolating "
            "correlations. A regime transition invalidates empirical exponents calibrated in another regime."
        ),
        "checklist": (
            "Compute the governing dimensionless groups at both reference and target scales.",
            "Check whether any group crosses a laminar/turbulent, kinetic/transport, or compressibility boundary.",
            "Confirm correlation validity ranges cover the target dimensionless numbers.",
        ),
    },
    {
        "id": "balance-closure-before-interpretation",
        "source": "builtin",
        "title": "Verify mass, species, and energy balance closure first",
        "domain": "process",
        "situation_tags": (
            "balance",
            "closure",
            "mass",
            "energy",
            "species",
            "flowsheet",
            "kpi",
            "yield",
            "convergence",
        ),
        "summary": (
            "Verify mass, species, and energy balance closure before interpreting yields, duties, or economic KPIs. "
            "Unclosed balances silently distort downstream comparisons."
        ),
        "checklist": (
            "Check overall and component-wise mass balance residuals across every unit and the full flowsheet.",
            "Check enthalpy/energy balance closure including heat losses and phase-change terms.",
            "Reject or flag KPI comparisons from runs with residual imbalance above tolerance.",
        ),
    },
    {
        "id": "coarse-screening-before-field",
        "source": "builtin",
        "title": "Screen with reduced/1D models before 3D field runs",
        "domain": "cfd",
        "situation_tags": (
            "screening",
            "cfd",
            "fem",
            "3d",
            "1d",
            "reduced",
            "surrogate",
            "mesh",
            "runtime",
            "candidates",
        ),
        "summary": (
            "Screen many geometry and operating candidates with fast 0D/1D or reduced-order models, "
            "and reserve expensive 3D CFD/FEM simulations for top candidates and boundary checks."
        ),
        "checklist": (
            "Eliminate clearly infeasible or dominated candidates using fast analytical or 1D estimates.",
            "Run 3D field simulations only on shortlisted candidates with well-defined boundary conditions.",
            "Compare 3D field outputs back against the 1D screening trend to catch 3D secondary effects.",
        ),
    },
    {
        "id": "order-of-magnitude-sanity",
        "source": "builtin",
        "title": "Run order-of-magnitude sanity bounds on every output",
        "domain": "general",
        "situation_tags": (
            "sanity",
            "magnitude",
            "bounds",
            "units",
            "conservation",
            "thermodynamics",
            "carnot",
            "check",
        ),
        "summary": (
            "Check order-of-magnitude bounds, unit consistency, and thermodynamic conservation limits "
            "before trusting any numerical output or solver table."
        ),
        "checklist": (
            "Verify units and orders of magnitude with a back-of-the-envelope calculation.",
            "Check physical ceilings (e.g., adiabatic temperature, stoichiometric yield, Carnot or pressure limits).",
            "Investigate any result that beats a theoretical bound or shifts by an order of magnitude unexpectedly.",
        ),
    },
    {
        "id": "dominance-and-marginal-cost",
        "source": "builtin",
        "title": "Target dominant CAPEX/OPEX drivers before minor line items",
        "domain": "economics",
        "situation_tags": (
            "economics",
            "capex",
            "opex",
            "cost",
            "marginal",
            "annualized",
            "pareto",
            "hotspot",
        ),
        "summary": (
            "Rank annualized CAPEX and OPEX contributors first and focus engineering effort on the top "
            "cost drivers rather than optimizing minor equipment or negligible consumables."
        ),
        "checklist": (
            "Inspect the top three annualized cost hotspots and their underlying physical drivers.",
            "Check whether a CAPEX reduction increases OPEX (or vice versa) on an annualized basis.",
            "Verify cost basis year, utility prices, and capacity factor assumptions are consistent.",
        ),
    },
    {
        "id": "tolerance-stack-and-manufacturability",
        "source": "builtin",
        "title": "Verify datum interfaces and tolerance stack before detailing",
        "domain": "cad",
        "situation_tags": (
            "cad",
            "tolerance",
            "clearance",
            "datum",
            "assembly",
            "manufacturability",
            "fit",
            "geometry",
        ),
        "summary": (
            "Lock primary datum references, clearances, and tolerance stack-ups early so downstream "
            "detailing and fabrication do not fail assembly checks."
        ),
        "checklist": (
            "Check worst-case tolerance stack-up across mating faces and fastener patterns.",
            "Confirm tool access, minimum wall thickness, and draft or bend radii for the chosen process.",
            "Verify interference and clearance envelopes under thermal expansion or operating deflection.",
        ),
    },
)


def _tokenize(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(text.lower()))


def redact_heuristic_text(text: str, *, max_chars: int = _MAX_EXCERPT_CHARS) -> str:
    """Redact filesystem paths and secret-like tokens, then cap length deterministically."""
    cleaned = " ".join(text.split())
    cleaned = _WIN_PATH_RE.sub("[REDACTED_PATH]", cleaned)
    cleaned = _POSIX_PATH_RE.sub("[REDACTED_PATH]", cleaned)
    cleaned = _SECRET_PREFIX_RE.sub("[REDACTED_SECRET]", cleaned)
    cleaned = _SECRET_ASSIGN_RE.sub(lambda m: f"{m.group(1)}=[REDACTED_SECRET]", cleaned)
    if len(cleaned) > max_chars:
        return cleaned[: max_chars - 3].rstrip() + "..."
    return cleaned


def _score_builtin(item: dict[str, Any], query_tokens: set[str]) -> float:
    if not query_tokens:
        return 1.0
    tags = {t.lower() for t in item["situation_tags"]}
    title_tokens = _tokenize(item["title"]) | _tokenize(item["id"].replace("-", " "))
    body_tokens = _tokenize(item["summary"]) | _tokenize(" ".join(item["checklist"]))

    tag_hits = len(query_tokens & tags)
    title_hits = len(query_tokens & title_tokens)
    body_hits = len(query_tokens & body_tokens)
    return tag_hits * 3.0 + title_hits * 2.0 + body_hits * 1.0


def _infer_consult_domain(kind: str | None, modules_json: str | None) -> str:
    tokens: set[str] = set()
    if kind:
        tokens.update(_tokenize(kind))
    if modules_json:
        try:
            parsed = json.loads(modules_json)
            if isinstance(parsed, list):
                for entry in parsed:
                    tokens.update(_tokenize(str(entry)))
        except (ValueError, TypeError):
            tokens.update(_tokenize(modules_json))
    for candidate in ("cfd", "process", "cad", "economics"):
        if candidate in tokens:
            return candidate
    if "bluecad" in tokens or "freecad" in tokens:
        return "cad"
    if "flowsheet" in tokens or "process_stack" in tokens or "dwsim" in tokens:
        return "process"
    return "general"


def _extract_consult_title(packet_text: str | None, answer_text: str) -> str:
    source = packet_text or answer_text
    for line in source.splitlines():
        stripped = line.strip().lstrip("#").strip()
        if stripped:
            return redact_heuristic_text(stripped, max_chars=96)
    return "Prior consult takeaway"


def _load_consult_items(
    connection: sqlite3.Connection,
    *,
    query_tokens: set[str],
    domain: str | None,
    workspace_id: str | None,
) -> list[tuple[float, int, str, dict[str, Any]]]:
    try:
        rows = connection.execute(
            """
            SELECT
                att.id AS attempt_id,
                att.workspace_id AS workspace_id,
                att.kind AS kind,
                att.packet_text AS packet_text,
                att.modules_json AS modules_json,
                ans.id AS answer_id,
                ans.answer_text AS answer_text,
                (
                    SELECT cf.verdict
                    FROM consult_feedback cf
                    WHERE cf.attempt_id = att.id
                    ORDER BY cf.created_at DESC, cf.rowid DESC
                    LIMIT 1
                ) AS latest_verdict
            FROM consult_answers ans
            JOIN consult_attempts att ON att.id = ans.attempt_id
            WHERE att.state = 'sent'
              AND (? IS NULL OR att.workspace_id = ?)
            ORDER BY ans.created_at DESC, ans.rowid DESC
            LIMIT 100
            """,
            (workspace_id, workspace_id),
        ).fetchall()
    except sqlite3.OperationalError:
        return []

    results: list[tuple[float, int, str, dict[str, Any]]] = []
    seen_attempts: set[str] = set()
    for row in rows:
        verdict = row["latest_verdict"] if isinstance(row, sqlite3.Row) else row[7]
        if verdict == "rejected":
            continue

        attempt_id = str(row["attempt_id"] if isinstance(row, sqlite3.Row) else row[0])
        if attempt_id in seen_attempts:
            continue
        seen_attempts.add(attempt_id)
        kind = row["kind"] if isinstance(row, sqlite3.Row) else row[2]
        packet_text = row["packet_text"] if isinstance(row, sqlite3.Row) else row[3]
        modules_json = row["modules_json"] if isinstance(row, sqlite3.Row) else row[4]
        answer_text = row["answer_text"] if isinstance(row, sqlite3.Row) else row[6]

        inferred_domain = _infer_consult_domain(kind, modules_json)
        if domain and inferred_domain != domain:
            continue

        redacted_summary = redact_heuristic_text(answer_text or "")
        redacted_title = _extract_consult_title(packet_text, answer_text or "")
        searchable_tokens = _tokenize(redacted_title) | _tokenize(redacted_summary)
        if query_tokens:
            overlap = len(query_tokens & searchable_tokens)
            if overlap == 0:
                continue
            base_score = float(overlap) * 1.5
        else:
            base_score = 0.8

        score = base_score + (_ACCEPTED_CONSULT_BOOST if verdict == "accepted" else 0.0)
        item_id = f"consult:{attempt_id}"
        item = {
            "id": item_id,
            "source": "consult",
            "title": redacted_title,
            "domain": inferred_domain,
            "situation_tags": sorted(searchable_tokens)[:8],
            "summary": redacted_summary,
            "checklist": [
                "Verify assumptions and boundary conditions match the current workspace context.",
                f"Consult verdict: {'accepted' if verdict == 'accepted' else 'unrated'}.",
            ],
            "verdict": verdict or "unrated",
        }
        results.append((-score, 1, item_id, item))
    return results


def search_heuristics(
    connection: sqlite3.Connection | None,
    *,
    query: str = "",
    domain: str | None = None,
    workspace_id: str | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    """Retrieve engineering method insights and reusable prior consult takeaways deterministically."""
    clamped_limit = max(1, min(20, int(limit)))
    normalized_query = query.strip()
    normalized_domain = domain.strip().lower() if isinstance(domain, str) and domain.strip() else None
    if normalized_domain in {"all", "tutti"}:
        normalized_domain = None
    normalized_ws = workspace_id.strip() if isinstance(workspace_id, str) and workspace_id.strip() else None

    query_tokens = _tokenize(normalized_query)
    scored: list[tuple[float, int, str, dict[str, Any]]] = []

    for entry in (*BUILTIN_HEURISTICS, *METHOD_SHEETS):
        if normalized_domain and entry["domain"] != normalized_domain:
            continue
        score = _score_builtin(entry, query_tokens)
        if query_tokens and score <= 0.0:
            continue
        item = {
            "id": entry["id"],
            "source": "builtin",
            "title": entry["title"],
            "domain": entry["domain"],
            "situation_tags": list(entry["situation_tags"]),
            "summary": entry["summary"],
            "checklist": list(entry["checklist"]),
        }
        scored.append((-score, 0, entry["id"], item))

    if connection is not None:
        scored.extend(
            _load_consult_items(
                connection,
                query_tokens=query_tokens,
                domain=normalized_domain,
                workspace_id=normalized_ws,
            )
        )

    scored.sort(key=lambda row: (row[0], row[1], row[2]))
    items = [row[3] for row in scored[:clamped_limit]]
    return {
        "query": normalized_query,
        "domain": normalized_domain,
        "workspace_id": normalized_ws,
        "count": len(items),
        "builtin_count": sum(1 for item in items if item["source"] == "builtin"),
        "consult_count": sum(1 for item in items if item["source"] == "consult"),
        "items": items,
    }
