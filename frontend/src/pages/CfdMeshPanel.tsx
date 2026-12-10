import { useCallback, useEffect, useState, type ReactNode } from "react";
import {
  getComponentCfdRunEvents, getComponentMeshFaces, getComponentMeshSchema, getComponentMeshSetup, listComponentCfdRuns,
  listComponentMeshRuns, setComponentMeshSetup, startComponentMeshRun, stopComponentCfdRun,
  type CfdRun, type DesignComponent, type MeshFaces, type MeshRole, type MeshRun, type MeshSchema, type MeshSetup,
} from "../api/designProject";
import { Empty } from "../components/design/DesignStatus";
import { readableProse, runLabel } from "../components/design/designText";
import {
  draftFrom, MESH_ROLES, refusalText, ROLE_LABELS, rolesFor, setupPayload, STALE_REASON_TEXT, swapParts, valueText,
  type DraftValue, type MeshDraft,
} from "./cfdMeshSetup";

type Props = { projectId: string; versionId: string; component: DesignComponent; onChanged?: () => Promise<void> | void };

const errorText = (cause: unknown, fallback: string) => cause instanceof Error ? cause.message : fallback;
const ACTIVE = new Set(["queued", "running", "stopping"]);
// The inspector breaks words anywhere so controls fit; wide tables keep whole words and scroll sideways instead.
const TABLE_SCROLL = { overflowX: "auto", overflowWrap: "normal" } as const;

/** One row per native value: what the user typed (empty = default), its default, unit, domain and source. */
function ValueRows({ label, fields, draft, onChange, extra }: {
  label: string; fields: Record<string, { default: unknown; unit: string; domain?: string; dictionary?: string; minimum?: number | null; maximum?: number | null }>;
  draft: Record<string, DraftValue>; onChange: (name: string, text: string) => void; extra?: (name: string) => ReactNode;
}) {
  return <div style={TABLE_SCROLL}><table className="design-project__table" aria-label={label}>
    <thead><tr><th>Setting</th><th>Value</th><th>Default</th><th>Unit</th><th>Allowed</th><th>Source</th>{extra ? <th>Host ceiling</th> : null}</tr></thead>
    <tbody>{Object.entries(fields).map(([name, field]) => <tr key={name}>
      <td title={field.dictionary}>{name}</td>
      <td><input aria-label={`${label}: ${name}`} value={draft[name]?.text ?? ""} placeholder={valueText(field.default) || "none"}
        onChange={(event) => onChange(name, event.target.value)} /></td>
      <td>{valueText(field.default) || <Empty />}</td>
      <td>{field.unit}</td>
      <td>{field.domain ?? [field.minimum, field.maximum].map((v) => v ?? "–").join(" to ")}</td>
      <td>{draft[name]?.source ?? "default"}</td>
      {extra ? <td>{extra(name)}</td> : null}
    </tr>)}</tbody>
  </table></div>;
}

/** Spec 478: map the attached geometry's faces, edit every native mesh setting with its source, save, run and read mesh runs. */
export default function CfdMeshPanel({ projectId, versionId, component, onChanged }: Props) {
  const componentId = component.id;
  const [runs, setRuns] = useState<CfdRun[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [faces, setFaces] = useState<MeshFaces | null>(null);
  const [schema, setSchema] = useState<MeshSchema | null>(null);
  const [saved, setSaved] = useState<MeshSetup | null>(null);
  const [draft, setDraft] = useState<MeshDraft | null>(null);
  const [setupError, setSetupError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [meshRuns, setMeshRuns] = useState<MeshRun[]>([]);
  const [runError, setRunError] = useState<string | null>(null);
  const [logs, setLogs] = useState<{ runId: string; lines: string[] } | null>(null);

  useEffect(() => {
    let active = true;
    setRuns(null); setError(null);
    listComponentCfdRuns(projectId, versionId, componentId)
      .then((items) => { if (active) setRuns(items); })
      .catch((cause: unknown) => { if (active) setError(errorText(cause, "Mesh evidence is unavailable.")); });
    return () => { active = false; };
  }, [projectId, versionId, componentId]);

  useEffect(() => {
    let active = true;
    setFaces(null); setSchema(null); setSaved(null); setDraft(null); setSetupError(null); setSaveError(null);
    Promise.all([getComponentMeshFaces(projectId, versionId, componentId), getComponentMeshSchema(projectId, versionId, componentId),
      getComponentMeshSetup(projectId, versionId, componentId)])
      .then(([faceList, fields, setup]) => {
        if (!active) return;
        setFaces(faceList); setSchema(fields); setSaved(setup); setDraft(draftFrom(faceList, fields, setup));
      })
      .catch((cause: unknown) => { if (active) setSetupError(errorText(cause, "The geometry cannot be mapped for meshing.")); });
    return () => { active = false; };
  }, [projectId, versionId, componentId]);

  const loadMeshRuns = useCallback(() => listComponentMeshRuns(projectId, versionId, componentId)
    .then(setMeshRuns).catch((cause: unknown) => setRunError(errorText(cause, "Mesh runs are unavailable."))), [projectId, versionId, componentId]);
  useEffect(() => { setMeshRuns([]); setRunError(null); void loadMeshRuns(); }, [loadMeshRuns]);
  const live = meshRuns.some((run) => ACTIVE.has(run.state));
  useEffect(() => {
    if (!live) return;
    const timer = window.setInterval(() => { void loadMeshRuns(); }, 2000);
    return () => window.clearInterval(timer);
  }, [live, loadMeshRuns]);

  const edit = (part: "settings" | "limits" | "bands") => (name: string, text: string) =>
    setDraft((current) => current && { ...current, [part]: { ...current[part], [name]: { text, source: text.trim() ? "user" : "default" } } });
  const setRole = (faceId: string, role: MeshRole) => setDraft((current) => current && { ...current, roles: { ...current.roles, [faceId]: role } });

  const save = async () => {
    if (!draft || !faces || !schema) return;
    setBusy(true); setSaveError(null);
    try {
      const result = await setComponentMeshSetup(projectId, versionId, component, setupPayload(draft, faces, schema));
      setSaved(result); setDraft(draftFrom(faces, schema, result));
      await onChanged?.();
      void loadMeshRuns();
    } catch (cause) {
      setSaveError(refusalText(cause, "The mesh setup was refused."));
    } finally { setBusy(false); }
  };
  const run = async () => {
    setRunError(null);
    try { await startComponentMeshRun(projectId, versionId, componentId); } catch (cause) { setRunError(errorText(cause, "The mesh run was refused.")); }
    void loadMeshRuns();
  };
  const stop = async (runId: string) => {
    try { await stopComponentCfdRun(projectId, versionId, componentId, runId); } catch (cause) { setRunError(errorText(cause, "The run could not be stopped.")); }
    void loadMeshRuns();
  };
  const showLogs = async (runId: string) => {
    try {
      // The route returns one page of events per read; follow the cursor until it is caught up so the whole log shows.
      const lines: string[] = [];
      for (let cursor = 0; ;) {
        const page = await getComponentCfdRunEvents(projectId, versionId, componentId, runId, cursor);
        if (!page.events.length) break;
        // Tool lines arrive with their own newline; the log joins lines itself.
        lines.push(...page.events.map((event) => event.kind === "log" ? `${event.stream}: ${event.line.replace(/\r?\n$/, "")}` : `iteration ${event.iteration}`));
        cursor = page.cursor;
      }
      setLogs({ runId, lines });
    } catch (cause) { setRunError(errorText(cause, "The run log is unavailable.")); }
  };

  const measured = (item: CfdRun) => item.measurement?.status === "measured" ? item.measurement : null;
  const ceilings = schema?.host_ceilings ?? {};
  return <div aria-label="CFD mesh evidence">
    <section aria-label="Mesh setup">
      <h3>Mesh setup</h3>
      {setupError ? <p role="status" className="design-project__error">{setupError}</p> : null}
      {saved?.stale ? <p role="alert" className="design-project__error">Saved setup is stale: {saved.stale_reason}. Map the faces again and save.</p> : null}
      {saved && !saved.stale ? <p>Saved {saved.updated_at} by {saved.source}.</p> : null}
      {draft && faces && schema ? <>
        <p>Enclosure: <strong>{draft.enclosureId}</strong> · Body: <strong>{draft.solidId}</strong>{" "}
          <button type="button" onClick={() => setDraft(swapParts(draft, faces))}>Swap enclosure and body</button></p>
        <fieldset><legend>Patch names</legend>
          {MESH_ROLES.map((role) => <label key={role}>{ROLE_LABELS[role]}{" "}
            <input aria-label={`${ROLE_LABELS[role]} patch name`} value={draft.names[role]}
              onChange={(event) => setDraft({ ...draft, names: { ...draft.names, [role]: event.target.value } })} /></label>)}
        </fieldset>
        <div style={TABLE_SCROLL}><table className="design-project__table" aria-label="Face roles">
          <thead><tr><th>Face</th><th>Part</th><th>Type</th><th>Area</th><th>Centre</th><th>Role</th></tr></thead>
          <tbody>{faces.solids.flatMap((solid) => solid.faces.map((face) => <tr key={face.id}>
            <td title={face.id}>{face.id.slice(0, 12)}</td><td>{solid.part_id}</td><td>{readableProse(face.type.replace(/^GeomType\./, ""))}</td>
            <td>{face.area.toPrecision(4)} {solid.units}²</td><td>{face.center.map((v) => v.toPrecision(4)).join(", ")} {solid.units}</td>
            <td><select aria-label={`Role of face ${face.id}`} value={draft.roles[face.id]} onChange={(event) => setRole(face.id, event.target.value as MeshRole)}>
              {rolesFor(solid.part_id, draft).map((role) => <option key={role} value={role}>{ROLE_LABELS[role]}</option>)}
            </select></td>
          </tr>))}</tbody>
        </table></div>
        <ValueRows label="Mesh settings" fields={schema.settings} draft={draft.settings} onChange={edit("settings")} />
        <ValueRows label="Run limits" fields={schema.limits} draft={draft.limits} onChange={edit("limits")}
          extra={(name) => name in ceilings ? valueText(ceilings[name]) : <Empty />} />
        {"unavailable" in ceilings ? <p role="status">Host ceilings unavailable: {String(ceilings.unavailable)}</p> : null}
        <ValueRows label="Mesh reading bands" fields={schema.bands} draft={draft.bands} onChange={edit("bands")} />
        <label>Inside point (locationInMesh, {schema.locationInMesh.unit}){" "}
          <input aria-label="Inside point" value={draft.location.text} placeholder="automatic"
            onChange={(event) => setDraft({ ...draft, location: { text: event.target.value, source: event.target.value.trim() ? "user" : "default" } })} />
        </label> <span>Source: {draft.location.source}</span>
        <p><button type="button" disabled={busy} onClick={() => { void save(); }}>Save mesh setup</button></p>
        {saveError ? <p role="alert" className="design-project__error">{saveError}</p> : null}
      </> : !setupError ? <p>Loading…</p> : null}
    </section>
    <section aria-label="Mesh runs">
      <h3>Mesh runs</h3>
      <p><button type="button" disabled={!saved || saved.stale || live} onClick={() => { void run(); }}>Run mesh</button></p>
      {runError ? <p role="alert" className="design-project__error">{runError}</p> : null}
      <div style={TABLE_SCROLL}><table className="design-project__table" aria-label="Mesh runs of the saved setup">
        <thead><tr><th>Run</th><th>State</th><th>Current</th><th>Cells</th><th>Reasons</th><th /></tr></thead>
        <tbody>{!meshRuns.length ? <tr><td colSpan={6}><Empty /></td></tr> : meshRuns.map((item) => <tr key={item.run_id} title={item.run_id}>
          <td>{item.queued_at}</td>
          <td>{readableProse(item.state)}{item.refused_at ? ` (at ${item.refused_at})` : ""}</td>
          <td>{item.stale ? `Stale: ${item.stale_reasons.map((reason) => STALE_REASON_TEXT[reason] ?? reason).join("; ")}` : "Current"}</td>
          <td>{item.mesh?.cells ?? <Empty />}</td>
          <td>{[item.message, ...(item.mesh?.reasons ?? [])].filter(Boolean).join("; ") || <Empty />}</td>
          <td>{ACTIVE.has(item.state) ? <button type="button" onClick={() => { void stop(item.run_id); }}>Stop</button> : null}
            <button type="button" onClick={() => { void showLogs(item.run_id); }}>Logs</button></td>
        </tr>)}</tbody>
      </table></div>
      {logs ? <details open aria-label="Mesh run log"><summary>Log of {logs.runId.slice(0, 8)}</summary>
        <pre>{logs.lines.length ? logs.lines.join("\n") : "No log lines."}</pre></details> : null}
    </section>
    {error ? <p role="alert" className="design-project__error">{error}</p> : null}
    <table className="design-project__table" aria-label="Mesh per CFD run" title="Each CFD run builds and checks its own tube mesh">
      <thead><tr><th>Run</th><th>Mesh</th><th>Level</th><th>Cells</th></tr></thead>
      <tbody>{runs === null && !error ? <tr><td colSpan={4}>Loading…</td></tr>
        : !runs?.length ? <tr><td><Empty /></td><td><Empty /></td><td><Empty /></td><td><Empty /></td></tr>
        : runs.map((item) => <tr key={item.run_id} title={item.run_id}>
          <td>{runLabel(item)}</td>
          <td title={item.mesh_reason ?? undefined}>{item.mesh_status ? readableProse(item.mesh_status) : <Empty />}</td>
          <td>{measured(item)?.mesh_level ?? <Empty />}</td>
          <td>{measured(item)?.cells ?? <Empty />}</td>
        </tr>)}</tbody>
    </table>
  </div>;
}
