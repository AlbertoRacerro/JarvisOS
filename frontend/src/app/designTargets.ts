// Spec 229 acceptance 6: the one registry of stable semantic targets on the Design surface, and the
// per-stage postconditions that the operator discovery proof checks now and guided walkthroughs (224/225)
// will read later. Targets name operator-visible controls and panels; they never carry behaviour.

export type DesignTargetSurface = "rail" | "design";

export type DesignTarget = Readonly<{
  /** Accessible role the element exposes (implicit or explicit). */
  role: string;
  /** Accessible name; a RegExp source when the name embeds live data. */
  name: string;
  surface: DesignTargetSurface;
  /** Rendered only in a given state (stage, selection, empty project); otherwise always present on its surface. */
  when?: string;
}>;

export const DESIGN_TARGETS = {
  "rail.back": { role: "button", name: "Back", surface: "rail" },
  "rail.forward": { role: "button", name: "Forward", surface: "rail" },
  "rail.design": { role: "link", name: "Design", surface: "rail" },
  "rail.memory": { role: "link", name: "Memory", surface: "rail" },
  "rail.development": { role: "link", name: "Development", surface: "rail" },
  "rail.coding": { role: "link", name: "Coding", surface: "rail" },
  "rail.settings": { role: "link", name: "Settings", surface: "rail" },
  "rail.tools": { role: "navigation", name: "Design tools", surface: "rail" },
  "rail.tool.process": { role: "link", name: "Process editor", surface: "rail", when: "Design tools expanded" },
  "rail.tool.studies": { role: "link", name: "Engineering studies", surface: "rail", when: "Design tools expanded" },
  "rail.tool.bluecad": { role: "link", name: "BlueCad workbench", surface: "rail", when: "Design tools expanded" },
  "rail.tool.studio": { role: "link", name: "Studio", surface: "rail", when: "Design tools expanded" },
  "rail.tool.engineering-data": { role: "link", name: "Engineering data", surface: "rail", when: "Design tools expanded" },
  "rail.tool.runs": { role: "link", name: "Runs", surface: "rail", when: "Design tools expanded" },
  "design.project-picker": { role: "combobox", name: "Project", surface: "design" },
  "design.version-picker": { role: "combobox", name: "Project version", surface: "design" },
  "design.example-open": { role: "button", name: "Open case study C1", surface: "design", when: "project without Design content while the C1 case study (Example workspace) exists" },
  "design.stages": { role: "navigation", name: "Sezioni del progetto", surface: "design" },
  "design.requirements": { role: "button", name: "Requisiti", surface: "design" },
  "design.space.plant": { role: "button", name: "Impianto", surface: "design" },
  "design.space.model": { role: "button", name: "Modello 3D", surface: "design" },
  "design.stage.costs": { role: "button", name: "Costi", surface: "design" },
  "design.stage.plant": { role: "button", name: "Regime", surface: "design", when: "Impianto space" },
  "design.stage.dynamic": { role: "button", name: "Nel tempo", surface: "design", when: "Impianto space" },
  "design.stage.materials": { role: "button", name: "Materiali", surface: "design", when: "Modello 3D space" },
  "design.stage.cad": { role: "button", name: "Geometria", surface: "design", when: "Modello 3D space" },
  "design.stage.mechanics": { role: "button", name: "Strutture e moto", surface: "design", when: "Modello 3D space" },
  "design.stage.cfd": { role: "button", name: "Fluido", surface: "design", when: "Modello 3D space" },
  "design.stage.optics": { role: "button", name: "Luce", surface: "design", when: "Modello 3D space" },
  "design.stage.reduced-model": { role: "button", name: "Modello ridotto", surface: "design", when: "Modello 3D space" },
  "design.tree": { role: "tree", name: "Component model tree", surface: "design", when: "version has components" },
  "design.tree.node.parameters": { role: "treeitem", name: "^Parametri", surface: "design", when: "component selected" },
  "design.tree.node.geometry": { role: "treeitem", name: "^Geometria", surface: "design", when: "component selected" },
  "design.tree.node.materials": { role: "treeitem", name: "^Materiali", surface: "design", when: "component selected" },
  "design.tree.node.physics": { role: "treeitem", name: "^Fisica", surface: "design", when: "component selected" },
  "design.tree.node.mesh": { role: "treeitem", name: "^Mesh", surface: "design", when: "component selected" },
  "design.tree.node.results": { role: "treeitem", name: "^Risultati", surface: "design", when: "component selected" },
  "design.tree.node.reduced-model": { role: "treeitem", name: "^Modello ridotto", surface: "design", when: "component selected" },
  "design.panel.plant": { role: "region", name: "Impianto", surface: "design", when: "Impianto space" },
  "design.panel.mechanics": { role: "region", name: "Strutture e moto", surface: "design", when: "Motion/Mechanics stage" },
  "design.panel.axial-o2": { role: "group", name: "Axial O2 (tube)", surface: "design", when: "Nel tempo with Nuova prova and Tutte le impostazioni open" },
  "design.panel.viewport": { role: "region", name: "Component viewport", surface: "design", when: "component stages" },
  "design.panel.inspector": { role: "complementary", name: "Inspector", surface: "design", when: "component stages" },
  "design.panel.feature-inspector": { role: "region", name: "Feature inspector", surface: "design", when: "Geometry node" },
  "design.node.attach-model": { role: "button", name: "Attach model", surface: "design", when: "Physics or Geometry node" },
  "design.fluid.setup": { role: "form", name: "Nuova simulazione", surface: "design", when: "Fluido, Risultati node, a straight tube" },
  "design.panel.cfd-studies": { role: "region", name: "CFD study templates", surface: "design", when: "Fluido, Registro completo e modello ridotto expanded" },
  "design.panel.cfd-runs": { role: "region", name: "CFD runs", surface: "design", when: "Fluido, Registro completo e modello ridotto expanded" },
  "design.panel.cfd-field-3d": { role: "region", name: "Pezzo in 3D", surface: "design", when: "Fluido, a finished run painted on the part" },
  "design.panel.cfd-field": { role: "region", name: "CFD field slice", surface: "design", when: "Fluido, Sezione e confronto (the first compared run)" },
  "design.field.run": { role: "group", name: "Prova mostrata", surface: "design", when: "Fluido, Risultati node, at least one run" },
  "design.field.compare": { role: "group", name: "Compare runs", surface: "design", when: "Fluido, Sezione e confronto" },
  "design.field.section": { role: "button", name: "Sezione e confronto", surface: "design", when: "Fluido, Risultati node" },
  "design.field.pressure": { role: "button", name: "p", surface: "design", when: "Fluido, Sezione e confronto, field available" },
  "design.field.velocity": { role: "button", name: "|U|", surface: "design", when: "Fluido, Sezione e confronto, field available" },
  "design.field.zoom-in": { role: "button", name: "Zoom in", surface: "design", when: "Fluido, Sezione e confronto, field available" },
  "design.field.zoom-out": { role: "button", name: "Zoom out", surface: "design", when: "Fluido, Sezione e confronto, field available" },
  "design.field.reset": { role: "button", name: "Reset view", surface: "design", when: "Fluido, Sezione e confronto, field available" },
  "design.field.expand": { role: "button", name: "^(A tutta larghezza|Mostra il pannello)$", surface: "design", when: "Results node, Sezione e confronto open" },
  "design.workshop.library": { role: "button", name: "^(Show|Hide) library$", surface: "design", when: "Workshop open" },
  "design.workshop.focus": { role: "button", name: "^(Exit focus|Focus)$", surface: "design", when: "Workshop model open" },
  "design.workshop.view-explanation": { role: "button", name: "Explanation", surface: "design", when: "Workshop Explanation & code" },
  "design.workshop.view-split": { role: "button", name: "Side by side", surface: "design", when: "Workshop Explanation & code" },
  "design.workshop.view-code": { role: "button", name: "Python", surface: "design", when: "Workshop Explanation & code" },
  "design.workshop.notes": { role: "button", name: "Contract & notes", surface: "design", when: "Workshop focused Explanation & code" },
  "design.workshop.splitter": { role: "separator", name: "Resize explanation and code", surface: "design", when: "Workshop side by side" },
  "design.panel.reduced-model": { role: "region", name: "CFD reduced models", surface: "design", when: "Reduced model node" },
  "design.panel.materials": { role: "region", name: "Materials", surface: "design", when: "Materials stage" },
  "design.panel.costs": { role: "region", name: "Costi", surface: "design", when: "Costi stage" },
  "design.panel.optics": { role: "region", name: "Luce", surface: "design", when: "Optics stage" },
  "design.panel.optics-inputs": { role: "region", name: "Dati ottici", surface: "design", when: "Optics stage" },
  "design.panel.prediction": { role: "region", name: "Previsione nel tempo", surface: "design", when: "Optics stage" },
  "design.panel.dynamic": { role: "region", name: "Nel tempo", surface: "design", when: "Dynamic stage" },
  "design.dynamic.draft": { role: "combobox", name: "Flowsheet da simulare", surface: "design", when: "Nel tempo with Nuova prova and Tutte le impostazioni open, version with several Process drafts" },
  "design.time.setup": { role: "button", name: "Nuova prova", surface: "design", when: "Nel tempo with a flowsheet; named Chiudi while open" },
  "design.dynamic.steps": { role: "navigation", name: "Dynamic simulation steps", surface: "design", when: "Nel tempo with Nuova prova and Tutte le impostazioni open" },
  "design.link.process-editor": { role: "link", name: "Editor completo", surface: "design", when: "Impianto space, first version" },
  "design.link.environment": { role: "button", name: "Meteo e mare…", surface: "design", when: "Impianto space" },
  "design.link.bluecad": { role: "link", name: "Apri il banco CAD", surface: "design", when: "Geometry node, first version" },
  "design.link.studies": { role: "link", name: "Apri gli studi", surface: "design", when: "Results node, first version" },
  "design.link.studio": { role: "link", name: "Apri Studio", surface: "design", when: "Library expanded, first version" }
} as const satisfies Readonly<Record<string, DesignTarget>>;

export type DesignTargetId = keyof typeof DESIGN_TARGETS;

/** Spread onto the element that carries the target's role and accessible name. */
export const designTarget = (id: DesignTargetId) => ({ "data-jarvis-target": id });

/**
 * Components-tree rows are data, not registry entries: each carries its component's name so Bubu can point at one
 * ("design.tree.component.c1-cfd"). A repeated name gets "-2", "-3" ...; `taken` collects the ids handed out so far.
 */
export function componentTargetId(name: string, taken: Set<string>): string {
  const base = `design.tree.component.${name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40).replace(/-+$/, "") || "component"}`;
  let id = base;
  for (let n = 2; taken.has(id); n += 1) id = `${base}-${n}`;
  taken.add(id);
  return id;
}

export type DesignStageName = "Plant" | "Dynamic" | "Materials" | "CAD" | "Motion/Mechanics" | "CFD" | "Optics" | "Reduced model" | "Costi";

export type StagePostcondition = Readonly<{
  /** Target that must be visible once the stage is reached. */
  target: DesignTargetId;
  /** Human-readable condition on that target, checked by the discovery proof. */
  holds: string;
}>;

/** What must be true once each stage is reached on a project with that stage's content. */
export const DESIGN_STAGE_POSTCONDITIONS: Readonly<Record<DesignStageName, readonly StagePostcondition[]>> = {
  Plant: [
    { target: "design.panel.plant", holds: "the version's Plant flowsheet shows its Process units" },
    { target: "design.tree", holds: "the Components tree lists the version's components" }
  ],
  Dynamic: [
    { target: "design.panel.dynamic", holds: "the time line of the last finished run is under the flowsheet, or the panel to prepare the first one is open" },
    { target: "design.dynamic.steps", holds: "with Nuova prova and Tutte le impostazioni open, the numbered steps Scenario, Schedule & controllers, Run, Results & compare each show the chosen draft's state and open their section" }
  ],
  Materials: [
    { target: "design.panel.materials", holds: "workspace material cards, missing canonical properties ('manca il dato'), sources, and assistant undo are shown" }
  ],
  CAD: [
    { target: "design.tree.node.geometry", holds: "the Geometry node of the selected component is current" },
    { target: "design.panel.viewport", holds: "the attached validated geometry renders in the 3D viewport" }
  ],
  "Motion/Mechanics": [
    { target: "design.panel.mechanics", holds: "the panel evaluates wave motion and mooring tension with check sheet" }
  ],
  CFD: [
    { target: "design.panel.cfd-field-3d", holds: "the first checked finished run is painted on the part while it still matches the geometry" },
    { target: "design.field.run", holds: "Sul pezzo lists every stored run with its state, the latest finished one chosen by default; Confronta con picks the one before" },
    { target: "design.panel.cfd-field", holds: "with Sezione e confronto on, each checked run's field slice renders with legend and units, stacked one below the other" },
    { target: "design.fluid.setup", holds: "the settings of the shown run are filled in, a change is marked against it, and Avvia la simulazione saves them and starts a run whose residuals and time left show under the part" },
    { target: "design.panel.cfd-studies", holds: "with Registro completo e modello ridotto expanded, the toolchain line and study templates are shown" },
    { target: "design.panel.cfd-runs", holds: "with Registro completo e modello ridotto expanded, the runs list shows every stored run with its state" }
  ],
  Optics: [
    { target: "design.panel.optics-inputs", holds: "every photobioreactor unit's optics inputs are listed, unset values as not set" },
    { target: "design.panel.prediction", holds: "every flowsheet with a finished run over time is listed and opens in Nel tempo" }
  ],
  "Reduced model": [
    { target: "design.panel.reduced-model", holds: "published reduced models show their status and Process pin" }
  ],
  Costi: [
    { target: "design.panel.costs", holds: "the economics assumptions, CAPEX and OPEX tables, and deterministic evaluation summary are shown" }
  ]
};
