from __future__ import annotations

from pathlib import Path

import gen_modules as gm
import pytest


def manifest(
    purpose: str = "Does a thing.",
    status: str = "live",
    entrypoints: bool = False,
    orphan: str = "",
    include_audit: bool = True,
    public_case: str = "n/a",
    alpha_target: str = "meets",
    note: str = "",
) -> str:
    listed = 'entrypoints = ["/x", "main.py"]\n' if entrypoints else ""
    declared = f'\n[backend_only]\n"{orphan}" = "fixture file nothing imports"\n' if orphan else ""
    audit = ""
    if include_audit and not entrypoints:
        audit = (
            f'\n[audit]\n'
            f'public_case = "{public_case}"\n'
            f'alpha_target = "{alpha_target}"\n'
            f'note = "{note}"\n'
        )
    return f'purpose = "{purpose}"\nstatus = "{status}"\n{listed}owner = "maintainer"\n{declared}{audit}'


def render(root: Path) -> str:
    """Render a fixture tree; its capability map has no app to create, so routes are given (none)."""
    return gm.render(root, gm.build_map(root, routes=[]))


def make_tree(root: Path) -> None:
    modules = root / "backend" / "app" / "modules"
    (modules / "alpha").mkdir(parents=True)
    (modules / "alpha" / "module.toml").write_text(manifest("Alpha | pipes", orphan="a.py"), encoding="utf-8")
    (modules / "alpha" / "a.py").write_text("one\ntwo\n", encoding="utf-8")
    (modules / "alpha" / "inner").mkdir()
    (modules / "alpha" / "inner" / "module.toml").write_text(manifest(status="in-development", orphan="b.py"), encoding="utf-8")
    (modules / "alpha" / "inner" / "b.py").write_text("x\n" * 200, encoding="utf-8")
    (modules / "alpha" / "__pycache__").mkdir()
    (modules / "alpha" / "__pycache__" / "junk.py").write_text("x\n" * 99, encoding="utf-8")
    (modules / "beta").mkdir()
    (modules / "beta" / "module.toml").write_text(manifest(status="backlog-candidate"), encoding="utf-8")
    (root / "tools").mkdir()
    (root / "tools" / "module.toml").write_text(manifest("Tools", entrypoints=True), encoding="utf-8")


def test_committed_modules_table_is_current() -> None:
    assert gm.OUTPUT.read_text(encoding="utf-8") == gm.render()


def test_every_module_directory_of_the_repository_has_a_manifest() -> None:
    assert gm.missing_manifests() == []


def test_table_has_status_purpose_entrypoints_and_loc_excluding_nested_modules(tmp_path: Path) -> None:
    make_tree(tmp_path)
    text = render(tmp_path)
    assert "| `backend/app/modules/alpha` | live | Alpha \\| pipes | 0 / 0 | — | 0 / 0 / 1 | no (0) | no (0) | n/a | meets | <100 |" in text
    assert "| `backend/app/modules/alpha/inner` | in-development | Does a thing. | 0 / 0 | — | 0 / 0 / 1 | no (0) | no (0) | n/a | meets | 200 |" in text
    assert "| `backend/app/modules/alpha/a.py` | orphan | fixture file nothing imports | — |" in text
    assert "| `backend/app/modules/beta` | backlog-candidate |" in text
    assert "| `tools` | live | Tools | `/x`, `main.py` | <100 |" in text
    assert text.endswith("Totals: 2 live, 1 in-development, 1 backlog-candidate.\n")


def test_loc_is_rounded_to_the_nearest_hundred() -> None:
    labels = [gm.loc_label(n) for n in (0, 99, 100, 149, 151, 3549, 3551)]
    assert labels == ["<100", "<100", "100", "100", "200", "3500", "3600"]


def test_output_is_deterministic(tmp_path: Path) -> None:
    make_tree(tmp_path)
    assert render(tmp_path) == render(tmp_path)


def test_module_directory_without_manifest_is_an_error(tmp_path: Path) -> None:
    make_tree(tmp_path)
    (tmp_path / "backend" / "app" / "modules" / "gamma").mkdir()
    with pytest.raises(ValueError, match="backend/app/modules/gamma"):
        render(tmp_path)


@pytest.mark.parametrize(
    ("where", "text", "message"),
    [
        ("backend/app/modules/beta", 'status = "live"\nowner = "m"\n', "missing purpose"),
        ("backend/app/modules/beta", manifest(status="done"), "status must be one of"),
        ("backend/app/modules/beta", manifest(entrypoints=True), "entrypoints are generated"),
        ("tools", 'purpose = "x"\nstatus = "live"\nowner = "m"\n', "missing entrypoints"),
        ("tools", 'purpose = "x"\nstatus = "live"\nentrypoints = "main.py"\nowner = "m"\n', "entrypoints must be a list"),
        ("backend/app/modules/beta", manifest(purpose="  "), "purpose is empty"),
        ("backend/app/modules/beta", manifest(include_audit=False), "missing \\[audit\\] table"),
        ("backend/app/modules/beta", manifest(public_case="bogus"), "audit.public_case must be one of"),
        ("backend/app/modules/beta", manifest(alpha_target="bogus"), "audit.alpha_target must be one of"),
        ("backend/app/modules/beta", manifest(public_case="partial", note=""), "audit.note is required"),
        ("backend/app/modules/beta", manifest(public_case="unvalidated", note="  "), "audit.note is required"),
        ("backend/app/modules/beta", manifest(alpha_target="built_badly", note=""), "audit.note is required"),
        ("backend/app/modules/beta", manifest(alpha_target="partial", note=""), "audit.note is required"),
    ],
)
def test_invalid_manifest_is_an_error(tmp_path: Path, where: str, text: str, message: str) -> None:
    make_tree(tmp_path)
    (tmp_path / where / "module.toml").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        render(tmp_path)


def test_alpha_capability_gaps_validation(tmp_path: Path) -> None:
    make_tree(tmp_path)
    gaps_file = tmp_path / "docs" / "alpha_capability_gaps.toml"
    gaps_file.parent.mkdir(parents=True, exist_ok=True)
    gaps_file.write_text(
        '[[gap]]\nid = "g1"\narea = "cfd"\nsummary = "Missing multiphase"\nstatus = "missing"\n',
        encoding="utf-8",
    )
    gaps = gm.load_alpha_gaps(tmp_path)
    assert gaps == [{"id": "g1", "area": "cfd", "summary": "Missing multiphase", "status": "missing"}]

    gaps_file.write_text(
        '[[gap]]\nid = "g1"\narea = "cfd"\nsummary = "Missing multiphase"\nstatus = "done"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="status must be 'missing'"):
        gm.load_alpha_gaps(tmp_path)

    gaps_file.write_text(
        '[[gap]]\nid = "g1"\narea = "cfd"\nsummary = "A"\nstatus = "missing"\n'
        '[[gap]]\nid = "g1"\narea = "cad"\nsummary = "B"\nstatus = "missing"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate gap id"):
        gm.load_alpha_gaps(tmp_path)
