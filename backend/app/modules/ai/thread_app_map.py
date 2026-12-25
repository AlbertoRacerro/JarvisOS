"""Bubu's navigation guide: how the app is laid out, selected by the page's route.

The model only receives the flat list of visible targets, so it cannot know that "CFD results" means
CFD stage -> component in the Components tree -> Results node. This module holds a short, hand-maintained
"how to get around" text per area. It is reference data for the model, never an instruction to act.

Facts come from the frontend (rail/Rail.tsx, ProjectSwitcher.tsx, pages/DesignProject.tsx, designView.ts,
components/design/DesignComponentTree.tsx, app/designTargets.ts, app/routes.ts); keep them in step with it.
Target ids are written out so the model can point at them when they are in the visible list.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

# Budget: one area stays around 600-1200 characters so the page block stays short.
MAX_AREA_CHARS = 1200
MAX_GUIDE_CHARS = 2600

_RAIL = (
    "Everywhere: the left rail has Back/Forward arrows (rail.back, rail.forward); the project picker "
    "(design.project-picker), which inside a case study such as C1 is replaced by a \"Back to <project>\" button; "
    "and the links Design (rail.design), Memory, Development, Coding, Settings. Under Design, \"More Design tools\" "
    "(rail.tools; open it first) holds Process editor (rail.tool.process), Engineering studies (rail.tool.studies), "
    "BlueCad workbench (rail.tool.bluecad), Studio (rail.tool.studio), Engineering data (rail.tool.engineering-data), "
    "Runs (rail.tool.runs). The top bar's \"Show navigator\" lists the pages of the current section."
)

_DESIGN = (
    "Design (/design/project) has three spaces at the top: Impianto (design.space.plant), Modello 3D "
    "(design.space.model), Costi (design.stage.costs), and the version picker (design.version-picker, also case "
    "studies). Impianto is the flowsheet: Regime (design.stage.plant) or Nel tempo (design.stage.dynamic). "
    "Modello 3D is the selected part, one physics at a time: Geometria, Materiali, Fluido, Strutture e "
    "moto, Luce, Modello ridotto (ids design.stage.<cad|materials|cfd|mechanics|optics|reduced-model>); its "
    "buttons show only while it is open: point to the space first. "
    "Left: the Components tree (design.tree). A component row (design.tree.component.<name>) shows its nodes only once "
    "selected (ids design.tree.node.<parameters|geometry|materials|physics|mesh|results|reduced-model>). "
    "Centre: the part and its result; right: the Inspector. Below the tree: add a component; the Library fold lists "
    "Studio models, it is NOT where simulation results are; the Versioni fold forks the version."
)

_DESIGN_STAGES = {
    "cfd": (
        "CFD results: Fluido (design.stage.cfd), then the component row in the tree, then "
        "Risultati (design.tree.node.results; opens by itself in Fluido). In the Inspector \"Sul pezzo\" "
        "(design.field.run) chooses the run painted on the part (design.panel.cfd-field-3d), \"Confronta con\" the one "
        "before; click a point to read it. A quarter is computed, the rest is its symmetry mirror image, not computed. To start a new "
        "simulation change the settings below (design.fluid.setup) and press \"Avvia la simulazione\": residuals, time "
        "left and \"Ferma\" show under the part. "
        "Mesh settings: node Mesh (design.tree.node.mesh). Physics models: node Fisica."
    ),
    "plant": (
        "Regime (design.panel.plant) is the process flowsheet at steady state: click a unit to select it, double-click "
        "to open it in Modello 3D. Its toolbar has \"Calcola il regime\" (\"Completa i dati (n)\" opens what is missing), "
        "substances, Solver console (\"Console del solutore\"); Meteo e mare... "
        "is design.link.environment; the full editor is design.link.process-editor."
    ),
    "dynamic": (
        "Nel tempo (design.panel.dynamic) is the same flowsheet run over time. The time line under it moves the instant "
        "(or plays it) and every unit shows the chosen quantity there. \"Nuova prova\" (design.time.setup): weather, "
        "first day, length, then \"Avvia la simulazione\"; its fold \"Tutte le impostazioni\" has the draft choice "
        "(design.dynamic.draft) and the four steps in design.dynamic.steps: 1 Scenario, 2 Schedule & "
        "controllers (optional), 3 Run, 4 Results & compare."
    ),
    "mechanics": (
        "Strutture e moto (design.panel.mechanics): waves and mooring. The Inspector holds the sea conditions, the float "
        "data and the saved runs; the part shows the two extreme positions of the chosen motion, the numbers are below. "
        "Resistenza e fatica fold: beam, pressure, wave load and fatigue checks. Finite element stress is not shown here yet."
    ),
    "cad": (
        "Geometria: node Geometria (design.tree.node.geometry). The "
        "Inspector has the Feature inspector (design.panel.feature-inspector): Add tube, bend, manifold or serpentine; "
        "edit dimensions; Enabled checkbox and Remove per feature; Rebuild geometry makes a new revision; Undo "
        "restores the previous one. Add a serpentine as a later feature, choose Placed freely (instead of Connected to "
        "previous outlet), set Position X/Y/Z mm and Heading deg, then Rebuild geometry; it appears as a detached group "
        "in the geometry viewport. Place in viewport shows a Move/Rotate handle. "
        "Attach a BlueCad candidate (design.node.attach-model) or generate geometry from Process."
    ),
    "reduced-model": "Modello ridotto: select the component, node Modello ridotto: published reduced models and their status.",
    "optics": "Luce lists the optics inputs of every photobioreactor unit and opens the prediction over time on the flowsheet (design.panel.optics).",
}

_DESIGN_EXAMPLES = (
    "Examples: For C1 CFD results, point first to the visible C1-CFD component row, "
    "then Risultati; C1-horizontal is different. If C1-CFD is absent, point to visible Modello 3D "
    "or version picker. To return from a case study, point to its visible 'Back to "
    "<project>' button; otherwise use the project picker."
)

_AREAS: tuple[tuple[str, str], ...] = (
    ("/design/studio", (
        "Studio (calculation models). Left: Library of published models, \"Drafts & models\", \"+ New model\", "
        "\"Open example workspace\". Pick a model: its tabs are Contract, Explanation & code, Documentation, Tests, "
        "Versions, Run (process units and procedures have fewer or different tabs, e.g. Steps, Test bench). In "
        "Explanation & code, the buttons Explanation / Side by side / Python switch the view "
        "(ids design.workshop.view-<explanation|split|code>). Inside Design the same editor is the Workshop "
        "(Show library, Focus, Back to Design)."
    )),
    ("/design/process", (
        "Process editor: the same flowsheet as Design > Plant. Add streams and units from the palette, click an "
        "object to open its inspector. Toolbar \"Process actions\": \"Calcola il regime\", substances, Solver console "
        "(\"Console del solutore\"), Altro (draft picker, New draft, Validate, History). The status line says whether the steady-state "
        "results are current or stale."
    )),
    ("/design/project", _DESIGN),
    ("/memory", (
        "Memory has three pages: Project Basis (project knowledge revisions and search), Models (model dossiers: "
        "\"Models & versions\", then the version dossier), Literature. Switch with the rail's Memory link or \"Show "
        "navigator\"."
    )),
    ("/development", (
        "Development has Roadmap (Timeline and Calendar views). Switch with \"Show navigator\"."
    )),
    ("/coding", (
        "Coding has Repository (browse the repository files, breadcrumb on top) and Runtime. Switch with \"Show "
        "navigator\"."
    )),
    ("/settings", (
        "Settings pages: Appearance (appearance and accent), AI (permission and budget, provider catalogue, usage), "
        "System. Switch with \"Show navigator\"."
    )),
)


def _area_for(path: str) -> str:
    for prefix, text in _AREAS:
        if path == prefix or path.startswith(prefix + "/"):
            return text
    return ""


def app_map_for_route(route: str) -> str:
    """The navigation guide for the page at ``route`` (path with optional query), at most ``MAX_GUIDE_CHARS``."""
    parts = urlsplit(route or "")
    path = parts.path.rstrip("/") or "/"
    pieces = [_RAIL, _area_for(path)]
    if path == "/design/project":
        stage = (parse_qs(parts.query).get("stage") or ["plant"])[0]
        pieces.append(_DESIGN_STAGES.get(stage, ""))
        pieces.append(_DESIGN_EXAMPLES)
    return "\n".join(piece for piece in pieces if piece)[:MAX_GUIDE_CHARS]
