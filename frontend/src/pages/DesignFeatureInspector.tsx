import { useEffect, useRef, useState } from "react";
import { designTarget } from "../app/designTargets";
import NumericInput from "../components/ui/NumericInput";
import { getComponentFeatureHistory, putComponentFeatureHistory,
  type ComponentFeatureHistory, type DesignComponent, type FeatureKind, type FeatureSequence, type FeatureStep } from "../api/designProject";

/** Spec 235 slice 1: form editor for a component's `feature_sequence_v1`; the server compiles, builds and attaches. */
type Param = string | { $param: string };
type DraftFeature = Omit<FeatureStep, "params"> & { params: Record<string, Param>; placement?: [string, string, string, string]; pose?: string[] };
export type PlacementMarker = { origin: [number, number, number]; heading: number; mode: "translate" | "rotate"; onChange(origin: [number, number, number], heading: number): void };
export const headingToDirection = (heading: number): [number, number, number] => [Math.cos(heading * Math.PI / 180), Math.sin(heading * Math.PI / 180), 0];
export const directionToHeading = (direction: readonly number[]) => Math.atan2(direction[1], direction[0]) * 180 / Math.PI;
const placementOf = (feature: DraftFeature): [string, string, string, string] => feature.placement ?? [...(feature.frame?.origin ?? [0, 0, 0]).map(String), String(directionToHeading(feature.frame?.direction ?? [1, 0, 0]))] as [string, string, string, string];

const KINDS: { kind: FeatureKind; label: string; defaults: Record<string, number> }[] = [
  { kind: "tube_run", label: "Tube", defaults: { outer_d_mm: 20, wall_t_mm: 2, length_mm: 200 } },
  { kind: "bend", label: "Bend", defaults: { outer_d_mm: 20, wall_t_mm: 2, bend_radius_mm: 50, angle_deg: 90 } },
  { kind: "manifold", label: "Manifold", defaults: { outer_d_mm: 40, wall_t_mm: 2, length_mm: 400, branch_count: 3, branch_outer_d_mm: 10 } },
  { kind: "serpentine", label: "Serpentine", defaults: { outer_d_mm: 20, wall_t_mm: 2, segment_length_mm: 200, segment_count: 3, bend_radius_mm: 50 } }
];
const LABELS: Record<string, string> = {
  outer_d_mm: "Outer Ø", wall_t_mm: "Wall", length_mm: "Length", bend_radius_mm: "Bend radius", angle_deg: "Angle",
  branch_count: "Branches", branch_outer_d_mm: "Branch Ø", segment_length_mm: "Run length", segment_count: "Runs"
};
const COUNTS: Record<string, [number, number]> = { branch_count: [1, 12], segment_count: [1, 64] };
// Ranges and relations mirror the 234 compiler refusals (finite, positive, wall below the outer radius, ...).
const RANGES: Record<string, [number, number]> = {
  outer_d_mm: [2, 1000], wall_t_mm: [0.5, 100], length_mm: [1, 5000], branch_outer_d_mm: [2, 1000],
  segment_length_mm: [1, 5000], bend_radius_mm: [1, 5000], angle_deg: [0, 180]
};
// Spec 508: filled bodies. Ranges mirror `_validate_draft_body`, the server's only validator for them.
const SHAPES: Record<string, Record<string, number>> = {
  box: { size_x: 100, size_y: 100, size_z: 100 }, cylinder: { diameter: 50, length: 200 }, sphere: { diameter: 50 }
};
const BODY_LABELS: Record<string, string> = { size_x: "Size X", size_y: "Size Y", size_z: "Size Z", diameter: "Diameter", length: "Length" };
const BODY_MIN = 0.1;
const BODY_MAX = 100000;
const TEXT_PARAMS = new Set(["label", "shape"]);
const CREATORS = { user: "You", assistant: "Assistant" };
const POSE_LABELS = ["Position X (mm)", "Position Y (mm)", "Position Z (mm)", "Direction X", "Direction Y", "Direction Z"];
const poseOf = (feature: DraftFeature): string[] => feature.pose ?? [...(feature.frame?.origin ?? [0, 0, 0]), ...(feature.frame?.direction ?? [1, 0, 0])].map(String);
const bodyDefaults = (shape: string) => Object.fromEntries(Object.entries(SHAPES[shape]).map(([key, value]) => [key, String(value)]));
// A straight-through feature joins the previous outlet at its own port_a; manifolds are never auto-connected.
const CONNECTABLE = new Set<FeatureKind>(["tube_run", "bend", "serpentine"]);
const unitOf = (key: string) => (key === "angle_deg" ? "deg" : COUNTS[key] ? "" : "mm");

const toDraft = (sequence: FeatureSequence | null): DraftFeature[] => (sequence?.features ?? []).map((feature) => ({
  ...feature, params: Object.fromEntries(Object.entries(feature.params).map(([key, value]) => [key, typeof value === "number" ? String(value) : value]))
}));

function filledBodyProblem(feature: DraftFeature): string | null {
  const id = feature.feature_id;
  const { label, shape } = feature.params;
  // Python's `isprintable`: no control or separator characters other than the plain space.
  if (typeof label !== "string" || !label.trim() || [...label].length > 60 || /(?! )[\p{C}\p{Z}]/u.test(label)) return `${id}: Label must be 1 to 60 printable characters.`;
  if (typeof shape !== "string" || !SHAPES[shape]) return `${id}: Shape must be box, cylinder or sphere.`;
  for (const key of Object.keys(SHAPES[shape])) {
    const raw = feature.params[key];
    if (typeof raw === "object") continue;
    const value = raw === undefined || raw.trim() === "" ? NaN : Number(raw);
    if (!Number.isFinite(value)) return `${id}: ${BODY_LABELS[key]} must be a finite number.`;
    if (value < BODY_MIN || value > BODY_MAX) return `${id}: ${BODY_LABELS[key]} must be between ${BODY_MIN} and ${BODY_MAX} mm.`;
  }
  const pose = poseOf(feature);
  if (pose.some((value) => value.trim() === "" || !Number.isFinite(Number(value)))) return `${id}: position and direction must be finite numbers.`;
  if (pose.slice(3).every((value) => Number(value) === 0)) return `${id}: direction must not be zero.`;
  return null;
}

/** The chat draft mark leaves with the last body it came with (never one the user added). */
export function draftNoteAfterRemoval(note: string | null, removed: DraftFeature, rest: DraftFeature[]): string | null {
  const came = (feature: DraftFeature) => feature.kind === "filled_body" && feature.created_by !== "user";
  return (came(removed) && !rest.some(came)) || !rest.some((feature) => feature.kind === "filled_body") ? null : note;
}

/** With unapplied edits the history (parameters, status) stays the one the features on screen came from. */
export function pairedRead(current: ComponentFeatureHistory | null, next: ComponentFeatureHistory, dirty: boolean): ComponentFeatureHistory {
  if (!dirty || !current) return next;
  const from = current.persisted ? current.candidate_id : current.attached_candidate_id;
  return { ...current, stale_against_attached_candidate: next.attached_candidate_id !== from };
}

/** Why the draft cannot be sent, or null; `$param` references are resolved by the server, so they are skipped. */
export function featureDraftProblem(features: DraftFeature[]): string | null {
  if (!features.length) return "Add a feature first.";
  if (!features.some((feature) => feature.enabled)) return "At least one feature must be enabled.";
  for (const feature of features) {
    if (feature.kind === "filled_body") {
      const issue = filledBodyProblem(feature);
      if (issue) return issue;
      continue;
    }
    if (feature.placement?.some((value) => value.trim() === "" || !Number.isFinite(Number(value)))) return `${feature.feature_id}: placement must be a finite number.`;
    const values: Record<string, number> = {};
    for (const [key, raw] of Object.entries(feature.params)) {
      if (typeof raw !== "string") continue;
      const value = raw.trim() === "" ? NaN : Number(raw);
      const label = `${feature.feature_id}: ${LABELS[key] ?? key}`;
      if (!Number.isFinite(value)) return `${label} must be a finite number.`;
      if (!(value > 0)) return `${label} must be greater than 0.`;
      if (COUNTS[key]) {
        const [low, high] = COUNTS[key];
        if (!Number.isInteger(value) || value < low || value > high) return `${label} must be a whole number from ${low} to ${high}.`;
      } else if (RANGES[key] && (value > RANGES[key][1] || (key !== "angle_deg" && value < RANGES[key][0]))) {
        return `${label} must be between ${RANGES[key][0]} and ${RANGES[key][1]} ${unitOf(key)}.`;
      }
      values[key] = value;
    }
    const { outer_d_mm: outer, wall_t_mm: wall } = values;
    if (outer !== undefined && wall !== undefined && wall * 2 >= outer) return `${feature.feature_id}: Wall must be less than half the outer Ø.`;
    if ((feature.kind === "bend" || feature.kind === "serpentine") && values.bend_radius_mm !== undefined && outer !== undefined && values.bend_radius_mm < outer) return `${feature.feature_id}: Bend radius must be at least the outer Ø.`;
    if (feature.kind === "manifold" && values.branch_outer_d_mm !== undefined && outer !== undefined && values.branch_count !== undefined && values.length_mm !== undefined) {
      if (values.branch_outer_d_mm >= outer) return `${feature.feature_id}: Branch Ø must be less than the outer Ø.`;
      if (wall !== undefined && wall * 2 >= values.branch_outer_d_mm) return `${feature.feature_id}: Wall must be less than half the branch Ø.`;
      if (values.branch_outer_d_mm >= values.length_mm / (values.branch_count + 1)) return `${feature.feature_id}: Branches do not fit along the length.`;
    }
  }
  return null;
}

export const toSequence = (base: FeatureSequence | null, features: DraftFeature[], draftNote: string | null): FeatureSequence => ({
  schema_version: "feature_sequence_v1", parameters: base?.parameters ?? [], ...(draftNote ? { draft_note: draftNote } : {}),
  features: features.map(({ placement, pose, ...feature }) => ({ ...feature, ...(placement ? { frame: { origin: placement.slice(0, 3).map(Number) as [number, number, number], direction: Number(placement[3]) === directionToHeading(feature.frame?.direction ?? [1, 0, 0]) ? (feature.frame?.direction ?? [1, 0, 0]) : headingToDirection(Number(placement[3])) } } : {}), ...(pose ? { frame: { origin: pose.slice(0, 3).map(Number) as [number, number, number], direction: pose.slice(3).map(Number) as [number, number, number] } } : {}), params: Object.fromEntries(Object.entries(feature.params).map(([key, value]) => [key, typeof value === "string" && !TEXT_PARAMS.has(key) ? Number(value) : value])) }))
});

type Props = Readonly<{
  projectId: string; versionId: string; component: DesignComponent;
  /** Process draft revision for Process-linked components (sent as `expected_draft_revision`), else null. */
  draftRevision: string | null;
  disabled?: boolean;
  onApplied(): Promise<void>;
  onMarkerChange(marker: PlacementMarker | null): void;
}>;

function FilledBodyFields({ feature, sequence, locked, onChange }: Readonly<{
  feature: DraftFeature; sequence: FeatureSequence | null; locked: boolean;
  onChange(change: (feature: DraftFeature) => DraftFeature): void;
}>) {
  const id = feature.feature_id;
  const shape = String(feature.params.shape);
  const setParam = (key: string, value: string) => onChange((item) => ({ ...item, params: { ...item.params, [key]: value } }));
  // Dimensions both shapes share (a diameter) survive the change.
  const setShape = (next: string) => onChange((item) => ({ ...item, params: {
    label: item.params.label, shape: next,
    ...Object.fromEntries(Object.entries(bodyDefaults(next)).map(([key, value]) => [key, item.params[key] ?? value]))
  } }));
  return <>
    <dl className="design-project__fields">
      <div><dt><label htmlFor={`feature-${id}-label`}>Label</label></dt>
        <dd><input id={`feature-${id}-label`} type="text" value={String(feature.params.label)} disabled={locked} onChange={(event) => setParam("label", event.target.value)} /></dd></div>
      <div><dt><label htmlFor={`feature-${id}-shape`}>Shape</label></dt>
        <dd><select id={`feature-${id}-shape`} value={shape} disabled={locked} onChange={(event) => setShape(event.target.value)}>
          {Object.keys(SHAPES).map((item) => <option key={item} value={item}>{item}</option>)}
        </select></dd></div>
      {Object.keys(SHAPES[shape] ?? {}).map((key) => {
        const value = feature.params[key];
        return <div key={key}>
          <dt><label htmlFor={`feature-${id}-${key}`}>{BODY_LABELS[key]} (mm)</label></dt>
          <dd>{typeof value === "string"
            ? <NumericInput id={`feature-${id}-${key}`} value={value} disabled={locked} min={BODY_MIN} max={BODY_MAX} onValueChange={(text) => setParam(key, text)} />
            : <span id={`feature-${id}-${key}`} title="Parameter reference, preserved unchanged">
              {`= ${value.$param} (${sequence?.parameters.find((item) => item.name === value.$param)?.value ?? "?"})`}</span>}</dd>
        </div>;
      })}
      {POSE_LABELS.map((label, i) => <div key={label}>
        <dt><label htmlFor={`pose-${id}-${i}`}>{label}</label></dt>
        <dd><NumericInput id={`pose-${id}-${i}`} value={poseOf(feature)[i]} disabled={locked} onValueChange={(value) => onChange((item) => {
          const pose = [...poseOf(item)]; pose[i] = value; return { ...item, pose };
        })} /></dd>
      </div>)}
    </dl>
    <p className="design-feature-inspector__note">Position is the body centre. Direction is the cylinder axis and the box local x; box local z is global z projected perpendicular to it (global y when the direction is vertical).</p>
  </>;
}

export default function DesignFeatureInspector({ projectId, versionId, component, draftRevision, disabled, onApplied, onMarkerChange }: Props) {
  const [markerId, setMarkerId] = useState<string | null>(null);
  const [mode, setMode] = useState<"translate" | "rotate">("translate");
  const [read, setRead] = useState<ComponentFeatureHistory | null>(null);
  const [features, setFeatures] = useState<DraftFeature[]>([]);
  const [draftNote, setDraftNote] = useState<string | null>(null);
  const [dirty, setDirty] = useState(false);
  const [undoStack, setUndoStack] = useState<FeatureSequence[]>([]);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [refused, setRefused] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const dirtyRef = useRef(false);
  dirtyRef.current = dirty;
  const scope = `${projectId}:${versionId}:${component.id}`;
  const scopeRef = useRef(scope);
  const show = (sequence: FeatureSequence | null) => { setFeatures(toDraft(sequence)); setDraftNote(sequence?.draft_note ?? null); };

  // The session undo stack belongs to one component of one version.
  useEffect(() => {
    scopeRef.current = scope;
    setUndoStack([]); setRead(null); show(null); setDirty(false); setProblem(null); setRefused(null);
  }, [scope]);

  useEffect(() => {
    let live = true;
    setLoadError(null);
    void getComponentFeatureHistory(projectId, versionId, component.id).then((item) => {
      if (!live) return;
      setRead((current) => pairedRead(current, item, dirtyRef.current));
      if (!dirtyRef.current) show(item.sequence);
    }).catch((cause: unknown) => { if (live) setLoadError(cause instanceof Error ? cause.message : "Feature history is unavailable."); });
    return () => { live = false; };
  }, [scope, component.revision, component.geometry_candidate_id]);

  const edit = (next: DraftFeature[]) => { setFeatures(next); setDirty(true); setProblem(null); setRefused(null); };
  const add = (kind: FeatureKind) => {
    const entry = KINDS.find((item) => item.kind === kind)!;
    const taken = new Set(features.map((feature) => feature.feature_id));
    let n = 1;
    while (taken.has(`${kind}_${n}`)) n += 1;
    const previous = [...features].reverse().find((feature) => feature.enabled);
    const connect = previous && CONNECTABLE.has(previous.kind) && CONNECTABLE.has(kind);
    edit([...features, {
      feature_id: `${kind}_${n}`, enabled: true, kind,
      params: Object.fromEntries(Object.entries(entry.defaults).map(([key, value]) => [key, String(value)])),
      connect_to: connect ? { from_port: "port_a", to_feature_id: previous.feature_id, to_port: "port_b" } : null
    }]);
  };
  const addBody = () => {
    let n = 1;
    while (features.some((feature) => feature.feature_id === `body_${n}` || feature.params.label === `Body ${n}`)) n += 1;
    edit([...features, {
      feature_id: `body_${n}`, enabled: true, kind: "filled_body", created_by: "user",
      params: { label: `Body ${n}`, shape: "cylinder", ...bodyDefaults("cylinder") },
      frame: { origin: [0, 0, 0], direction: [1, 0, 0] }
    }]);
  };
  const remove = (id: string) => {
    const dependent = features.find((feature) => feature.connect_to?.to_feature_id === id);
    if (dependent) { setProblem(`${dependent.feature_id} connects to ${id}; remove ${dependent.feature_id} first.`); return; }
    const removed = features.find((feature) => feature.feature_id === id)!;
    const rest = features.filter((feature) => feature !== removed);
    setDraftNote(draftNoteAfterRemoval(draftNote, removed, rest));
    edit(rest);
  };
  // Functional update: the viewport handle keeps this callback across renders and must not revert other edits.
  const patch = (id: string, change: (feature: DraftFeature) => DraftFeature) => {
    setFeatures((current) => current.map((feature) => (feature.feature_id === id ? change(feature) : feature)));
    setDirty(true); setProblem(null); setRefused(null);
  };

  const send = async (sequence: FeatureSequence, undoing: boolean) => {
    setBusy(true); setProblem(null); setRefused(null);
    const previous = read?.sequence ?? null;
    try {
      const next = await putComponentFeatureHistory(projectId, versionId, component, sequence, draftRevision);
      if (scopeRef.current !== scope) return;
      setRead(next); show(next.sequence); setDirty(false);
      setUndoStack((stack) => (undoing ? stack.slice(0, -1) : previous ? [...stack, previous] : stack));
      await onApplied();
    } catch (cause) {
      if (scopeRef.current === scope) setRefused(cause instanceof Error ? cause.message : "Rebuild was refused.");
    } finally { setBusy(false); }
  };
  const rebuild = () => {
    const issue = featureDraftProblem(features);
    if (issue) { setProblem(issue); return; }
    void send(toSequence(read?.sequence ?? null, features, draftNote), false);
  };
  const undo = () => { const last = undoStack[undoStack.length - 1]; if (last) void send(last, true); };

  const markerFeature = features.find((item) => item.feature_id === markerId && !item.connect_to && item.kind !== "filled_body");
  const markerValues = markerFeature ? placementOf(markerFeature) : null;
  const markerKey = markerValues?.join(",");
  useEffect(() => {
    if (!markerFeature || !markerValues || markerValues.some((v) => v.trim() === "" || !Number.isFinite(Number(v)))) { onMarkerChange(null); return; }
    const values = markerValues.map(Number);
    onMarkerChange({ origin: values.slice(0, 3) as [number, number, number], heading: values[3], mode,
      onChange: (origin, heading) => patch(markerFeature.feature_id, (item) => ({ ...item, placement: [...origin, heading].map((n) => String(Math.round(n * 10) / 10)) as [string, string, string, string] })) });
    return () => onMarkerChange(null);
  }, [markerId, markerKey, mode, scope]);
  const locked = disabled || busy;
  return <section aria-label="Feature inspector" className="design-feature-inspector" {...designTarget("design.panel.feature-inspector")}>
    <h4>Features</h4>
    <p className="design-feature-inspector__lineage" role="status">
      {loadError ? loadError : !read ? "Loading feature history…"
        : read.persisted ? `Feature history revision ${read.revision}${read.stale_against_attached_candidate ? " · stale against the attached geometry" : " · matches the attached geometry"}`
        : read.stale_against_attached_candidate ? "The attached geometry changed after these edits began; rebuilding replaces it."
          : read.sequence ? "Not saved yet: started from the attached geometry (synthesized feature list)."
            : read.attached_candidate_id ? "The attached geometry has no editable feature list; rebuilding replaces it."
              : "No geometry yet. Add a feature, then rebuild."}
    </p>
    {!read?.persisted && read?.sequence?.features[0]?.kind === "filled_body" ? <p className="design-feature-inspector__note">Listed from the attached geometry with literal values: disabled bodies and parameter links of an earlier sequence do not come back. Rebuild geometry replaces the whole earlier tube or bend history on this component, if it has one.</p> : null}
    {draftNote ? <p><span className="design-project__reduced-status design-project__reduced-status--obsolete">Draft</span> {draftNote}</p> : null}
    {features.length ? <ol className="design-feature-inspector__list">
      {features.map((feature, index) => <li key={feature.feature_id}>
        <div className="design-project__node-head">
          <strong>{KINDS.find((item) => item.kind === feature.kind)?.label ?? "Filled body"}</strong><code>{feature.feature_id}</code>
          {feature.created_by ? <span className="design-project__reduced-status">{CREATORS[feature.created_by]}</span> : null}
          <label><input type="checkbox" checked={feature.enabled} disabled={locked}
            onChange={(event) => patch(feature.feature_id, (item) => ({ ...item, enabled: event.target.checked }))} /> Enabled</label>
          <button type="button" disabled={locked} aria-label={`Remove ${feature.feature_id}`} onClick={() => remove(feature.feature_id)}>Remove</button>
        </div>
        {feature.kind === "filled_body" ? <FilledBodyFields feature={feature} sequence={read?.sequence ?? null} locked={Boolean(locked)}
          onChange={(change) => patch(feature.feature_id, change)} /> : <>
        <dl className="design-project__fields">
          {Object.entries(feature.params).map(([key, value]) => <div key={key}>
            <dt><label htmlFor={`feature-${feature.feature_id}-${key}`}>{LABELS[key] ?? key}{unitOf(key) ? ` (${unitOf(key)})` : ""}</label></dt>
            <dd>{typeof value === "string"
              ? <NumericInput id={`feature-${feature.feature_id}-${key}`} value={value} disabled={locked} integer={Boolean(COUNTS[key])}
                  min={0} minExclusive onValueChange={(text) => patch(feature.feature_id, (item) => ({ ...item, params: { ...item.params, [key]: text } }))} />
              : <span id={`feature-${feature.feature_id}-${key}`} title="Parameter reference, preserved unchanged">
                {`= ${value.$param} (${read?.sequence?.parameters.find((item) => item.name === value.$param)?.value ?? "?"})`}</span>}</dd>
          </div>)}
        </dl>
        {index > 0 ? <label>Placement <select aria-label={`Placement ${feature.feature_id}`} value={feature.connect_to ? "connected" : "free"} disabled={locked} onChange={(event) => {
          if (event.target.value === "connected") {
            const previous = features.slice(0, index).reverse().find((item) => item.enabled);
            if (!previous || !CONNECTABLE.has(previous.kind)) { setProblem("No previous outlet is available."); return; }
            patch(feature.feature_id, ({ frame: _frame, placement: _placement, ...item }) => ({ ...item, connect_to: { from_port: "port_a", to_feature_id: previous.feature_id, to_port: "port_b" } }));
            setMarkerId(null);
          } else patch(feature.feature_id, (item) => ({ ...item, connect_to: null, frame: item.frame ?? { origin: [0, 0, 0], direction: [1, 0, 0] } }));
        }}><option value="connected">Connected to previous outlet</option><option value="free">Placed freely</option></select></label> : null}
        {!feature.connect_to ? <>
          <dl className="design-project__fields">{["Position X (mm)", "Position Y (mm)", "Position Z (mm)", "Heading (deg)"].map((label, i) => <div key={label}><dt><label htmlFor={`placement-${feature.feature_id}-${i}`}>{label}</label></dt><dd><NumericInput id={`placement-${feature.feature_id}-${i}`} value={placementOf(feature)[i]} disabled={locked} onValueChange={(value) => patch(feature.feature_id, (item) => { const placement = [...placementOf(item)] as [string, string, string, string]; placement[i] = value; return { ...item, placement }; })} /></dd></div>)}</dl>
          {feature.frame?.direction[2] ? <p className="design-feature-inspector__note">Only the plan heading is used; the tilted direction is preserved until you edit the heading.</p> : null}
          <label><input type="checkbox" checked={markerId === feature.feature_id} disabled={locked} onChange={(event) => setMarkerId(event.target.checked ? feature.feature_id : null)} /> Place in viewport</label>
          {markerId === feature.feature_id ? <label>Handle mode <select value={mode} onChange={(event) => setMode(event.target.value as "translate" | "rotate")}><option value="translate">Move</option><option value="rotate">Rotate</option></select></label> : null}
        </> : null}
        </>}
      </li>)}
    </ol> : null}
    <div className="design-feature-inspector__actions" role="group" aria-label="Add feature">
      {KINDS.map((item) => <button key={item.kind} type="button" disabled={locked} onClick={() => add(item.kind)}>Add {item.label.toLowerCase()}</button>)}
      <button type="button" disabled={locked} onClick={addBody}>Add filled body</button>
    </div>
    {problem ? <p role="alert" className="design-project__error">{problem}</p> : null}
    {refused ? <p role="alert" className="design-project__error">Not applied: {refused} The previous geometry is still attached.</p> : null}
    {dirty && !refused ? <p role="status">Edits not applied yet.</p> : null}
    <div className="design-feature-inspector__actions">
      <button type="button" disabled={locked || !features.length || (!dirty && !refused && read?.persisted && !read.stale_against_attached_candidate)} onClick={rebuild}>Rebuild geometry</button>
      <button type="button" disabled={locked || !undoStack.length} onClick={undo}>Undo</button>
    </div>
  </section>;
}
