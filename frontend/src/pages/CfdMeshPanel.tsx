import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  getComponentCfdRunEvents, getComponentMeshFaces, getComponentMeshRun, getComponentMeshSchema, getComponentMeshSetup,
  listComponentCfdRuns, listComponentMeshRuns, setComponentMeshSetup, startComponentMeshRun, stopComponentCfdRun,
  type CfdRun, type DesignComponent, type MeshFaces, type MeshRole, type MeshRun, type MeshRunDetail, type MeshSchema,
  type MeshSetup, type Sourced,
} from "../api/designProject";
import { listenForJarvisChange } from "../app/workspaceActionSurface";
import { Empty } from "../components/design/DesignStatus";
import { readableProse, runLabel } from "../components/design/designText";
import {
  draftDiffers, draftFrom, draftProblems, faceLabel, activeRoles, flatRows, logNotice, MESH_ROLES, NO_INTERNAL_BODY_LABEL, readEvents, refusalOf, ROLE_LABELS,
  rolesFor, runBlocked, setupPayload, STALE_REASON_TEXT, swapParts, valueText, type DraftValue, type MeshDraft, type Refusal,
} from "./cfdMeshSetup";
import { shortDigest } from "./studyTemplateForm";

type Props = { projectId: string; versionId: string; component: DesignComponent; onChanged?: () => Promise<void> | void };

const errorText = (cause: unknown, fallback: string) => refusalOf(cause, fallback).text;
const ACTIVE = new Set(["queued", "running", "stopping"]);
// The inspector breaks words anywhere so controls fit; wide tables keep whole words and scroll sideways instead.
const TABLE_SCROLL = { overflowX: "auto", overflowWrap: "normal" } as const;
const RELOAD_CODES = new Set(["revision_changed", "source_mismatch"]);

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

/** Flattened evidence as a definition list; an empty record says so. */
function Fields({ label, value }: { label: string; value: unknown }) {
  const rows = flatRows(value);
  return <dl className="design-project__fields" aria-label={label}>
    {rows.length ? rows.map(([key, text]) => <div key={key}><dt>{key}</dt><dd>{text}</dd></div>) : <div><dt>{label}</dt><dd><Empty /></dd></div>}
  </dl>;
}

/** Values with the source each came from; a value not listed was the default. */
function SourcedTable({ label, part }: { label: string; part: Sourced | undefined }) {
  const names = Object.keys(part?.values ?? {});
  return <table className="design-project__table" aria-label={label}>
    <thead><tr><th>Setting</th><th>Value</th><th>Source</th></tr></thead>
    <tbody>{!names.length ? <tr><td colSpan={3}>All defaults</td></tr> : names.map((name) => <tr key={name}>
      <td>{name}</td><td>{valueText(part?.values[name]) || <Empty />}</td><td>{part?.sources[name] ?? "default"}</td>
    </tr>)}</tbody>
  </table>;
}

/** Spec 478: the exact setup a mesh run used and what its tools produced, checked and skipped. */
function MeshRunEvidence({ run }: { run: MeshRunDetail }) {
  const { mesh, setup } = run;
  const list = (items: string[] | undefined) => items?.length ? items.join("; ") : <Empty />;
  return <details open aria-label="Mesh run evidence">
    <summary>Evidence of run {run.run_id.slice(0, 8)} · {readableProse(run.state)}{mesh ? ` · ${readableProse(mesh.status)}` : ""}</summary>
    <p className="draft-hint" title={`${run.setup_digest} ${run.candidate_digest}`}>
      Setup {shortDigest(run.setup_digest)} · geometry {shortDigest(run.candidate_digest)} · setup saved by {run.source}
      {run.stale ? ` · stale: ${run.stale_reasons.map((reason) => STALE_REASON_TEXT[reason] ?? reason).join("; ")}` : ""}</p>
    {setup ? <>
      <h4>Setup this run used</h4>
      <dl className="design-project__fields" aria-label="Patches this run used">{MESH_ROLES.map((role) => { const patch = setup.mapping[role]; return <div key={role}>
        <dt>{ROLE_LABELS[role]}</dt><dd>{patch ? `${patch.name} · ${patch.faces.map(faceLabel).join(", ")}` : `not applicable: ${NO_INTERNAL_BODY_LABEL.toLowerCase()}`}</dd></div>; })}</dl>
    </> : <p role="status">The setup this run used cannot be read.</p>}
    <h4>Settings {mesh?.settings ? "admitted for this run" : "as saved for this run"}</h4>
    <SourcedTable label="Settings this run used" part={mesh?.settings ?? setup?.settings} />
    <p>Disabled checks: {list(mesh?.settings?.disabled_checks ?? setup?.settings.disabled_checks)}</p>
    <h4>Run limits</h4>
    <SourcedTable label="Limits this run used" part={mesh?.limits ?? setup?.limits} />
    {mesh?.limits?.ceilings ? <Fields label="Host ceilings at launch" value={mesh.limits.ceilings} /> : null}
    <p>Limit warnings: {list(mesh?.limits?.warnings ?? setup?.limits.warnings)} · Limit reached: {mesh?.limit ? flatRows(mesh.limit).map(([key, text]) => `${key} ${text}`).join(", ") : "none"}</p>
    <h4>Mesh reading bands</h4>
    <SourcedTable label="Bands this run used" part={setup?.bands} />
    <h4>Inside point</h4>
    {mesh?.location ? <Fields label="Inside point this run used" value={mesh.location} />
      : <p>{setup?.location.point ? `${valueText(setup.location.point)} m (${setup.location.source})` : "Automatic; no point has been chosen for this run."}</p>}
    {mesh ? <>
      <h4>Checks</h4>
      <p>Failed checks: {list(mesh.failed_checks)}</p>
      <p>Flagged, not refused: {list(mesh.flagged_checks)}</p>
      <Fields label="Coverage" value={mesh.coverage} />
      <h4>Patch faces</h4>
      <Fields label="Patch faces" value={mesh.patch_faces} />
      <details><summary>Tool versions and runs · {mesh.tool_runs?.length ?? 0} tool runs</summary>
        <Fields label="Tool versions" value={mesh.tool_versions} />
        <Fields label="Tool runs" value={mesh.tool_runs} />
      </details>
      <details><summary>Generated files · {Object.keys(mesh.files ?? {}).length}</summary>
        <dl className="design-project__fields" aria-label="Generated files">{Object.entries(mesh.files ?? {}).map(([path, sha]) =>
          <div key={path}><dt>{path}</dt><dd title={sha}>{shortDigest(sha)}</dd></div>)}</dl>
      </details>
    </> : <p role="status">{ACTIVE.has(run.state) ? "The mesh record appears when the run ends." : "No mesh record: the run ended before its tools ran."}</p>}
  </details>;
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
  const [saveError, setSaveError] = useState<Refusal | null>(null);
  const [reloadError, setReloadError] = useState<string | null>(null);
  const [reloads, setReloads] = useState(0);
  const [busy, setBusy] = useState(false);
  const [meshRuns, setMeshRuns] = useState<MeshRun[]>([]);
  const [listError, setListError] = useState<string | null>(null);
  const [runError, setRunError] = useState<string | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [runDetail, setRunDetail] = useState<MeshRunDetail | null>(null);
  const [logs, setLogs] = useState<{ runId: string; lines: string[]; complete: boolean } | null>(null);
  // Late responses: the panel is keyed per component, so an unmounted panel and an older list poll are both ignored.
  const alive = useRef(true);
  const listRequest = useRef(0);
  const logCursor = useRef<{ runId: string; cursor: number } | null>(null);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);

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
    setFaces(null); setSchema(null); setSaved(null); setDraft(null); setSetupError(null);
    Promise.all([getComponentMeshFaces(projectId, versionId, componentId), getComponentMeshSchema(projectId, versionId, componentId),
      getComponentMeshSetup(projectId, versionId, componentId)])
      .then(([faceList, fields, setup]) => {
        if (!active) return;
        setFaces(faceList); setSchema(fields); setSaved(setup); setDraft(draftFrom(faceList, fields, setup));
      })
      .catch((cause: unknown) => { if (active) setSetupError(errorText(cause, "The geometry cannot be mapped for meshing.")); });
    return () => { active = false; };
  }, [projectId, versionId, componentId, reloads]);

  const loadMeshRuns = useCallback(() => {
    const request = ++listRequest.current;
    return listComponentMeshRuns(projectId, versionId, componentId)
      .then((items) => { if (alive.current && request === listRequest.current) { setMeshRuns(items); setListError(null); } })
      .catch((cause: unknown) => { if (alive.current && request === listRequest.current) setListError(errorText(cause, "Mesh runs are unavailable.")); });
  }, [projectId, versionId, componentId]);
  useEffect(() => { void loadMeshRuns(); }, [loadMeshRuns]);
  const live = meshRuns.some((run) => ACTIVE.has(run.state));
  useEffect(() => {
    if (!live) return;
    const timer = window.setInterval(() => { void loadMeshRuns(); }, 2000);
    return () => window.clearInterval(timer);
  }, [live, loadMeshRuns]);

  // The selected run's record and pinned setup, read again whenever the list reports a new state for it.
  const selectedState = meshRuns.find((item) => item.run_id === selectedRunId)?.state;
  useEffect(() => {
    if (!selectedRunId) return;
    let active = true;
    getComponentMeshRun(projectId, versionId, componentId, selectedRunId)
      .then((detail) => { if (active) setRunDetail(detail); })
      .catch((cause: unknown) => { if (active) setRunError(errorText(cause, "The run evidence is unavailable.")); });
    return () => { active = false; };
  }, [projectId, versionId, componentId, selectedRunId, selectedState]);

  const readLog = useCallback(async (runId: string, fresh: boolean) => {
    const from = fresh || logCursor.current?.runId !== runId ? 0 : logCursor.current.cursor;
    logCursor.current = { runId, cursor: from };
    try {
      const page = await readEvents((cursor) => getComponentCfdRunEvents(projectId, versionId, componentId, runId, cursor), from);
      if (!alive.current || logCursor.current?.runId !== runId || logCursor.current.cursor !== from) return;
      logCursor.current = { runId, cursor: page.cursor };
      setLogs((current) => ({ runId, complete: page.complete,
        lines: [...(from && current?.runId === runId ? current.lines : []), ...page.lines] }));
    } catch (cause) { if (alive.current) setRunError(errorText(cause, "The run log is unavailable.")); }
  }, [projectId, versionId, componentId]);
  const logRunId = logs?.runId;
  const logRun = meshRuns.find((item) => item.run_id === logRunId);
  const logLive = !!logRun && ACTIVE.has(logRun.state);
  const logWasLive = useRef(false);
  useEffect(() => {
    if (!logRunId) return;
    if (!logLive) {
      if (logWasLive.current) void readLog(logRunId, false);  // the lines written as the run ended
      logWasLive.current = false;
      return;
    }
    logWasLive.current = true;
    const timer = window.setInterval(() => { void readLog(logRunId, false); }, 2000);
    return () => window.clearInterval(timer);
  }, [logRunId, logLive, readLog]);

  const edit = (part: "settings" | "limits" | "bands") => (name: string, text: string) =>
    setDraft((current) => current && { ...current, [part]: { ...current[part], [name]: { text, source: text.trim() ? "user" : "default" } } });
  const setRole = (faceId: string, role: MeshRole) => setDraft((current) => current && { ...current, roles: { ...current.roles, [faceId]: role } });

  const savedDraft = useMemo(() => faces && schema ? draftFrom(faces, schema, saved) : null, [faces, schema, saved]);
  const dirty = !!(saved && draft && savedDraft && faces && schema && draftDiffers(draft, savedDraft, faces, schema));
  // Jarvis saved another mesh setup: it is shown at once, unless something here is still to be saved.
  const onJarvisChange = useRef<() => Promise<void>>(async () => undefined);
  onJarvisChange.current = async () => {
    if (!faces || !schema) return;
    const next = await getComponentMeshSetup(projectId, versionId, componentId);
    if (!alive.current || JSON.stringify(next) === JSON.stringify(saved)) return;
    if (draft && savedDraft && draftDiffers(draft, savedDraft, faces, schema))
      setSaveError({ ...refusalOf(null, "Jarvis changed this mesh setup while something here is still to be saved."), code: "revision_changed" });
    else { setSaved(next); setDraft(draftFrom(faces, schema, next)); }
  };
  useEffect(() => listenForJarvisChange(() => { void onJarvisChange.current().catch(() => undefined); }), []);
  const problems = draft ? draftProblems(draft) : [];
  const invalidRoles = new Set([...problems.map((item) => item.role), ...(saveError?.roles ?? [])]);
  const refusedFaces = new Set(saveError?.faces ?? []);
  const blocked = runBlocked(saved, dirty, live);

  const save = async () => {
    if (!draft || !faces || !schema || problems.length) return;
    setBusy(true); setSaveError(null); setReloadError(null);
    let result: MeshSetup;
    try {
      result = await setComponentMeshSetup(projectId, versionId, component, setupPayload(draft, faces, schema));
    } catch (cause) {
      if (alive.current) { setSaveError(refusalOf(cause, "The mesh setup was refused.")); setBusy(false); }
      return;
    }
    if (!alive.current) return;
    setSaved(result); setDraft(draftFrom(faces, schema, result)); setBusy(false);
    void loadMeshRuns();
    try { await onChanged?.(); } catch (cause) {
      if (alive.current) setReloadError(`The setup was saved, but the page could not reload: ${errorText(cause, "reload failed")}`);
    }
  };
  const reload = async () => {
    setSaveError(null); setReloadError(null);
    try { await onChanged?.(); } catch (cause) { if (alive.current) setReloadError(errorText(cause, "The component could not be reloaded.")); }
    if (alive.current) setReloads((count) => count + 1);
  };
  const run = async () => {
    setRunError(null);
    try { await startComponentMeshRun(projectId, versionId, componentId); } catch (cause) { if (alive.current) setRunError(errorText(cause, "The mesh run was refused.")); }
    void loadMeshRuns();
  };
  const stop = async (runId: string) => {
    setRunError(null);
    try { await stopComponentCfdRun(projectId, versionId, componentId, runId); } catch (cause) { if (alive.current) setRunError(errorText(cause, "The run could not be stopped.")); }
    void loadMeshRuns();
  };
  const showLogs = (runId: string) => { setRunError(null); setLogs(null); void readLog(runId, true); };

  const measured = (item: CfdRun) => item.measurement?.status === "measured" ? item.measurement : null;
  const ceilings = schema?.host_ceilings ?? {};
  const notice = logNotice(logRun);
  return <div aria-label="CFD mesh evidence">
    <section aria-label="Mesh setup">
      <h3>Mesh setup</h3>
      {setupError ? <p role="status" className="design-project__error">{setupError}</p> : null}
      {saved?.stale ? <p role="alert" className="design-project__error">Saved setup is stale: {saved.stale_reason}. Map the faces again and save.</p> : null}
      {saved && !saved.stale ? <p>Saved {saved.updated_at} by {saved.source}.{dirty ? <strong> Unsaved changes.</strong> : null}</p> : null}
      {draft && faces && schema ? <>
        {draft.solidId === null
          ? <p>Enclosure: <strong>{draft.enclosureId}</strong> · <strong>{NO_INTERNAL_BODY_LABEL}</strong>: the fluid is the enclosure interior, so only inlet, outlet and enclosure wall are mapped.</p>
          : <p>Enclosure: <strong>{draft.enclosureId}</strong> · Body: <strong>{draft.solidId}</strong>{" "}
            <button type="button" onClick={() => setDraft(swapParts(draft, faces))}>Swap enclosure and body</button></p>}
        <p className="draft-hint">Units: {faces.solids.map((solid) => `${solid.part_id} ${solid.units} (${solid.units_provenance ?? "provenance not reported"})`).join(" · ")}</p>
        <fieldset><legend>Patch names</legend>
          {activeRoles(draft).map((role) => <label key={role}>{ROLE_LABELS[role]}{" "}
            <input aria-label={`${ROLE_LABELS[role]} patch name`} value={draft.names[role]} aria-invalid={invalidRoles.has(role) || undefined}
              onChange={(event) => setDraft({ ...draft, names: { ...draft.names, [role]: event.target.value } })} /></label>)}
        </fieldset>
        <div style={TABLE_SCROLL}><table className="design-project__table" aria-label="Face roles">
          <thead><tr><th>Face</th><th>Part</th><th>Type</th><th>Area</th><th>Centre</th><th>Role</th></tr></thead>
          <tbody>{faces.solids.flatMap((solid) => solid.faces.map((face) => <tr key={face.id}
            className={refusedFaces.has(face.id) ? "is-refused" : undefined} aria-invalid={refusedFaces.has(face.id) || undefined}>
            <td title={face.id}>{faceLabel(face.id)}</td><td>{solid.part_id}</td><td>{readableProse(face.type.replace(/^GeomType\./, ""))}</td>
            <td>{face.area.toPrecision(4)} {solid.units}²</td><td>{face.center.map((v) => v.toPrecision(4)).join(", ")} {solid.units}</td>
            <td><select aria-label={`Role of face ${face.id}`} value={draft.roles[face.id]} onChange={(event) => setRole(face.id, event.target.value as MeshRole)}>
              {rolesFor(solid.part_id, draft).map((role) => <option key={role} value={role}>{ROLE_LABELS[role]}</option>)}
            </select></td>
          </tr>))}</tbody>
        </table></div>
        <ValueRows label="Mesh settings" fields={schema.settings} draft={draft.settings} onChange={edit("settings")} />
        <ValueRows label="Run limits" fields={schema.limits} draft={draft.limits} onChange={edit("limits")}
          extra={(name) => name in ceilings ? valueText(ceilings[name]) : <Empty />} />
        {"unavailable" in ceilings ? <p role="status">Host ceilings unavailable: {String(ceilings.unavailable)}</p>
          : <p className="draft-hint">Host ceilings read {valueText(ceilings.read_at) || "at an unknown time"}; memory from {valueText(ceilings.memory_source) || "unknown"}, disk from {valueText(ceilings.disk_source) || "unknown"}.</p>}
        <ValueRows label="Mesh reading bands" fields={schema.bands} draft={draft.bands} onChange={edit("bands")} />
        <label>Inside point (locationInMesh, {schema.locationInMesh.unit}){" "}
          <input aria-label="Inside point" value={draft.location.text} placeholder="automatic"
            onChange={(event) => setDraft({ ...draft, location: { text: event.target.value, source: event.target.value.trim() ? "user" : "default" } })} />
        </label> <span>Source: {draft.location.source}</span>
        {problems.map((item) => <p key={item.text} role="status" className="design-project__error">{item.text}</p>)}
        <p><button type="button" disabled={busy || problems.length > 0} onClick={() => { void save(); }}>Save mesh setup</button></p>
        {saveError ? <p role="alert" className="design-project__error">{saveError.text}
          {saveError.code && RELOAD_CODES.has(saveError.code) ? <> <button type="button" onClick={() => { void reload(); }}>Reload</button> (unsaved edits are discarded)</> : null}</p> : null}
        {reloadError ? <p role="alert" className="design-project__error">{reloadError}</p> : null}
        {saved ? <details aria-label="Saved setup admission"><summary>What the saved setup admits</summary>
          <p>Disabled checks: {saved.settings.disabled_checks?.length ? saved.settings.disabled_checks.join("; ") : <Empty />}</p>
          <p>Limit warnings: {saved.limits.warnings?.length ? saved.limits.warnings.join("; ") : <Empty />}</p>
          <p>Inside point: {saved.location.point ? `${valueText(saved.location.point)} m (${saved.location.source})` : "automatic, chosen when the mesh runs"}</p>
          {saved.region ? <Fields label="Fluid region" value={saved.region} /> : null}
          {saved.effective ? <><p className="draft-hint">Effective values the server admitted on this save:</p>
            <Fields label="Effective values" value={saved.effective} /></> : null}
        </details> : null}
      </> : !setupError ? <p>Loading…</p> : null}
    </section>
    <section aria-label="Mesh runs">
      <h3>Mesh runs</h3>
      <p><button type="button" disabled={!!blocked} title={blocked ?? undefined} onClick={() => { void run(); }}>Run mesh</button>
        {blocked ? <span role="status"> {blocked}</span> : null}</p>
      {runError ? <p role="alert" className="design-project__error">{runError}</p> : null}
      {listError ? <p role="alert" className="design-project__error">{listError}</p> : null}
      <div style={TABLE_SCROLL}><table className="design-project__table" aria-label="Mesh runs of the saved setup">
        <thead><tr><th>Run</th><th>State</th><th>Current</th><th>Cells</th><th>Reasons</th><th /></tr></thead>
        <tbody>{!meshRuns.length ? <tr><td colSpan={6}><Empty /></td></tr> : meshRuns.map((item) => <tr key={item.run_id} title={item.run_id}>
          <td>{item.queued_at}</td>
          <td>{readableProse(item.state)}{item.refused_at ? ` (at ${item.refused_at})` : ""}</td>
          <td>{item.stale ? `Stale: ${item.stale_reasons.map((reason) => STALE_REASON_TEXT[reason] ?? reason).join("; ")}` : "Current"}</td>
          <td>{item.mesh?.cells ?? <Empty />}</td>
          <td>{[item.message, ...(item.mesh?.reasons ?? [])].filter(Boolean).join("; ") || <Empty />}</td>
          <td>{ACTIVE.has(item.state) ? <button type="button" onClick={() => { void stop(item.run_id); }}>Stop</button> : null}
            <button type="button" aria-pressed={selectedRunId === item.run_id} onClick={() => setSelectedRunId(item.run_id)}>Evidence</button>
            <button type="button" onClick={() => showLogs(item.run_id)}>Logs</button></td>
        </tr>)}</tbody>
      </table></div>
      {runDetail && runDetail.run_id === selectedRunId ? <MeshRunEvidence run={runDetail} /> : null}
      {logs ? <details open aria-label="Mesh run log"><summary>Log of {logs.runId.slice(0, 8)}{logLive ? " · refreshing while the run is active" : ""}</summary>
        {notice ? <p role="status">{notice}</p> : null}
        {!logs.complete ? <p role="status">More lines remain. <button type="button" onClick={() => { void readLog(logs.runId, false); }}>Read more</button></p> : null}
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
