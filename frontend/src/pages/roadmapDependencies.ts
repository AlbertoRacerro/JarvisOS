// Pure helpers for the roadmap item Dependencies and Links sections.
// Labels come from the titled objects already loaded for the workspace;
// a raw id is never used as a visible label when a title is available.

export type RoadmapItemSummary = { id: string; title: string; status: string };

export type RoadmapDependencyRef = { depends_on_item_id: string };

export type RoadmapDependencyRow = {
  dependency: RoadmapDependencyRef;
  item: RoadmapItemSummary | null;
  title: string;
};

export const ROADMAP_LINK_REF_TYPES = [
  "requirement",
  "parameter",
  "model_spec",
  "simulation_run",
  "decision",
  "literature_entry"
] as const;

export type RoadmapLinkRefType = (typeof ROADMAP_LINK_REF_TYPES)[number];

export type RoadmapLinkRef = { id: string; ref_type: string; ref_id: string };

export type RoadmapLinkRow = { link: RoadmapLinkRef; label: string };

export type RoadmapLinkTarget = { ref_type: RoadmapLinkRefType; ref_id: string; label: string };

export type RoadmapLinkTargetCollections = {
  requirements: readonly { id: string; statement: string }[];
  parameters: readonly { id: string; name: string; symbol?: string | null }[];
  modelSpecs: readonly { id: string; title: string }[];
  simulationRuns: readonly { id: string; run_label?: string | null }[];
  decisions: readonly { id: string; title: string }[];
  literatureEntries: readonly {
    id: string;
    statement?: string | null;
    value_text?: string | null;
    value_number?: number | null;
    unit?: string | null;
    source_title?: string | null;
  }[];
};

const trimmed = (value: string | null | undefined): string => (value ?? "").trim();

function literatureEntryLabel(entry: RoadmapLinkTargetCollections["literatureEntries"][number]): string {
  const statement = trimmed(entry.statement);
  if (statement) return statement;
  const valueText = trimmed(entry.value_text);
  if (valueText) return valueText;
  if (entry.value_number !== null && entry.value_number !== undefined) {
    const unit = trimmed(entry.unit);
    return unit ? `${entry.value_number} ${unit}` : `${entry.value_number}`;
  }
  const sourceTitle = trimmed(entry.source_title);
  return sourceTitle || "Untitled literature entry";
}

/** Every linkable object, labelled by the title it already carries. */
export function linkTargetsFromCollections(collections: RoadmapLinkTargetCollections): RoadmapLinkTarget[] {
  return [
    ...collections.requirements.map((row): RoadmapLinkTarget => ({
      ref_type: "requirement",
      ref_id: row.id,
      label: trimmed(row.statement) || "Untitled requirement"
    })),
    ...collections.parameters.map((row): RoadmapLinkTarget => {
      const name = trimmed(row.name) || "Untitled parameter";
      const symbol = trimmed(row.symbol);
      return { ref_type: "parameter", ref_id: row.id, label: symbol ? `${name} (${symbol})` : name };
    }),
    ...collections.modelSpecs.map((row): RoadmapLinkTarget => ({
      ref_type: "model_spec",
      ref_id: row.id,
      label: trimmed(row.title) || "Untitled model spec"
    })),
    ...collections.simulationRuns.map((row): RoadmapLinkTarget => ({
      ref_type: "simulation_run",
      ref_id: row.id,
      label: trimmed(row.run_label) || "Unnamed run"
    })),
    ...collections.decisions.map((row): RoadmapLinkTarget => ({
      ref_type: "decision",
      ref_id: row.id,
      label: trimmed(row.title) || "Untitled decision"
    })),
    ...collections.literatureEntries.map((row): RoadmapLinkTarget => ({
      ref_type: "literature_entry",
      ref_id: row.id,
      label: literatureEntryLabel(row)
    }))
  ];
}

/** Resolve each dependency to its work item title; never fall back to the raw id. */
export function dependencyRows(
  items: readonly RoadmapItemSummary[],
  dependencies: readonly RoadmapDependencyRef[]
): RoadmapDependencyRow[] {
  const byId = new Map(items.map((item) => [item.id, item]));
  return dependencies.map((dependency) => {
    const item = byId.get(dependency.depends_on_item_id) ?? null;
    return { dependency, item, title: item?.title ?? "not found in this workspace" };
  });
}

/** Other work items that can still be added: not this item, not already a dependency. */
export function availableDependencies(
  items: readonly RoadmapItemSummary[],
  itemId: string,
  dependencies: readonly RoadmapDependencyRef[]
): RoadmapItemSummary[] {
  const existing = new Set(dependencies.map((dependency) => dependency.depends_on_item_id));
  return items.filter((item) => item.id !== itemId && !existing.has(item.id));
}

export const WAITING_FOR_UNFINISHED_LINE = "Waiting for unfinished dependencies.";

/** One short line while any dependency is not Done; otherwise no line. */
export function dependencyWaitingLine(rows: readonly RoadmapDependencyRow[]): string | null {
  return rows.some((row) => row.item?.status !== "Done") ? WAITING_FOR_UNFINISHED_LINE : null;
}

/** Targets of one type that are not already linked to the item. */
export function availableLinkTargets(
  targets: readonly RoadmapLinkTarget[],
  links: readonly RoadmapLinkRef[],
  refType: RoadmapLinkRefType
): RoadmapLinkTarget[] {
  const linked = new Set(links.map((link) => `${link.ref_type}:${link.ref_id}`));
  return targets.filter((target) => target.ref_type === refType && !linked.has(`${target.ref_type}:${target.ref_id}`));
}

export type RoadmapLinkTargetLoadState = "loading" | "loaded" | "error";

export function roadmapItemRequestKey(workspaceId: string, itemId: string): string {
  return `${workspaceId}\0${itemId}`;
}

/**
 * Orders per-(workspace, item) GET reads so a delayed read issued before a
 * mutation committed can never overwrite a fresher read issued afterward.
 */
export class ItemRequestSequencer {
  private readonly latest = new Map<string, number>();

  next(workspaceId: string, itemId: string): number {
    const key = roadmapItemRequestKey(workspaceId, itemId);
    const seq = (this.latest.get(key) ?? 0) + 1;
    this.latest.set(key, seq);
    return seq;
  }

  isLatest(workspaceId: string, itemId: string, seq: number): boolean {
    return this.latest.get(roadmapItemRequestKey(workspaceId, itemId)) === seq;
  }

  clear(): void {
    this.latest.clear();
  }
}

/** Each link labelled by its target title; never fall back to the raw ref id. */
export function linkRows(
  links: readonly RoadmapLinkRef[],
  targets: readonly RoadmapLinkTarget[],
  targetLoadState?: Partial<Record<string, RoadmapLinkTargetLoadState>>
): RoadmapLinkRow[] {
  const byRef = new Map(targets.map((target) => [`${target.ref_type}:${target.ref_id}`, target.label]));
  return links.map((link) => {
    const label = byRef.get(`${link.ref_type}:${link.ref_id}`);
    if (label !== undefined) return { link, label };
    const state = targetLoadState?.[link.ref_type];
    if (state === "error") return { link, label: "unavailable (failed to load)" };
    if (state === "loading") return { link, label: "loading…" };
    return { link, label: "not found in this workspace" };
  });
}
