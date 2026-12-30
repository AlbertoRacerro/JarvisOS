import { DESIGN_NODES, type DesignNode } from "../components/design/DesignComponentTree";

// The Design view lives in the URL (/design/project?stage=cad&component=<id>&node=geometry), so the shell's Back and
// Forward walk it like pages: Plant, then the component opened from it, then a node of that component.
// Dynamic sits next to Plant: both work on the version's Process draft, the stages after them on one component.
export const STAGES = ["Plant", "Dynamic", "Materials", "CAD", "Motion/Mechanics", "CFD", "Optics", "Reduced model", "Costi"] as const;
export type Stage = (typeof STAGES)[number];
/** `draftId` is the flowsheet shown, at steady state or over time (`&draft=<id>`); absent means the version's Plant draft. `axial` opens Axial O2 drawer.
 *  `runId` opens that flow run on the Physics node (`&run=<id>`). `compareIds` selects generic runs side by side on Results (`&compare=id1,id2`).
 *  `versionId` (`&version=<id>`) is consumed once: Design activates that version, then drops it from the URL. */
export type DesignView = Readonly<{ stage: Stage; componentId: string | null; node: DesignNode; draftId?: string | null; axial?: boolean; runId?: string | null; compareIds?: readonly string[] | null; versionId?: string | null }>;

/**
 * Three spaces hold the stages. Impianto is always the flowsheet, at steady state or over time; Modello 3D is always the
 * part, seen through one physics at a time; Costi is the money. The stages keep their names and links.
 */
export type Space = "plant" | "model" | "costs";
export const SPACES: ReadonlyArray<Readonly<{ id: Space; label: string; stages: readonly Stage[] }>> = [
  { id: "plant", label: "Impianto", stages: ["Plant", "Dynamic"] },
  { id: "model", label: "Modello 3D", stages: ["CAD", "Materials", "CFD", "Motion/Mechanics", "Optics", "Reduced model"] },
  { id: "costs", label: "Costi", stages: ["Costi"] }
];
export const STAGE_LABEL: Record<Stage, string> = { Plant: "Regime", Dynamic: "Nel tempo", CAD: "Geometria", Materials: "Materiali", CFD: "Fluido",
  "Motion/Mechanics": "Strutture e moto", Optics: "Luce", "Reduced model": "Modello ridotto", Costi: "Costi" };
/** A component opened without a physics (its parameters) belongs to the 3D model, not to the flowsheet. */
export const spaceOf = (view: Pick<DesignView, "stage" | "componentId">): Space =>
  view.stage === "Plant" && view.componentId ? "model" : SPACES.find((space) => space.stages.includes(view.stage))!.id;

const STAGE_SLUG: Record<Stage, string> = { Plant: "plant", Dynamic: "dynamic", Materials: "materials", CAD: "cad", "Motion/Mechanics": "mechanics", CFD: "cfd", Optics: "optics", "Reduced model": "reduced-model", Costi: "costs" };
/** The node each stage opens on; a link with a component but no node opens there too. */
export const STAGE_NODE: Record<Stage, DesignNode> = { Plant: "Parameters", Dynamic: "Parameters", Materials: "Materials", CAD: "Geometry", "Motion/Mechanics": "Physics", CFD: "Results", Optics: "Physics", "Reduced model": "Reduced model", Costi: "Parameters" };
const VIEW_PARAMS = ["stage", "component", "node", "draft", "axial", "run", "compare", "version"] as const;
const nodeSlug = (node: DesignNode) => node.toLowerCase().replace(/ /g, "-");
/** Retired node slugs that old links still carry: Studies merged into Results. */
const NODE_ALIASES: Readonly<Record<string, DesignNode>> = { studies: "Results" };
const idParam = (value: string | null) => { const id = value?.trim() ?? ""; return id && id.length <= 200 ? id : null; };
const compareParam = (value: string | null): string[] | null => {
  if (!value) return null;
  const ids = value.split(",").map((part) => part.trim()).filter((id) => id.length > 0 && id.length <= 200);
  const unique = ids.filter((id, idx) => ids.indexOf(id) === idx).slice(0, 2);
  return unique.length ? unique : null;
};

/** Unknown or malformed values fall back to Plant, no component and the stage's own node; a draft is read on the flowsheet only (Plant without a component, Dynamic). */
export function readDesignView(search: string): DesignView {
  const params = new URLSearchParams(search);
  const stage = STAGES.find((item) => STAGE_SLUG[item] === params.get("stage")) ?? "Plant";
  const componentId = idParam(params.get("component"));
  const slug = params.get("node") ?? "";
  const node = componentId ? DESIGN_NODES.find((item) => nodeSlug(item) === slug) ?? NODE_ALIASES[slug] : undefined;
  const draftId = stage === "Dynamic" || (stage === "Plant" && !componentId) ? idParam(params.get("draft")) : null;
  const axial = params.get("axial") === "true" || params.get("axial") === "1";
  const runId = node === "Physics" ? idParam(params.get("run")) : null;
  const compareIds = node === "Results" ? compareParam(params.get("compare")) : null;
  const versionId = componentId ? idParam(params.get("version")) : null;
  return { stage, componentId, node: node ?? STAGE_NODE[stage], ...(draftId ? { draftId } : {}), ...(axial ? { axial: true } : {}), ...(runId ? { runId } : {}),
    ...(compareIds ? { compareIds } : {}), ...(versionId ? { versionId } : {}) };
}

/** Plant without a component is the bare /design/project; other query parameters are kept as they are. */
export function designViewHref(view: DesignView, search: string): string {
  const params = new URLSearchParams(search);
  VIEW_PARAMS.forEach((name) => params.delete(name));
  if (view.stage !== "Plant") params.set("stage", STAGE_SLUG[view.stage]);
  if (view.componentId) { params.set("component", view.componentId); params.set("node", nodeSlug(view.node)); }
  if ((view.stage === "Dynamic" || (view.stage === "Plant" && !view.componentId)) && view.draftId) params.set("draft", view.draftId);
  if (view.stage === "Dynamic" && view.axial) params.set("axial", "true");
  if (view.componentId && view.node === "Physics" && view.runId) params.set("run", view.runId);
  if (view.componentId && view.node === "Results" && view.compareIds?.length) params.set("compare", view.compareIds.slice(0, 2).join(","));
  if (view.componentId && view.versionId) params.set("version", view.versionId);
  const query = params.toString();
  return `/design/project${query ? `?${query}` : ""}`;
}
