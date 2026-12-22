"""Read-only maintainer control-room projection (spec 164).

Derived only from git at the local target ref and ``docs/specs/STATUS.md`` at
that same commit. Nothing here writes, fetches, or calls GitHub.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.modules.coding import runtime_truth as rt
from app.modules.coding.pipeline_state import STATUS_PATH

RECENT_WORK_LIMIT = 20
GIT_TIMEOUT_SECONDS = 4.0
STATUS_MAX_BYTES = 1_048_576
MAX_WARNINGS = 32
DESCRIPTION_MAX_CHARS = 280
MAX_RANGE_SPAN = 9

PLAN_SCHEMA = "plan.v1"
PLAN_MAX_BYTES = 65_536
PLAN_MAX_STEPS = 12
PLAN_TEXT_MAX_CHARS = 160
PLAN_NOTE_MAX_CHARS = 400
PLAN_MAX_SPECS_PER_STEP = 8
PLAN_STATES = ("done", "in_progress", "next", "later")

STATUSES = ("planned", "blocked", "ready", "in_progress", "in_review", "merged", "cancelled")
_AUTHORIZED_ORDER = ("in_review", "in_progress", "ready")
_SPEC_TOKEN = r"[0-9]{3}[a-z]?"
_SPEC_ID_RE = re.compile(rf"^{_SPEC_TOKEN}$", re.ASCII)
_DEP_RE = re.compile(rf"\b({_SPEC_TOKEN})\b", re.ASCII)
_SPEC_HEADING_RE = re.compile(
    rf"^#\s+(?:Spec\s+)?({_SPEC_TOKEN})(?:(?:\s*[—–-]\s*|\s*:\s*|\s+)(.+))?$",
    re.ASCII | re.IGNORECASE,
)
_PR_RE = re.compile(r"/pull/([1-9][0-9]*)")
_TARGET_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9._-]+)*$", re.ASCII)
_SHA_RE = re.compile(r"^[0-9a-f]{40}$", re.ASCII)
_MERGE_SUBJECT_RE = re.compile(
    r"^Merge pull request #([1-9][0-9]*) from ([A-Za-z0-9_.-]+)/(\S+)$",
    re.ASCII,
)
_ANY_PR_RE = re.compile(r"#([1-9][0-9]*)\b")
_SQUASH_PR_RE = re.compile(r"\(#([1-9][0-9]*)\)$", re.ASCII)
_CC_TYPE_RE = re.compile(r"^([A-Za-z]+)(?=[(:])", re.ASCII)
_CC_SCOPE_RE = re.compile(rf"^[A-Za-z]+\(({_SPEC_TOKEN}(?:\s*,\s*{_SPEC_TOKEN})*)\)!?:", re.ASCII)
_SUBJECT_SPECS_RE = re.compile(
    rf"\bspecs?\s+({_SPEC_TOKEN}(?:(?:\s*,\s*|\s+and\s+|\s+){_SPEC_TOKEN})*)\b",
    re.ASCII | re.IGNORECASE,
)
_BRANCH_SPECS_RE = re.compile(rf"^(?:spec-)?({_SPEC_TOKEN}(?:-{_SPEC_TOKEN})*)(?=-|$)", re.ASCII)
_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_CODE_NAME_RE = re.compile(r"^[A-Z0-9]+(?:-[A-Z0-9]+)*:?$", re.ASCII)

KIND_LABELS = {
    "impl": "implementation",
    "plan": "plan",
    "reconcile": "reconcile",
    "docs": "docs",
    "repair": "repair",
    "fix": "repair",
}
_SQUASH_KINDS = {"feat": "implementation", "fix": "repair", "docs": "docs"}
_ACRONYMS = frozenset(
    {
        "3D", "3MF", "ADR", "AI", "API", "CAD", "CI", "DOF", "DWSIM", "FEM", "GLB",
        "IP", "LLM", "MCP", "OS", "PBR", "PR", "PTY", "RAG", "SQL", "STEP", "STL",
        "UI", "UX", "WSL",
    }
)
_PROPER_WORDS = {"BLUECAD": "BlueCAD", "DEVCTX": "devctx"}

GitRunner = Callable[[tuple[str, ...], int], str]
SpecEntryResolver = Callable[[str], dict[str, object] | None]


class GitProbeError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class RegistryRow:
    spec_id: str
    status: str
    implementation_prs: tuple[int, ...]
    name: str
    depends_on: tuple[str, ...]
    description: str


def valid_target_ref(ref: str) -> bool:
    return (
        0 < len(ref) <= 100
        and _TARGET_REF_RE.fullmatch(ref) is not None
        and ".." not in ref
        and not ref.endswith((".lock", "/", "."))
    )


def short_title(name: str) -> str:
    """Turn registry code names such as ``CODING-CONTROL-ROOM-1`` into readable titles."""
    words: list[str] = []
    for token in name.split():
        if not _CODE_NAME_RE.fullmatch(token) or not any(ch.isalpha() for ch in token):
            words.append(token)
            continue
        colon = token.endswith(":")
        parts = token.rstrip(":").split("-")
        if len(parts) > 1 and parts[-1].isdigit():
            parts = parts[:-1]
        if len(parts) == 1 and (parts[0] in _ACRONYMS or len(parts[0]) <= 3) and not colon:
            words.append(token)
            continue
        rendered = [
            _PROPER_WORDS.get(part)
            or (part if part in _ACRONYMS or part.isdigit() else part.capitalize())
            for part in parts
        ]
        words.append(" ".join(rendered) + (":" if colon else ""))
    return " ".join(words) or name


def spec_heading_name(text: str, spec_id: str) -> str | None:
    """Return the heading name only when its first line names this exact spec id."""
    if not _SPEC_ID_RE.fullmatch(spec_id):
        return None
    first_line = text.splitlines()[0] if text else ""
    match = _SPEC_HEADING_RE.fullmatch(first_line.strip())
    if match is None or match.group(1).lower() != spec_id:
        return None
    name = match.group(2)
    if not name or not name.strip():
        return None
    return name.strip()


def spec_heading_title(text: str, spec_id: str) -> str | None:
    name = spec_heading_name(text, spec_id)
    return short_title(name) if name is not None else None


def worktree_spec_title(specs_dir: Path, spec_id: str) -> str | None:
    """Read the unique matching spec file in the working tree, without following escapes."""
    if not _SPEC_ID_RE.fullmatch(spec_id):
        return None
    try:
        candidates = sorted(specs_dir.glob(f"{spec_id}-*.md"))
    except OSError:
        return None
    if len(candidates) != 1:
        return None
    try:
        resolved_dir = specs_dir.resolve()
        resolved_file = candidates[0].resolve()
        if not resolved_file.is_relative_to(resolved_dir) or not resolved_file.is_file():
            return None
        return spec_heading_title(resolved_file.read_text(encoding="utf-8"), spec_id)
    except (OSError, UnicodeDecodeError):
        return None


def short_description(description: str) -> str:
    text = _MARKDOWN_LINK_RE.sub(r"\1", description).strip()
    if len(text) <= DESCRIPTION_MAX_CHARS:
        return text
    return text[: DESCRIPTION_MAX_CHARS - 1].rstrip() + "…"


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def parse_registry(text: str) -> tuple[dict[str, RegistryRow], list[str]]:
    """Parse the full STATUS registry, dropping (and reporting) rows that are not exact."""
    rows: dict[str, RegistryRow] = {}
    duplicates: set[str] = set()
    warnings: list[str] = []
    active = False
    for number, line in enumerate(text.splitlines(), 1):
        if line.strip() == "## Registry":
            active = True
            continue
        if active and line.startswith("## "):
            break
        if not active or not line.lstrip().startswith("|"):
            continue
        cells = _cells(line)
        if cells[0] in {"Spec", "---"}:
            continue
        if len(cells) != 6:
            warnings.append(f"status_row_malformed:line_{number}")
            continue
        spec_id, status, pr_cell, name, dep_cell, description = cells
        spec_id = spec_id.lower()
        if not _SPEC_ID_RE.fullmatch(spec_id):
            warnings.append(f"status_row_invalid_id:line_{number}")
            continue
        if status not in STATUSES:
            warnings.append(f"status_value_unknown:{spec_id}")
            continue
        if spec_id in rows or spec_id in duplicates:
            warnings.append(f"status_row_duplicate:{spec_id}")
            rows.pop(spec_id, None)
            duplicates.add(spec_id)
            continue
        deps = (
            ()
            if dep_cell in {"", "-", "—"}
            else tuple(dict.fromkeys(dep.lower() for dep in _DEP_RE.findall(dep_cell)))
        )
        rows[spec_id] = RegistryRow(
            spec_id=spec_id,
            status=status,
            implementation_prs=tuple(int(value) for value in _PR_RE.findall(pr_cell)),
            name=name,
            depends_on=deps,
            description=description,
        )
    if not rows:
        warnings.append("status_registry_missing")
    return rows, warnings


def branch_spec_ids(branch: str) -> list[str]:
    """Spec ids named by ``<kind>/<spec>[-<spec>...]-<slug>``; ``A-B`` with B>A is a range."""
    _, _, rest = branch.partition("/")
    match = _BRANCH_SPECS_RE.match(rest.lower()) if rest else None
    if match is None:
        return []
    tokens = match.group(1).split("-")
    if (
        len(tokens) == 2
        and tokens[0].isdigit()
        and tokens[1].isdigit()
        and 0 < int(tokens[1]) - int(tokens[0]) <= MAX_RANGE_SPAN
    ):
        start, end = int(tokens[0]), int(tokens[1])
        return [f"{value:03d}" for value in range(start, end + 1)]
    return list(dict.fromkeys(tokens))


class SpecFileResolver:
    """Resolve missing registry entries from spec files and target-ref merge history."""

    def __init__(self, git: GitRunner, target_sha: str) -> None:
        self._git = git
        self._target_sha = target_sha
        self._spec_paths: dict[str, list[str]] | None = None
        self._paths_attempted = False
        self._merged_ids: set[str] | None = None
        self._merged_lookup_failed = False
        self._entries: dict[str, dict[str, object] | None] = {}

    def _paths(self) -> dict[str, list[str]] | None:
        if self._paths_attempted:
            return self._spec_paths
        self._paths_attempted = True
        try:
            output = self._git(
                ("ls-tree", "--name-only", "-r", "-z", self._target_sha, "--", "docs/specs"),
                rt.MAX_PROBE_OUTPUT_BYTES,
            )
        except GitProbeError:
            return None
        paths: dict[str, list[str]] = {}
        for path in output.split("\x00"):
            if not path.startswith("docs/specs/") or not path.endswith(".md"):
                continue
            name = path.removeprefix("docs/specs/")
            spec_id, separator, _ = name.partition("-")
            if separator and _SPEC_ID_RE.fullmatch(spec_id):
                paths.setdefault(spec_id, []).append(path)
        self._spec_paths = paths
        return paths

    def _merged_spec_ids(self) -> set[str] | None:
        if self._merged_ids is not None:
            return self._merged_ids
        if self._merged_lookup_failed:
            return None
        try:
            output = self._git(
                (
                    "log",
                    "--first-parent",
                    "--merges",
                    "--max-count=5000",
                    "--format=%s",
                    self._target_sha,
                ),
                rt.MAX_PROBE_OUTPUT_BYTES,
            )
        except GitProbeError:
            self._merged_lookup_failed = True
            return None
        merged: set[str] = set()
        for subject in output.splitlines():
            parsed = parse_merge_subject(subject)
            if parsed["kind"] == "implementation":
                spec_ids = parsed["spec_ids"]
                assert isinstance(spec_ids, list)
                merged.update(spec_ids)
        self._merged_ids = merged
        return merged

    def __call__(self, spec_id: str) -> dict[str, object] | None:
        if spec_id in self._entries:
            return self._entries[spec_id]
        result: dict[str, object] | None = None
        if _SPEC_ID_RE.fullmatch(spec_id):
            paths = self._paths()
            matches = paths.get(spec_id, []) if paths is not None else []
            if len(matches) == 1:
                try:
                    text = self._git(
                        ("show", f"{self._target_sha}:{matches[0]}"),
                        rt.MAX_PROBE_OUTPUT_BYTES,
                    )
                except GitProbeError:
                    text = ""
                name = spec_heading_name(text, spec_id)
                merged_ids = self._merged_spec_ids() if name is not None else None
                if name is not None and merged_ids is not None:
                    result = {
                        "spec_id": spec_id,
                        "name": name,
                        "title": short_title(name),
                        "status": "merged" if spec_id in merged_ids else "closed",
                    }
        self._entries[spec_id] = result
        return result


def spec_resolver_for_ref(root: Path, ref: str = "HEAD") -> SpecFileResolver | None:
    """Create a memoized spec resolver for a local commit ref, or fail closed."""
    git = _default_git(root.resolve())
    try:
        sha = git(("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"), 4096).strip()
    except GitProbeError:
        return None
    if not _SHA_RE.fullmatch(sha):
        return None
    return SpecFileResolver(git, sha)


def _subject_spec_ids(subject: str) -> list[str]:
    """Spec tokens in the conventional-commit scope, then after the word ``spec``/``specs``, deduplicated."""
    tokens: list[str] = []
    scope = _CC_SCOPE_RE.match(subject)
    if scope is not None:
        tokens.extend(_DEP_RE.findall(scope.group(1)))
    for match in _SUBJECT_SPECS_RE.finditer(subject):
        tokens.extend(_DEP_RE.findall(match.group(1)))
    return list(dict.fromkeys(tokens))


def is_pull_request_subject(subject: str) -> bool:
    """True for merge-commit subjects and squash subjects ending with ``(#N)``."""
    return _MERGE_SUBJECT_RE.match(subject) is not None or _SQUASH_PR_RE.search(subject) is not None


def parse_merge_subject(subject: str) -> dict[str, object]:
    match = _MERGE_SUBJECT_RE.match(subject)
    if match is None:
        squash = _SQUASH_PR_RE.search(subject)
        if squash is not None:
            cc_type = _CC_TYPE_RE.match(subject)
            kind = _SQUASH_KINDS.get(cc_type.group(1).lower(), "other") if cc_type else "other"
            return {
                "pr_number": int(squash.group(1)),
                "branch": None,
                "kind": kind,
                "spec_ids": _subject_spec_ids(subject),
            }
        any_pr = _ANY_PR_RE.search(subject)
        return {
            "pr_number": int(any_pr.group(1)) if any_pr else None,
            "branch": None,
            "kind": "other",
            "spec_ids": [],
        }
    branch = match.group(3)
    head = branch.partition("/")[0].lower()
    return {
        "pr_number": int(match.group(1)),
        "branch": branch,
        "kind": KIND_LABELS.get(head, "other"),
        "spec_ids": branch_spec_ids(branch),
    }


def _registry_entry(
    spec_id: str,
    registry: dict[str, RegistryRow],
    resolver: SpecEntryResolver | None = None,
) -> dict[str, object]:
    row = registry.get(spec_id)
    entry: dict[str, object] = {
        "spec_id": spec_id,
        "name": row.name if row else None,
        "title": short_title(row.name) if row else None,
        "status": row.status if row else None,
    }
    if row is None and resolver is not None:
        fallback = resolver(spec_id)
        if fallback is not None:
            entry.update(fallback)
    return entry


def plan_projection(
    text: str | None,
    registry: dict[str, RegistryRow],
    resolver: SpecEntryResolver | None = None,
) -> tuple[dict[str, object], list[str]]:
    """The coordinator's plan (spec 336) joined to the registry: absent, invalid or available.

    ``None`` means the plan file does not exist. Any shape or limit violation makes the plan
    invalid; nothing is ever truncated. Pure: the caller owns reading the file.
    """
    if text is None:
        return {"status": "absent"}, []
    invalid: tuple[dict[str, object], list[str]] = ({"status": "invalid"}, ["plan_invalid"])
    if len(text.encode("utf-8")) > PLAN_MAX_BYTES:
        return invalid
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError):
        return invalid
    if not isinstance(parsed, dict) or parsed.get("schema") != PLAN_SCHEMA:
        return invalid
    goal = parsed.get("goal")
    updated_at = parsed.get("updated_at")
    steps = parsed.get("steps")
    if not isinstance(goal, str) or not goal.strip() or len(goal) > PLAN_TEXT_MAX_CHARS:
        return invalid
    if not isinstance(updated_at, str) or not updated_at.strip():
        return invalid
    if not isinstance(steps, list) or len(steps) > PLAN_MAX_STEPS:
        return invalid
    projected_steps: list[dict[str, object]] = []
    for step in steps:
        if not isinstance(step, dict):
            return invalid
        title = step.get("title")
        state = step.get("state")
        note = step.get("note")
        specs = step.get("specs")
        if not isinstance(title, str) or not title.strip() or len(title) > PLAN_TEXT_MAX_CHARS:
            return invalid
        if state not in PLAN_STATES:
            return invalid
        if note is not None and (not isinstance(note, str) or len(note) > PLAN_NOTE_MAX_CHARS):
            return invalid
        if not isinstance(specs, list) or len(specs) > PLAN_MAX_SPECS_PER_STEP:
            return invalid
        if any(not isinstance(spec_id, str) or not spec_id for spec_id in specs):
            return invalid
        projected_steps.append(
            {
                "title": title,
                "state": state,
                "note": note,
                "specs": [_registry_entry(spec_id, registry, resolver) for spec_id in specs],
            }
        )
    return {"status": "available", "goal": goal, "updated_at": updated_at, "steps": projected_steps}, []


def recent_work_items(
    log_text: str,
    registry: dict[str, RegistryRow],
    resolver: SpecEntryResolver | None = None,
) -> tuple[list[dict[str, object]], list[str]]:
    items: list[dict[str, object]] = []
    warnings: list[str] = []
    for line in log_text.splitlines():
        if not line.strip():
            continue
        fields = line.split("\x00")
        if len(fields) != 3 or not _SHA_RE.fullmatch(fields[0]):
            warnings.append("recent_work_line_malformed")
            continue
        sha, merged_at, subject = fields
        if not is_pull_request_subject(subject):
            continue
        parsed = parse_merge_subject(subject)
        spec_ids = parsed["spec_ids"]
        assert isinstance(spec_ids, list)
        items.append(
            {
                "sha": sha,
                "merged_at": merged_at,
                "subject": subject[:200],
                **parsed,
                "maintenance": not spec_ids,
                "specs": [_registry_entry(spec_id, registry, resolver) for spec_id in spec_ids],
            }
        )
        if len(items) >= RECENT_WORK_LIMIT:
            break
    return items, warnings


def upcoming_queue(
    registry: dict[str, RegistryRow],
    resolver: SpecEntryResolver | None = None,
) -> tuple[dict[str, list[dict[str, object]]], list[str]]:
    """Order open rows by authority, then dependency readiness; registry order inside a group."""
    warnings: list[str] = []
    groups: dict[str, list[dict[str, object]]] = {
        "authorized": [],
        "planned_ready": [],
        "planned_waiting": [],
        "blocked": [],
    }
    authorized: list[tuple[int, dict[str, object]]] = []
    for row in registry.values():
        if row.status in {"merged", "cancelled"}:
            continue
        dependencies = []
        for dep in row.depends_on:
            dep_row = registry.get(dep)
            fallback = resolver(dep) if dep_row is None and resolver is not None else None
            dep_status = dep_row.status if dep_row else fallback.get("status") if fallback else None
            dep_title = short_title(dep_row.name) if dep_row else fallback.get("title") if fallback else None
            if dep_row is None and dep_status != "merged":
                warnings.append(f"dependency_absent:{row.spec_id}:{dep}")
            dependencies.append({"spec_id": dep, "title": dep_title, "status": dep_status})
        deps_merged = all(dep["status"] == "merged" for dep in dependencies)
        entry = {
            "spec_id": row.spec_id,
            "status": row.status,
            "name": row.name,
            "title": short_title(row.name),
            "description": short_description(row.description),
            "dependencies": dependencies,
            "dependencies_merged": deps_merged,
            "implementation_prs": list(row.implementation_prs),
        }
        if row.status in _AUTHORIZED_ORDER:
            authorized.append((_AUTHORIZED_ORDER.index(row.status), entry))
        elif row.status == "planned":
            groups["planned_ready" if deps_merged else "planned_waiting"].append(entry)
        else:
            groups["blocked"].append(entry)
    groups["authorized"] = [entry for _, entry in sorted(authorized, key=lambda item: item[0])]
    return groups, warnings


def _default_git(root: Path) -> GitRunner:
    def run(args: tuple[str, ...], max_bytes: int) -> str:
        try:
            result = rt._run_git_probe(root, args, GIT_TIMEOUT_SECONDS, max_bytes)
        except FileNotFoundError as exc:
            raise GitProbeError("git_unavailable") from exc
        except TimeoutError as exc:
            raise GitProbeError("git_timeout") from exc
        except OverflowError as exc:
            raise GitProbeError("git_output_oversized") from exc
        except (OSError, RuntimeError) as exc:
            raise GitProbeError("git_probe_failed") from exc
        if result.returncode != 0:
            raise GitProbeError("git_command_failed")
        try:
            return result.stdout.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GitProbeError("git_output_malformed") from exc

    return run


class ControlRoomProjection:
    def __init__(self, root: Path | None = None, git: GitRunner | None = None) -> None:
        self._git = git or _default_git((root or rt.trusted_repository_root()).resolve())
        # The registry parsed by the last project() call, for joins at the same ref (spec 336).
        self.registry: dict[str, RegistryRow] = {}
        self.spec_resolver: SpecFileResolver | None = None

    def project(self, target_ref: str) -> dict[str, object]:
        warnings: list[str] = []
        self.registry = {}
        self.spec_resolver = None
        git_ref = f"refs/remotes/origin/{target_ref}"
        source: dict[str, object] = {"git_ref": git_ref, "sha": None, "status_path": STATUS_PATH}
        recent: dict[str, object] = {"status": "unavailable", "limit": RECENT_WORK_LIMIT, "items": []}
        upcoming: dict[str, object] = {
            "status": "unavailable",
            "authorized": [],
            "planned_ready": [],
            "planned_waiting": [],
            "blocked": [],
        }
        result: dict[str, object] = {
            "observed_at": datetime.now(UTC).isoformat(),
            "source": source,
            "recent_work": recent,
            "upcoming": upcoming,
            "warnings": warnings,
        }
        if not valid_target_ref(target_ref):
            warnings.append("target_ref_invalid")
            return result
        try:
            sha = self._git(("rev-parse", "--verify", "--quiet", f"{git_ref}^{{commit}}"), 4096).strip()
        except GitProbeError as exc:
            warnings.append(f"target_ref_unavailable:{exc.code}")
            return result
        if not _SHA_RE.fullmatch(sha):
            warnings.append("target_ref_unavailable:malformed_sha")
            return result
        source["sha"] = sha
        resolver = SpecFileResolver(self._git, sha)
        self.spec_resolver = resolver

        registry: dict[str, RegistryRow] = {}
        try:
            status_text = self._git(("show", f"{sha}:{STATUS_PATH}"), STATUS_MAX_BYTES)
        except GitProbeError as exc:
            warnings.append(f"status_unavailable:{exc.code}")
        else:
            registry, registry_warnings = parse_registry(status_text)
            self.registry = registry
            warnings.extend(registry_warnings)
            if registry:
                groups, queue_warnings = upcoming_queue(registry, resolver)
                upcoming.update(groups)
                upcoming["status"] = "available"
                warnings.extend(queue_warnings)

        try:
            log_text = self._git(
                (
                    "log",
                    "--first-parent",
                    f"--max-count={3 * RECENT_WORK_LIMIT}",
                    "--format=%H%x00%cI%x00%s",
                    sha,
                    "--",
                ),
                rt.MAX_PROBE_OUTPUT_BYTES,
            )
        except GitProbeError as exc:
            warnings.append(f"recent_work_unavailable:{exc.code}")
        else:
            items, item_warnings = recent_work_items(log_text, registry, resolver)
            recent["items"] = items
            recent["status"] = "available"
            warnings.extend(dict.fromkeys(item_warnings))
        del warnings[MAX_WARNINGS:]
        return result
