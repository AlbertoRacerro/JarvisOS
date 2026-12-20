"""Spec 480: the capability map classifies routes and module files from a fixture tree, never from product code."""

from __future__ import annotations

import json
from pathlib import Path

import gen_modules as gm
import pytest

MANIFEST = (
    'purpose = "Fixture."\nstatus = "live"\nowner = "maintainer"\n\n'
    '[audit]\npublic_case = "n/a"\nalpha_target = "meets"\nnote = ""\n'
)

DISPATCHER = '''
def _workspace_action_tool(call):
    from app.modules.acts import service
    return service.run(call)


def dispatch_tool(call):
    if call.capability_id == "jarvis.alpha_read":
        from app.modules.alpha.tool import run
        return run(call)
    elif call.capability_id in {"jarvis.acts_read", "jarvis.acts_act"}:
        return _workspace_action_tool(call)
    return None
'''

ROUTES = [
    gm.Route("GET", "/workspaces/{workspace_id}/alpha/items", "backend/app/modules/alpha/routes.py"),
    gm.Route("POST", "/workspaces/{workspace_id}/alpha/items/{item_id}/run", "backend/app/modules/alpha/routes.py"),
    gm.Route("GET", "/workspaces/{workspace_id}/alpha/parameters", "backend/app/modules/alpha/routes.py"),
    gm.Route("GET", "/alpha/assets/{asset_path:path}", "backend/app/modules/alpha/routes.py"),
    gm.Route("GET", "/beta/probable/tail", "backend/app/modules/alpha/routes.py"),
    gm.Route("POST", "/beta/walked", "backend/app/modules/beta/routes.py"),
    gm.Route("POST", "/beta/scripted", "backend/app/modules/beta/routes.py"),
    gm.Route("DELETE", "/beta/nobody", "backend/app/modules/beta/routes.py"),
]


def write(root: Path, rel: str, text: str = "") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_tree(root: Path) -> None:
    for rel in ("backend/app/__init__.py", "backend/app/modules/__init__.py", "backend/app/core/__init__.py"):
        write(root, rel)
    write(root, "backend/app/main.py", "from app.modules.beta import routes\n")
    write(root, "backend/app/modules/agents/module.toml", MANIFEST)
    write(root, "backend/app/modules/agents/hermes/supervisor.py", DISPATCHER)
    for name in ("alpha", "beta", "acts", "gamma"):
        write(root, f"backend/app/modules/{name}/module.toml", MANIFEST)
    write(root, "backend/app/modules/alpha/routes.py", "from .service import list_items\n")
    write(root, "backend/app/modules/alpha/service.py",
          "def list_items():\n    from app.modules.alpha import local_only\n    return local_only\n")
    write(root, "backend/app/modules/alpha/local_only.py", "X = 1\n")
    write(root, "backend/app/modules/alpha/tool.py", "import importlib\nM = importlib.import_module('app.modules.gamma.dyn')\n")
    write(root, "backend/app/modules/acts/service.py",
          "from pathlib import Path\nSCRIPT = Path(__file__).with_name('worker.py')\n"
          "JOB = Path(__file__).parent / 'examples' / 'job.py'\nCMD = ['python', '-m', 'app.modules.acts.shim']\n")
    write(root, "backend/app/modules/acts/worker.py", "W = 1\n")
    write(root, "backend/app/modules/acts/examples/job.py", "J = 1\n")
    write(root, "backend/app/modules/acts/shim.py", "S = 1\n")
    write(root, "backend/app/modules/gamma/dyn.py", "D = 1\n")
    write(root, "backend/app/modules/gamma/island_a.py", "from app.modules.gamma import island_b\n")
    write(root, "backend/app/modules/gamma/island_b.py", "from app.modules.gamma import island_a\n")
    write(root, "backend/app/modules/gamma/by_script.py", "B = 1\n")
    write(root, "backend/app/modules/beta/routes.py", "from app.modules.beta import helper\n")
    write(root, "backend/app/modules/beta/helper.py", "H = 1\n")
    write(root, "scripts/tool.py", "from app.modules.gamma import by_script\nURL = '/beta/scripted'\n")
    write(root, "e2e/walk.mjs", "await fetch(`${base}/beta/walked`, { method: 'POST' });\n")
    write(root, "frontend/src/api/client.ts", (
        'export const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? "http://127.0.0.1:8000";\n'
        "// `/beta/nobody` in a comment is not a caller\n"
    ))
    write(root, "frontend/src/api/alpha.ts", (
        'import { API_BASE_URL } from "./client";\n'
        "const base = (workspaceId: string) =>\n  `/workspaces/${encodeURIComponent(workspaceId)}/alpha`;\n"
        "export const list = (ws: string) => fetch(`${API_BASE_URL}${base(ws)}/items?limit=${10}`);\n"
        "export const run = (ws: string, id: string) => fetch(`${API_BASE_URL}${base(ws)}/items/${id}/run`);\n"
        "export const params = (ws: string, q: string) => `/workspaces/${ws}/alpha/parameters${q}`;\n"
        'export const asset = "/alpha/assets/";\n'
        "export const label = (n: number) => `${n} min ago`;\n"
        "export const probable = (prefix: string) => `${prefix}/probable/tail`;\n"
    ))
    write(root, "frontend/src/api/generated/ignored.ts", 'export const x = "/beta/nobody";\n')


def declare(root: Path, module: str, items: dict[str, str]) -> None:
    lines = "".join(f'"{key}" = "{reason}"\n' for key, reason in items.items())
    write(root, f"backend/app/modules/{module}/module.toml", MANIFEST + "\n[backend_only]\n" + lines)


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    make_tree(tmp_path)
    return tmp_path


def test_routes_match_frontend_literals_through_helpers_queries_and_prefixes(tree: Path) -> None:
    routes = gm.build_map(tree, routes=ROUTES).routes
    state = {key: item["state"] for key, item in routes.items()}
    assert state[("GET", "/workspaces/{workspace_id}/alpha/items")] == "ui"
    assert state[("POST", "/workspaces/{workspace_id}/alpha/items/{item_id}/run")] == "ui"
    assert state[("GET", "/workspaces/{workspace_id}/alpha/parameters")] == "ui"
    assert state[("GET", "/alpha/assets/{asset_path:path}")] == "ui"
    assert state[("GET", "/beta/probable/tail")] == "ui-probable"
    assert state[("POST", "/beta/walked")] == "backend-only (e2e)"
    assert state[("POST", "/beta/scripted")] == "backend-only (scripts)"
    assert state[("DELETE", "/beta/nobody")] == "none"
    assert routes[("GET", "/workspaces/{workspace_id}/alpha/items")]["callers"] == ["frontend/src/api/alpha.ts"]


def test_interpolation_after_static_text_does_not_match_a_sibling_route() -> None:
    assert not gm._path_matches(["workspaces", gm.HOLE, "parameters" + gm.HOLE], "/workspaces/{id}/economics",
                                tail=False)
    assert not gm._path_matches(["cfd-runs", gm.HOLE], "/ai/consult/{consult_id}/answer", tail=True)


def test_a_literal_starting_with_an_interpolated_segment_is_only_probable(tmp_path: Path) -> None:
    source = tmp_path / "src"
    source.mkdir()
    (source / "models.ts").write_text(
        "export const activate = (id: string) => request(`/${encodeURIComponent(id)}/activate`);\n", encoding="utf-8")
    [(_file, segments, resolved)] = gm.scan_path_literals(source, tmp_path)
    assert (segments, resolved) == (["activate"], False)
    assert not gm._path_matches(segments, "/requirements/{requirement_id}", tail=True)
    assert gm._path_matches(segments, "/local/models/{model_id}/activate", tail=True)


def test_files_are_classified_from_roots_with_their_chains(tree: Path) -> None:
    files = gm.build_map(tree, routes=ROUTES).files
    state = {rel.removeprefix("backend/app/modules/"): item["state"] for rel, item in files.items()}
    for wired in ("alpha/routes.py", "alpha/service.py", "alpha/local_only.py", "alpha/tool.py", "gamma/dyn.py",
                  "acts/service.py", "acts/worker.py", "acts/examples/job.py", "acts/shim.py",
                  "agents/hermes/supervisor.py"):
        assert state[wired] == "wired", wired
    assert state["beta/routes.py"] == "backend-only"
    assert state["beta/helper.py"] == "backend-only"
    assert state["gamma/by_script.py"] == "backend-only"
    assert state["gamma/island_a.py"] == "orphan"
    assert state["gamma/island_b.py"] == "orphan"
    assert files["backend/app/modules/alpha/local_only.py"]["chain"] == [
        "route:GET /workspaces/{workspace_id}/alpha/items", "backend/app/modules/alpha/routes.py",
        "backend/app/modules/alpha/service.py", "backend/app/modules/alpha/local_only.py"]
    assert files["backend/app/modules/gamma/by_script.py"]["chain"][0] == "script:scripts/tool.py"


def test_ai_tools_follow_branch_imports_and_local_helpers(tree: Path) -> None:
    map_ = gm.build_map(tree, routes=ROUTES)
    assert {cap: [f for f in files if not f.endswith("__init__.py")] for cap, files in map_.ai_branches.items()} == {
        "jarvis.acts_act": ["backend/app/modules/acts/service.py"],
        "jarvis.acts_read": ["backend/app/modules/acts/service.py"],
        "jarvis.alpha_read": ["backend/app/modules/alpha/tool.py"],
    }
    assert "backend/app/modules/gamma/dyn.py" in map_.ai_tools["jarvis.alpha_read"]


def undeclared(root: Path) -> list[str]:
    manifests = [gm.load_manifest(path, root) for path in gm.find_manifests(root)]
    return gm._declaration_problems(gm.build_map(root, routes=ROUTES), manifests)


FULL_BETA = {"DELETE /beta/nobody": "r", "POST /beta/walked": "r", "POST /beta/scripted": "r",
             "routes.py": "r", "helper.py": "r"}
FULL_GAMMA = {"island_a.py": "r", "island_b.py": "r", "by_script.py": "r"}


def test_undeclared_items_fail_and_declared_ones_pass(tree: Path) -> None:
    problems = undeclared(tree)
    assert any("'DELETE /beta/nobody'" in problem for problem in problems)
    assert any("'island_a.py'" in problem for problem in problems)
    declare(tree, "beta", FULL_BETA)
    declare(tree, "gamma", FULL_GAMMA)
    assert undeclared(tree) == []
    assert "| `DELETE /beta/nobody` | none | r | — |" in gm.render(tree, gm.build_map(tree, routes=ROUTES))


def test_empty_reason_and_stale_declarations_fail(tree: Path) -> None:
    declare(tree, "beta", {**FULL_BETA, "helper.py": " "})
    declare(tree, "gamma", {**FULL_GAMMA, "dyn.py": "now wired", "gone.py": "deleted"})
    problems = undeclared(tree)
    assert any("'helper.py' has an empty reason" in problem for problem in problems)
    assert any("stale backend_only declaration 'dyn.py'" in problem for problem in problems)
    assert any("stale backend_only declaration 'gone.py'" in problem for problem in problems)
    with pytest.raises(ValueError, match="capability map"):
        gm.render(tree, gm.build_map(tree, routes=ROUTES))


def test_the_repository_map_passes_and_launched_files_are_not_orphans() -> None:
    map_ = gm.build_map()
    manifests = [gm.load_manifest(path) for path in gm.find_manifests()]
    assert gm._declaration_problems(map_, manifests) == []
    for launched in ("agents/hermes/worker_shim.py", "runner/examples/batch_growth.py"):
        assert map_.files[f"backend/app/modules/{launched}"]["state"] != "orphan", launched


def test_tested_e2e_buckets_and_json_audit(tree: Path) -> None:
    write(tree, "backend/tests/test_alpha.py",
          "from app.modules.alpha import service\n"
          "def test_ok():\n    assert service\n")
    write(tree, "backend/tests/test_acts_string.py",
          'TARGET = "app.modules.acts.worker"\n')
    write(tree, "backend/tests/test_beta_route.py",
          'URL = "/beta/walked"\n')
    write(tree, "e2e/alpha_walk.mjs",
          'await fetch(`${base}/workspaces/${ws}/alpha/items`);\n')
    write(tree, "docs/alpha_capability_gaps.toml",
          '[[gap]]\nid = "gap_one"\narea = "cfd"\nsummary = "Multiphase missing"\nstatus = "missing"\n')

    declare(tree, "beta", FULL_BETA)
    declare(tree, "gamma", FULL_GAMMA)
    write(tree, "backend/app/modules/beta/module.toml",
          'purpose = "Beta."\nstatus = "live"\nowner = "maintainer"\n\n'
          '[backend_only]\n' + "".join(f'"{k}" = "{v}"\n' for k, v in FULL_BETA.items()) +
          '\n[audit]\npublic_case = "partial"\nalpha_target = "partial"\nnote = "Caveat and gap"\n')
    write(tree, "backend/app/modules/gamma/module.toml",
          'purpose = "Gamma."\nstatus = "in-development"\nowner = "maintainer"\n\n'
          '[backend_only]\n' + "".join(f'"{k}" = "{v}"\n' for k, v in FULL_GAMMA.items()) +
          '\n[audit]\npublic_case = "n/a"\nalpha_target = "built_badly"\nnote = "Needs rethink"\n')

    map_ = gm.build_map(tree, routes=ROUTES)
    assert map_.tested_files["backend/app/modules/alpha"] == ["backend/tests/test_alpha.py"]
    assert map_.tested_files["backend/app/modules/acts"] == ["backend/tests/test_acts_string.py"]
    assert map_.tested_files["backend/app/modules/beta"] == ["backend/tests/test_beta_route.py"]
    assert map_.tested_files["backend/app/modules/gamma"] == []
    assert map_.e2e_walks["backend/app/modules/alpha"] == ["e2e/alpha_walk.mjs"]
    assert map_.e2e_walks["backend/app/modules/beta"] == ["e2e/walk.mjs"]
    assert map_.e2e_walks["backend/app/modules/acts"] == []

    rendered = gm.render(tree, map_)
    assert "| Tested | E2E flow | Public case | Alpha target | LOC |" in rendered
    assert "## Capability audit report" in rendered
    assert "### Built badly" in rendered
    assert "### Built but not wired" in rendered
    assert "### Missing" in rendered
    assert "### Fine" in rendered
    assert "`gap:gap_one`" in rendered

    payload = json.loads(gm.map_json(map_, tree))
    audit = payload["audit"]
    assert audit["modules"]["backend/app/modules/alpha"]["tested_files"] == 1
    assert audit["modules"]["backend/app/modules/alpha"]["e2e_walks"] == 1
    assert audit["modules"]["backend/app/modules/beta"]["public_case"] == "partial"
    assert audit["modules"]["backend/app/modules/gamma"]["alpha_target"] == "built_badly"
    buckets = audit["buckets"]
    assert set(buckets["built_badly"]) == {"backend/app/modules/beta", "backend/app/modules/gamma"}
    assert set(buckets["built_but_not_wired"]) == {"backend/app/modules/beta", "backend/app/modules/gamma"}
    assert buckets["missing"] == ["gap:gap_one", "backend/app/modules/beta"]
    assert set(buckets["fine"]) == {"backend/app/modules/acts", "backend/app/modules/alpha"}
