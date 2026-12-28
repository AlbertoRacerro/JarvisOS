import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { listenForJarvisChange } from "../app/workspaceActionSurface";
import CfdLightHistorySection from "./CfdLightHistorySection";
import {
  getComponentGenericCfdPostprocessSchema,
  getComponentGenericCfdPostprocessSetup,
  getComponentGenericCfdRun,
  getComponentGenericCfdRunEvents,
  getComponentGenericCfdSchema,
  getComponentGenericCfdSetup,
  getComponentMeshSetup,
  listComponentGenericCfdRuns,
  listComponentMeshRuns,
  repostprocessComponentGenericCfdRun,
  setComponentGenericCfdPostprocessSetup,
  setComponentGenericCfdSetup,
  startComponentGenericCfdRun,
  stopComponentGenericCfdRun,
  undoComponentGenericCfdPostprocessSetup,
  undoComponentGenericCfdSetup,
  type DesignComponent,
  type GenericCfdBubbleRegime,
  type GenericCfdCoverage,
  type GenericCfdFieldSchema,
  type GenericCfdPostprocessSchema,
  type GenericCfdPostprocessSetup,
  type GenericCfdRun,
  type GenericCfdSchema,
  type GenericCfdSetup,
  type MeshRun,
  type MeshSetup,
  type Sourced,
} from "../api/designProject";
import { Empty } from "../components/design/DesignStatus";
import { readableProse } from "../components/design/designText";
import {
  appliesWhenMet,
  draftDiffers,
  draftAfterSave,
  draftFrom,
  draftFromRun,
  draftProblems,
  editSetting,
  effectiveValues,
  eligibleMeshRuns,
  formatStaleReasons,
  formatObservableValue,
  hasChatAttribution,
  isIateObservables,
  hasPostprocessChatAttribution,
  isothermalWallConflict,
  meshDomain,
  DOMAIN_UNKNOWN_REASON,
  type MeshDomain,
  NO_INTERNAL_BODY_REASON,
  observableRows,
  postprocessDraftDiffers,
  postprocessDraftFrom,
  postprocessDraftProblems,
  postprocessPayload,
  resetSetting,
  runBlocked,
  schemaForSetup,
  setupPayload,
  sectionsForSolver,
  SOLID_WALL_SECTION,
  type GenericFlowDraft,
  type PostprocessDraft,
} from "./cfdGenericFlowSetup";
import { flatRows, logNotice, refusalOf, valueText, type DraftValue, type Refusal } from "./cfdMeshSetup";
import { applyEvents, canStop, emptyConsole, isActiveState, runStateText, type ConsoleState } from "./cfdRunConsole";
import { shortDigest } from "./studyTemplateForm";
import "../components/process/SolverConsole.css";

type Props = {
  projectId: string;
  versionId: string;
  component: DesignComponent;
  onChanged?: () => Promise<void> | void;
  onRunsChange?: (runs: GenericCfdRun[]) => void;
  onRepostprocessBusy?: (busy: boolean) => void;
  /** A run whose evidence and log open with the panel (link from a Process value, spec 505). */
  initialRunId?: string | null;
};

const ACTIVE = new Set(["queued", "running", "stopping"]);
const TABLE_SCROLL = { overflowX: "auto", overflowWrap: "normal" } as const;
const RELOAD_CODES = new Set(["revision_changed", "source_mismatch"]);
const POLL_MS = 1500;

const nextPlaneName = (planes: readonly { name: string }[]): string => {
  const used = new Set(planes.map((plane) => plane.name.trim()));
  let idx = 1;
  while (used.has(`slice_${idx}`)) idx += 1;
  return `slice_${idx}`;
};

const errorText = (cause: unknown, fallback: string) => refusalOf(cause, fallback).text;
const fmtResidual = (value: number | null | undefined) => (value == null ? "n/a" : Number(value).toPrecision(4));

function SourcedTable({ label, part }: { label: string; part: Sourced | undefined }) {
  const names = Object.keys(part?.values ?? {});
  return (
    <div style={TABLE_SCROLL}>
      <table className="design-project__table" aria-label={label}>
        <thead>
          <tr>
            <th>Setting</th>
            <th>Value</th>
            <th>Source</th>
          </tr>
        </thead>
        <tbody>
          {!names.length ? (
            <tr>
              <td colSpan={3}>All defaults</td>
            </tr>
          ) : (
            names.map((name) => (
              <tr key={name}>
                <td>{name}</td>
                <td>{valueText(part?.values[name]) || <Empty />}</td>
                <td>{part?.sources[name] ?? "default"}</td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}

function Fields({ label, value }: { label: string; value: unknown }) {
  const rows = flatRows(value);
  return (
    <dl className="design-project__fields" aria-label={label}>
      {rows.length ? (
        rows.map(([key, text]) => (
          <div key={key}>
            <dt>{key}</dt>
            <dd>{text}</dd>
          </div>
        ))
      ) : (
        <div>
          <dt>{label}</dt>
          <dd>
            <Empty />
          </dd>
        </div>
      )}
    </dl>
  );
}

/** Spec 502: the bubble regime text is computed by the backend; chat reads the same object. */
function BubbleRegimeNote({ regime }: { regime: GenericCfdBubbleRegime }) {
  return (
    <>
      <p className="draft-hint" aria-label="Bubble regime" title={`${regime.velocity_method ?? ""}. ${regime.regime_limits ?? ""}`}>
        {regime.summary} {regime.fit?.text}
      </p>
      {/* Full width, outside the table: inside a value cell the text is cut off by the table's sideways scroll. */}
      {Object.entries(regime.closures ?? {}).map(([name, advice]) => (
        <p key={name} className="draft-hint" aria-label={`Range check: ${name}`}>
          {advice.model} <strong>{advice.status}</strong>: {advice.reason} Range: {advice.range}.
        </p>
      ))}
    </>
  );
}

function ClosureNote({ regime, name, value }: { regime?: GenericCfdBubbleRegime; name: string; value: string }) {
  const advice = regime?.closures?.[name];
  if (!advice) return null;
  return (
    <small className="draft-hint" style={{ display: "block" }}>
      {advice.model === value ? <strong>{advice.status}</strong> : "Save to check this choice."}
    </small>
  );
}

function FieldHint({ name, effective }: { name: string; effective: Record<string, unknown> }) {
  if (name === "gas_residual_alpha" && effective.solver_mode === "twoPhaseEulerFoam") {
    return (
      <small className="draft-hint" style={{ display: "block" }}>
        Phase-system gas volume-fraction floor (separate from IATE dilatation floor iate_residual_alpha).
      </small>
    );
  }
  if (name === "iate_residual_alpha") {
    return (
      <small className="draft-hint" style={{ display: "block" }}>
        IATE dilatation-term floor (separate from phase-system gas_residual_alpha).
      </small>
    );
  }
  if (name === "bubble_diameter_m" && effective.diameter_model === "IATE") {
    const d = Number(effective.bubble_diameter_m);
    const kappai = Number.isFinite(d) && d > 0 ? ` (${(6 / d).toPrecision(4)} 1/m)` : "";
    return (
      <small className="draft-hint" style={{ display: "block" }}>
        Inlet and initial diameter; writes kappai.air = 6/d{kappai}.
      </small>
    );
  }
  if (
    (name === "iate_source_random_coalescence" || name === "iate_source_turbulent_breakup") &&
    effective.two_phase_turbulence === "laminar"
  ) {
    return (
      <small className="draft-hint" style={{ display: "block" }}>
        Inert in laminar mode: uses liquid turbulent velocity Ut = sqrt(2k) (only wake entrainment acts).
      </small>
    );
  }
  if (
    (name === "iate_source_random_coalescence" || name === "iate_source_turbulent_breakup") &&
    effective.two_phase_turbulence === "kEpsilonSato"
  ) {
    return (
      <small className="draft-hint" style={{ display: "block" }}>
        With kEpsilonSato (LaheyKEpsilon Cp 0), bubble-wake k production is off, so Ut stays low where mean shear is weak.
      </small>
    );
  }
  return null;
}

function SettingSectionTable({
  sectionId,
  title,
  fields,
  draft,
  effective,
  hostCeilings,
  refusedField,
  notApplicable,
  unknownReason,
  regime,
  showRegimeNote,
  onEdit,
  onReset,
}: {
  sectionId: string;
  title: string;
  fields: [string, GenericCfdFieldSchema][];
  draft: Record<string, DraftValue>;
  effective: Record<string, unknown>;
  hostCeilings: Record<string, number | string> | null;
  refusedField?: string;
  notApplicable?: string;
  unknownReason?: string;
  regime?: GenericCfdBubbleRegime;
  showRegimeNote?: boolean;
  onEdit: (name: string, text: string) => void;
  onReset: (name: string) => void;
}) {
  const showIateNotes =
    sectionId === "phases" &&
    effective.solver_mode === "twoPhaseEulerFoam" &&
    effective.diameter_model === "IATE";
  return (
    <div className="design-project__fold">
      <h4>{title}</h4>
      {unknownReason ? <p className="draft-hint" role="status">Not editable: {unknownReason}.</p> : null}
      {showRegimeNote && regime ? <BubbleRegimeNote regime={regime} /> : null}
      {showIateNotes ? (
        <div aria-label="IATE numerics and turbulence notes">
          <p className="draft-hint">
            Read-only IATE numerics (not yet editable; unvalidated alternatives): kappai.air linear solver{" "}
            <code>smoothSolver / symGaussSeidel</code>; liquid diameter fixed at <code>1e-4 m</code>; sources fixed to
            wakeEntrainmentCoalescence, randomCoalescence, and turbulentBreakUp.
          </p>
          {effective.two_phase_turbulence === "kEpsilonSato" ? (
            <p className="draft-hint">
              kEpsilonSato (LaheyKEpsilon Cp 0) disables bubble-wake k production, so Ut = sqrt(2k) stays low where mean
              shear is weak.
            </p>
          ) : null}
        </div>
      ) : null}
      <div style={TABLE_SCROLL}>
        <table className="design-project__table" aria-label={`${title} settings`}>
          <thead>
            <tr>
              <th>Setting</th>
              <th>Value</th>
              <th>Default</th>
              <th>Unit</th>
              <th>Allowed</th>
              <th>Source</th>
            </tr>
          </thead>
          <tbody>
            {fields.map(([name, field]) => {
              const entry = draft[name] ?? { text: "", source: "default" };
              const displayDefault = name === "outlet_pressure_pa" && effective.solver_mode === "twoPhaseEulerFoam"
                ? (field.solver_defaults?.twoPhaseEulerFoam ?? 101325) : field.default;
              const disabled = !!notApplicable || !!unknownReason;
              const active = !disabled && appliesWhenMet(field, effective);
              const isRefused = refusedField === name;
              const ceiling =
                hostCeilings && name in hostCeilings && typeof hostCeilings[name] === "number"
                  ? ` · host <= ${hostCeilings[name]}`
                  : "";
              const enumValue = entry.text || valueText(field.default);
              return (
                <tr key={name} className={isRefused ? "is-refused" : undefined} aria-invalid={isRefused || undefined}>
                  <td title={field.dictionary}>
                    <span>{name}</span>
                    {notApplicable ? <small className="draft-hint"> (not applicable: {notApplicable})</small>
                      : !active && !unknownReason ? <small className="draft-hint"> (inactive for current mode)</small> : null}
                  </td>
                  <td>
                    {field.kind === "enum" && field.choices?.length ? (
                      <select
                        aria-label={`${title}: ${name}`}
                        disabled={disabled}
                        value={enumValue}
                        onChange={(event) => onEdit(name, event.target.value)}
                      >
                        {field.choices.map((choice) => (
                          <option key={choice} value={choice}>
                            {choice}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <input
                        aria-label={`${title}: ${name}`}
                        disabled={disabled}
                        value={entry.text}
                        placeholder={valueText(displayDefault) || "none"}
                        onChange={(event) => onEdit(name, event.target.value)}
                      />
                    )}
                    <ClosureNote regime={regime} name={name} value={enumValue} />
                    <FieldHint name={name} effective={effective} />
                    {field.description ? (
                      <small className="draft-hint" style={{ display: "block" }}>{field.description}</small>
                    ) : null}
                  </td>
                  <td>
                    {valueText(displayDefault) || <Empty />}
                    {field.current_default !== undefined ? (
                      <small className="draft-hint"> (kept from the saved setup; new setups: {valueText(field.current_default)})</small>
                    ) : null}
                  </td>
                  <td>{field.unit}</td>
                  <td>
                    {field.domain}
                    {ceiling}
                  </td>
                  <td>
                    <span>{entry.source}</span>
                    {entry.source !== "default" ? (
                      <>
                        {" "}
                        <button type="button" onClick={() => onReset(name)} title={`Reset ${name} to default`}>
                          Reset
                        </button>
                      </>
                    ) : null}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function GenericCfdCoverageBlock({ coverage }: { coverage: GenericCfdCoverage | undefined }) {
  if (!coverage) return null;
  const domain = coverage.scope?.domain;
  const physics = coverage.scope?.physics;
  return (
    <details open aria-label="Physical coverage">
      <summary>
        Physical coverage · {readableProse(coverage.state)}
        {physics?.solver_mode ? ` · ${physics.solver_mode}` : ""}
      </summary>
      <p className="draft-hint">
        Numerical convergence is checked separately from physical coverage; unmodelled effects remain listed below.
      </p>
      {domain || physics ? (
        <dl className="design-project__fields" aria-label="Coverage scope">
          {domain?.mesh_run_id ? (
            <div>
              <dt>Mesh run</dt>
              <dd>{domain.mesh_run_id.slice(0, 8)}</dd>
            </div>
          ) : null}
          {domain?.enclosure_id || domain?.solid_id ? (
            <div>
              <dt>Domain parts</dt>
              <dd>
                {domain.internal_body === false
                  ? `${domain.enclosure_id ?? "enclosure"} with ${NO_INTERNAL_BODY_REASON}`
                  : `${domain.enclosure_id ?? "enclosure"} around ${domain.solid_id ?? "solid"}`}
                {domain.cells ? ` (${domain.cells} cells)` : ""}
              </dd>
            </div>
          ) : null}
          {physics?.simulationType ? (
            <div>
              <dt>Regime</dt>
              <dd>
                {physics.simulationType}
                {physics.RASModel ? ` (${physics.RASModel})` : ""} ·{" "}
                {physics.heat_transfer ? "Boussinesq heat transfer" : "isothermal"}
              </dd>
            </div>
          ) : null}
        </dl>
      ) : null}
      <dl className="design-project__fields" aria-label="Coverage entries">
        {coverage.entries.map((entry) => (
          <div key={entry.id} title={entry.source}>
            <dt>
              {entry.label} · {entry.state === "known" ? readableProse(entry.status) : "unknown"}
            </dt>
            <dd>
              {entry.detail}
              {entry.affected_outputs.length
                ? ` (affects: ${entry.affected_outputs.join(", ").replace(/_/g, " ")})`
                : ""}
            </dd>
          </div>
        ))}
      </dl>
    </details>
  );
}

function GenericCfdRunEvidence({
  run,
  repostBusy,
  onEditAndRerun,
  onRepostprocess,
}: {
  run: GenericCfdRun;
  repostBusy: boolean;
  onEditAndRerun: (run: GenericCfdRun) => void;
  onRepostprocess: (run: GenericCfdRun) => void;
}) {
  const hasBody = run.coverage?.scope?.domain?.internal_body !== false;
  const obsRows = observableRows(run.observables, run.solver_mode, hasBody);
  const lastIter = run.iterations?.length ? run.iterations[run.iterations.length - 1] : null;
  const residualFields = lastIter ? Object.keys(lastIter.initial) : [];
  const canRepost = run.state === "finished" && run.solver_mode !== "twoPhaseEulerFoam" && Boolean(run.final_time);
  return (
    <details open aria-label="Generic CFD run evidence">
      <summary>
        Evidence of run {run.run_id.slice(0, 8)} · {readableProse(run.state)} · {run.solver_mode}
      </summary>
      <p className="draft-hint" title={`${run.setup_digest} ${run.candidate_digest}`}>
        Setup {shortDigest(run.setup_digest)} · mesh {run.mesh_run_id.slice(0, 8)} · geometry{" "}
        {shortDigest(run.candidate_digest)} · saved by {run.source}
        {run.postprocess_setup_digest ? ` · post-process ${shortDigest(run.postprocess_setup_digest)}` : ""}
        {run.final_time ? ` · final time ${run.final_time}` : ""}
        {run.solver_mode !== "twoPhaseEulerFoam" && run.residual_converged !== undefined
          ? ` · ${run.residual_converged ? "residuals converged" : "residuals not converged"}`
          : ""}
        {run.user_stopped_kept ? " · stopped by user (last state kept, non a convergenza)" : ""}
        {run.stale ? ` · stale: ${formatStaleReasons(run.stale_reasons)}` : ""}
      </p>
      <p className="design-project__context-links">
        <button type="button" onClick={() => onEditAndRerun(run)}>
          Edit &amp; Rerun
        </button>
        {canRepost ? (
          <button type="button" disabled={repostBusy} onClick={() => onRepostprocess(run)}>
            {repostBusy ? "Rieseguo post-processo 3D…" : "Riesegui post-processo 3D"}
          </button>
        ) : null}
      </p>
      {run.reasons?.length ? (
        <p role="alert" className="design-project__error">
          Reasons: {run.reasons.join("; ")}
        </p>
      ) : null}
      {run.limit ? <Fields label="Run limit reached" value={run.limit} /> : null}

      <h4>Observables</h4>
      {obsRows.length ? (
        <div style={TABLE_SCROLL}>
          <table className="design-project__table" aria-label="Flow and heat observables">
            <thead>
              <tr>
                <th>Quantity</th>
                <th>Value</th>
                <th>Unit</th>
              </tr>
            </thead>
            <tbody>
              {obsRows.map((row) => (
                <tr key={row.key}>
                  <td>{row.label}</td>
                  <td>{row.value || <Empty />}</td>
                  <td>{row.unit}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p role="status">
          {ACTIVE.has(run.state) ? "Observables appear when the solver finishes." : "No observables were recorded."}
        </p>
      )}
      {isIateObservables(run.observables) ? (
        <div aria-label="IATE diameter observables detail">
          <p className="draft-hint" aria-label="IATE single-mean diameter note">
            IATE tracks one mean bubble diameter per cell; this is NOT a bubble size distribution.
          </p>
          {run.observables?.bubble_diameter_basis ? (
            <p className="draft-hint">{String(run.observables.bubble_diameter_basis)}</p>
          ) : null}
          {Array.isArray(run.observables?.bubble_diameter_histogram) &&
          run.observables.bubble_diameter_histogram.length > 0 ? (
            <div style={TABLE_SCROLL}>
              <table className="design-project__table" aria-label="Bubble diameter histogram">
                <thead>
                  <tr>
                    <th>Min diameter (m)</th>
                    <th>Max diameter (m)</th>
                    <th>Gas volume fraction</th>
                  </tr>
                </thead>
                <tbody>
                  {run.observables.bubble_diameter_histogram.map((bin, idx) => (
                    <tr key={idx}>
                      <td>{formatObservableValue(bin.low_m)}</td>
                      <td>{formatObservableValue(bin.high_m)}</td>
                      <td>{formatObservableValue(bin.gas_volume_fraction)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
        </div>
      ) : null}
      {run.observable_errors?.length ? (
        <p role="status" className="design-project__error">
          Unmeasured observables: {run.observable_errors.join("; ")}
        </p>
      ) : null}

      {lastIter && residualFields.length ? (
        <>
          <h4>Final residuals (iteration {lastIter.iteration})</h4>
          <div style={TABLE_SCROLL}>
            <table className="design-project__table" aria-label="Final residuals">
              <thead>
                <tr>
                  <th>Field</th>
                  <th>Initial</th>
                  <th>Final</th>
                </tr>
              </thead>
              <tbody>
                {residualFields.map((field) => (
                  <tr key={field}>
                    <td>{field}</td>
                    <td>{fmtResidual(lastIter.initial[field])}</td>
                    <td>{fmtResidual(lastIter.final[field])}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : null}

      <GenericCfdCoverageBlock coverage={run.coverage} />

      <h4>Settings this run used</h4>
      <SourcedTable label="Settings this run used" part={run.settings} />

      {run.patches && Object.keys(run.patches).length ? (
        <>
          <h4>Patches this run used</h4>
          <Fields label="Patches this run used" value={run.patches} />
        </>
      ) : null}

      <details>
        <summary>Tool versions and runs · {run.tool_runs?.length ?? 0} tool runs</summary>
        <Fields label="Tool versions" value={run.tool_versions} />
        <Fields label="Tool runs" value={run.tool_runs} />
      </details>

      <details>
        <summary>Generated files · {Object.keys(run.files ?? {}).length}</summary>
        <dl className="design-project__fields" aria-label="Generated files">
          {Object.entries(run.files ?? {}).map(([path, sha]) => (
            <div key={path}>
              <dt>{path}</dt>
              <dd title={sha}>{shortDigest(sha)}</dd>
            </div>
          ))}
        </dl>
      </details>
    </details>
  );
}

/** Spec 491: Design -> CFD -> Physics interface for generic turbulent flow and Boussinesq heat transfer. */
export default function CfdGenericFlowPanel({ projectId, versionId, component, onChanged, onRunsChange, onRepostprocessBusy, initialRunId = null }: Props) {
  const componentId = component.id;
  const setupSectionRef = useRef<HTMLElement | null>(null);
  const [loadedSchema, setSchema] = useState<GenericCfdSchema | null>(null);
  const [saved, setSaved] = useState<GenericCfdSetup | null>(null);
  const schema = useMemo(() => (loadedSchema ? schemaForSetup(loadedSchema, saved) : null), [loadedSchema, saved]);
  const [meshRuns, setMeshRuns] = useState<MeshRun[]>([]);
  const [meshSetup, setMeshSetup] = useState<MeshSetup | null>(null);
  const [domain, setDomain] = useState<MeshDomain>("unknown");
  const [draft, setDraft] = useState<GenericFlowDraft | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<Refusal | null>(null);
  const [reloadError, setReloadError] = useState<string | null>(null);
  const [reloads, setReloads] = useState(0);
  const [busy, setBusy] = useState(false);
  const [undoTokenInput, setUndoTokenInput] = useState("");
  const [undoNotice, setUndoNotice] = useState<string | null>(null);
  const [editNotice, setEditNotice] = useState<string | null>(null);

  const [ppSchema, setPpSchema] = useState<GenericCfdPostprocessSchema | null>(null);
  const [savedPp, setSavedPp] = useState<GenericCfdPostprocessSetup | null>(null);
  const [ppDraft, setPpDraft] = useState<PostprocessDraft | null>(null);
  const [ppBusy, setPpBusy] = useState(false);
  const [ppSaveError, setPpSaveError] = useState<Refusal | null>(null);
  const [ppLoadError, setPpLoadError] = useState<string | null>(null);
  const [ppNotice, setPpNotice] = useState<string | null>(null);
  const [repostBusyRunId, setRepostBusyRunId] = useState<string | null>(null);
  const [repostError, setRepostError] = useState<string | null>(null);

  const [runs, setRuns] = useState<GenericCfdRun[]>([]);
  const [listError, setListError] = useState<string | null>(null);
  const [runError, setRunError] = useState<string | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(initialRunId);
  const [runDetail, setRunDetail] = useState<GenericCfdRun | null>(null);
  const [logRunId, setLogRunId] = useState<string | null>(initialRunId);
  const [consoleState, setConsoleState] = useState<ConsoleState>(emptyConsole);
  const [consoleError, setConsoleError] = useState<string | null>(null);

  const alive = useRef(true);
  const shownFor = useRef("");
  const jarvisChanged = useRef(false);
  const dirtyRef = useRef(false);
  const ppDirtyRef = useRef(false);
  const savedRef = useRef(saved);
  savedRef.current = saved;
  const savedPpRef = useRef(savedPp);
  savedPpRef.current = savedPp;
  const listRequest = useRef(0);
  const cursorRef = useRef(0);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  useEffect(() => {
    let active = true;
    const byJarvis = jarvisChanged.current;
    jarvisChanged.current = false;
    if (shownFor.current !== `${projectId}/${versionId}/${componentId}`) {
      setSchema(null);
      setSaved(null);
      setDraft(null);
    }
    shownFor.current = `${projectId}/${versionId}/${componentId}`;
    setLoadError(null);
    setPpLoadError(null);
    Promise.all([
      getComponentGenericCfdSchema(projectId, versionId, componentId),
      getComponentGenericCfdSetup(projectId, versionId, componentId),
      listComponentMeshRuns(projectId, versionId, componentId),
      getComponentMeshSetup(projectId, versionId, componentId).catch((cause: unknown) => {
        throw new Error(`The mesh setup could not be read: ${errorText(cause, "read failed")}`);
      }),
      Promise.allSettled([
        getComponentGenericCfdPostprocessSchema(projectId, versionId, componentId),
        getComponentGenericCfdPostprocessSetup(projectId, versionId, componentId),
      ]),
    ])
      .then(([loadedSchema, loadedSetup, loadedMeshRuns, loadedMeshSetup, [ppSchemaRes, ppSetupRes]]) => {
        if (!active) return;
        if (byJarvis && dirtyRef.current) {
          if (JSON.stringify(loadedSetup) !== JSON.stringify(savedRef.current))
            setEditNotice("Jarvis changed this setup while something here is still to be saved.");
        } else {
          setDomain(meshDomain(loadedMeshSetup));
          setMeshSetup(loadedMeshSetup);
          setSchema(loadedSchema);
          setSaved(loadedSetup);
          setMeshRuns(loadedMeshRuns);
          setDraft(draftFrom(loadedSchema, loadedSetup, loadedMeshRuns));
        }
        if (ppSchemaRes.status === "fulfilled" && ppSetupRes.status === "fulfilled") {
          if (byJarvis && ppDirtyRef.current) {
            if (JSON.stringify(ppSetupRes.value) !== JSON.stringify(savedPpRef.current))
              setPpNotice("Jarvis changed 3D post-process settings while you have unsaved 3D edits.");
          } else {
            setPpSchema(ppSchemaRes.value);
            setSavedPp(ppSetupRes.value);
            setPpDraft(postprocessDraftFrom(ppSetupRes.value));
          }
        } else if (!(byJarvis && ppDirtyRef.current)) {
          const reason = ppSchemaRes.status === "rejected" ? ppSchemaRes.reason : ppSetupRes.status === "rejected" ? ppSetupRes.reason : null;
          setPpLoadError(errorText(reason, "3D post-process schema or setup could not be read."));
        }
      })
      .catch((cause: unknown) => {
        if (active) setLoadError(errorText(cause, "Generic CFD physics schema or setup is unavailable."));
      });
    return () => {
      active = false;
    };
  }, [projectId, versionId, componentId, reloads]);

  const loadRuns = useCallback(() => {
    const req = ++listRequest.current;
    return listComponentGenericCfdRuns(projectId, versionId, componentId)
      .then((items) => {
        if (alive.current && req === listRequest.current) {
          setRuns(items);
          setListError(null);
          onRunsChange?.(items);
        }
      })
      .catch((cause: unknown) => {
        if (alive.current && req === listRequest.current) {
          setListError(errorText(cause, "Generic CFD runs are unavailable."));
        }
      });
  }, [projectId, versionId, componentId, onRunsChange]);

  useEffect(() => {
    void loadRuns();
  }, [loadRuns]);

  const live = runs.some((run) => ACTIVE.has(run.state));
  useEffect(() => {
    if (!live) return;
    const timer = window.setInterval(() => {
      void loadRuns();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [live, loadRuns]);

  const selectedState = runs.find((item) => item.run_id === selectedRunId)?.state;
  useEffect(() => {
    if (!selectedRunId) {
      setRunDetail(null);
      return;
    }
    let active = true;
    getComponentGenericCfdRun(projectId, versionId, componentId, selectedRunId)
      .then((detail) => {
        if (active) setRunDetail(detail);
      })
      .catch((cause: unknown) => {
        if (active) setRunError(errorText(cause, "The run evidence is unavailable."));
      });
    return () => {
      active = false;
    };
  }, [projectId, versionId, componentId, selectedRunId, selectedState]);

  useEffect(() => {
    cursorRef.current = 0;
    setConsoleState(emptyConsole(logRunId));
    setConsoleError(null);
    if (!logRunId) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const page = await getComponentGenericCfdRunEvents(
          projectId,
          versionId,
          componentId,
          logRunId,
          cursorRef.current,
        );
        if (!active) return;
        cursorRef.current = Math.max(cursorRef.current, page.cursor);
        setConsoleState((current) => applyEvents(current, page));
        if (page.events.length >= 500) {
          void poll();
          return;
        }
        if (!page.live) {
          void loadRuns();
          return;
        }
      } catch (cause) {
        if (active) setConsoleError(errorText(cause, "Run events are unavailable."));
        return;
      }
      if (active) {
        timer = setTimeout(() => {
          void poll();
        }, POLL_MS);
      }
    };
    void poll();
    return () => {
      active = false;
      if (timer) clearTimeout(timer);
    };
  }, [projectId, versionId, componentId, logRunId, loadRuns]);

  const eligibleMeshes = useMemo(() => eligibleMeshRuns(meshRuns), [meshRuns]);
  const savedDraft = useMemo(
    () => (schema ? draftFrom(schema, saved, meshRuns) : null),
    [schema, saved, meshRuns],
  );
  const dirty = !!(saved && draft && savedDraft && schema && draftDiffers(draft, savedDraft, schema));
  dirtyRef.current = dirty;
  useEffect(() => listenForJarvisChange(() => {
    void loadRuns();
    jarvisChanged.current = true;
    setReloads((count) => count + 1);
  }), [loadRuns]);
  const problems = draft ? draftProblems(draft) : [];
  const effective = useMemo(
    () => (schema && draft ? effectiveValues(schema, draft) : {}),
    [schema, draft],
  );
  const sections = useMemo(
    () => (schema ? sectionsForSolver(schema, effective.solver_mode, effective.diameter_model) : []),
    [schema, effective],
  );
  const wallConflict = !!(schema && draft && isothermalWallConflict(schema, draft, domain === "body"));
  const blocked = runBlocked(saved, dirty, live);

  const save = async () => {
    if (!draft || !schema || problems.length) return;
    setBusy(true);
    setSaveError(null);
    setReloadError(null);
    setUndoNotice(null);
    setEditNotice(null);
    let result: GenericCfdSetup;
    try {
      result = await setComponentGenericCfdSetup(projectId, versionId, component, setupPayload(draft, schema));
    } catch (cause) {
      if (alive.current) {
        setSaveError(refusalOf(cause, "The generic CFD physics setup was refused."));
        setBusy(false);
      }
      return;
    }
    if (!alive.current) return;
    setSaved(result);
    setDraft(draftAfterSave(schema, result, meshRuns, draft));
    setBusy(false);
    void loadRuns();
    try {
      await onChanged?.();
    } catch (cause) {
      if (alive.current) {
        setReloadError(
          `The setup was saved, but the page could not reload: ${errorText(cause, "reload failed")}`,
        );
      }
    }
  };

  const reload = async () => {
    setSaveError(null);
    setReloadError(null);
    setEditNotice(null);
    try {
      await onChanged?.();
    } catch (cause) {
      if (alive.current) setReloadError(errorText(cause, "The component could not be reloaded."));
    }
    if (alive.current) setReloads((count) => count + 1);
  };

  const discardEdits = () => {
    if (!schema || !saved) return;
    setDraft(draftFrom(schema, saved, meshRuns));
    setSaveError(null);
    setEditNotice(null);
  };

  const handleUndo = async (token: string) => {
    const trimmed = token.trim();
    if (!trimmed) return;
    setBusy(true);
    setSaveError(null);
    setUndoNotice(null);
    try {
      const res = await undoComponentGenericCfdSetup(projectId, versionId, componentId, trimmed);
      if (!alive.current) return;
      setSaved(res.setup);
      if (schema) setDraft(draftFrom(schema, res.setup, meshRuns));
      setUndoTokenInput("");
      setUndoNotice(
        res.setup
          ? `Assistant change undone (revision ${res.revision}).`
          : `Assistant change undone and setup cleared (revision ${res.revision}).`,
      );
      void loadRuns();
      await onChanged?.();
    } catch (cause) {
      if (alive.current) setSaveError(refusalOf(cause, "Could not undo assistant setup change."));
    } finally {
      if (alive.current) setBusy(false);
    }
  };

  const startRun = async () => {
    setRunError(null);
    setBusy(true);
    try {
      const started = await startComponentGenericCfdRun(projectId, versionId, componentId);
      if (!alive.current) return;
      setSelectedRunId(started.run_id);
      setLogRunId(started.run_id);
      void loadRuns();
    } catch (cause) {
      if (alive.current) setRunError(errorText(cause, "The generic CFD run was refused."));
    } finally {
      if (alive.current) setBusy(false);
    }
  };

  const stopRun = async (runId: string, keepLastState = false) => {
    setRunError(null);
    try {
      await stopComponentGenericCfdRun(
        projectId,
        versionId,
        componentId,
        runId,
        keepLastState ? { keep_last_state: true } : undefined,
      );
    } catch (cause) {
      if (alive.current) setRunError(errorText(cause, "The run could not be stopped."));
    }
    void loadRuns();
  };

  const handleEditAndRerun = (run: GenericCfdRun) => {
    if (!schema) return;
    setDraft(draftFromRun(schema, run, meshRuns));
    setSaveError(null);
    setEditNotice(
      `Loaded settings from run ${run.run_id.slice(0, 8)} into the Physics editor. Adjust parameters, save, and launch a new run.`,
    );
    setupSectionRef.current?.scrollIntoView?.({ behavior: "smooth", block: "start" });
  };

  const savedPpDraft = useMemo(() => (savedPp ? postprocessDraftFrom(savedPp) : null), [savedPp]);
  const ppDirty = !!(ppDraft && savedPpDraft && postprocessDraftDiffers(ppDraft, savedPpDraft));
  ppDirtyRef.current = ppDirty;
  const ppProblems = useMemo(
    () => (ppDraft ? postprocessDraftProblems(ppDraft, ppSchema?.settings?.cutting_planes?.max_items ?? 6) : []),
    [ppDraft, ppSchema],
  );

  const savePostprocess = async () => {
    if (!ppDraft || ppProblems.length) return;
    setPpBusy(true);
    setPpSaveError(null);
    setPpNotice(null);
    try {
      const updated = await setComponentGenericCfdPostprocessSetup(
        projectId,
        versionId,
        component,
        postprocessPayload(ppDraft),
      );
      if (!alive.current) return;
      setSavedPp(updated);
      setPpDraft(postprocessDraftFrom(updated));
      setPpNotice("3D post-process settings saved (solver setup digest unchanged).");
      await onChanged?.();
    } catch (cause) {
      if (alive.current) setPpSaveError(refusalOf(cause, "The 3D post-process settings were refused."));
    } finally {
      if (alive.current) setPpBusy(false);
    }
  };

  const handlePpUndo = async (token: string) => {
    const trimmed = token.trim();
    if (!trimmed) return;
    setPpBusy(true);
    setPpSaveError(null);
    setPpNotice(null);
    try {
      const res = await undoComponentGenericCfdPostprocessSetup(projectId, versionId, componentId, trimmed);
      if (!alive.current) return;
      const nextSetup = res.postprocess_setup ?? (await getComponentGenericCfdPostprocessSetup(projectId, versionId, componentId));
      setSavedPp(nextSetup);
      setPpDraft(postprocessDraftFrom(nextSetup));
      setPpNotice(`3D post-process assistant change undone (revision ${res.revision}).`);
      await onChanged?.();
    } catch (cause) {
      if (alive.current) setPpSaveError(refusalOf(cause, "Could not undo assistant 3D post-process change."));
    } finally {
      if (alive.current) setPpBusy(false);
    }
  };

  const handleRepostprocess = async (run: GenericCfdRun) => {
    setRepostError(null);
    setRepostBusyRunId(run.run_id);
    onRepostprocessBusy?.(true);
    try {
      const updated = await repostprocessComponentGenericCfdRun(projectId, versionId, componentId, run.run_id);
      if (!alive.current) return;
      if (selectedRunId === run.run_id) setRunDetail(updated);
      await loadRuns();
      await onChanged?.();
    } catch (cause) {
      if (alive.current) {
        setRepostError(errorText(cause, "3D post-process re-sampling failed."));
        await loadRuns().catch(() => undefined);
        await Promise.resolve(onChanged?.()).catch(() => undefined);
      }
    } finally {
      onRepostprocessBusy?.(false);
      if (alive.current) {
        setRepostBusyRunId(null);
      }
    }
  };

  const directUndoToken = saved?.undo_token ?? saved?.active_undo_token ?? "";
  const chatAttributed = hasChatAttribution(saved);
  const ceilings = schema?.host_ceilings ?? null;
  const logRun = runs.find((item) => item.run_id === logRunId);
  const logLive = !!logRun && isActiveState(logRun.state);
  const residualRows = Object.values(consoleState.residuals);
  const notice = logNotice(logRun);

  return (
    <div aria-label="CFD physics flow and heat">
      <section ref={setupSectionRef} aria-label="Generic CFD physics setup">
        <h3>Flow, heat &amp; two-phase physics</h3>
        {loadError ? (
          <p role="alert" className="design-project__error">
            {loadError}
          </p>
        ) : null}
        {saved?.stale ? (
          <p role="alert" className="design-project__error">
            Saved setup is stale: {formatStaleReasons(saved.stale_reasons)}. Select a current checked mesh run and save.
          </p>
        ) : null}
        {saved && !saved.stale ? (
          <p>
            Saved {saved.updated_at} by {saved.source}.
            {dirty ? <strong> Unsaved changes.</strong> : null}
          </p>
        ) : null}
        {undoNotice ? <p role="status">{undoNotice}</p> : null}
        {editNotice ? <p role="status">{editNotice}</p> : null}

        {chatAttributed ? (
          <div role="status" aria-label="Assistant setup attribution" className="design-costs__assistant-banner">
            <span className="design-costs__assistant-badge">chat</span>
            <span>
              Assistant-written settings are marked <code>chat</code>.
            </span>
            {directUndoToken ? (
              <button type="button" disabled={busy} onClick={() => void handleUndo(directUndoToken)}>
                Undo assistant write
              </button>
            ) : (
              <details>
                <summary>Undo with token</summary>
                <label htmlFor="generic-cfd-undo-token">Undo token</label>{" "}
                <input
                  id="generic-cfd-undo-token"
                  aria-label="Undo token"
                  value={undoTokenInput}
                  onChange={(event) => setUndoTokenInput(event.target.value)}
                />{" "}
                <button
                  type="button"
                  disabled={busy || !undoTokenInput.trim()}
                  onClick={() => void handleUndo(undoTokenInput)}
                >
                  Undo assistant write
                </button>
              </details>
            )}
          </div>
        ) : null}

        {schema && draft ? (
          <>
            <div className="design-project__fold">
              <label htmlFor="generic-cfd-mesh-run">Checked Spec 478 mesh run</label>{" "}
              <select
                id="generic-cfd-mesh-run"
                aria-label="Checked Spec 478 mesh run"
                value={draft.meshRunId}
                onChange={(event) => setDraft({ ...draft, meshRunId: event.target.value })}
              >
                <option value="">
                  {eligibleMeshes.length ? "Select a checked mesh run" : "No checked mesh run available"}
                </option>
                {draft.meshRunId && !eligibleMeshes.some((run) => run.run_id === draft.meshRunId) ? (
                  <option value={draft.meshRunId}>
                    {draft.meshRunId.slice(0, 8)} (stale or unavailable)
                  </option>
                ) : null}
                {eligibleMeshes.map((run) => (
                  <option key={run.run_id} value={run.run_id}>
                    {run.run_id.slice(0, 8)} · {run.mesh?.cells ?? "?"} cells · {run.queued_at}
                  </option>
                ))}
              </select>
              {!eligibleMeshes.length ? (
                <p className="draft-hint" role="status">
                  No current checked Spec 478 mesh run is available. Open the Mesh node to map faces, save, and finish
                  meshing first.
                </p>
              ) : null}
            </div>

            {sections.map((section) => (
              <SettingSectionTable
                key={section.id}
                sectionId={section.id}
                title={section.title}
                fields={section.fields}
                draft={draft.settings}
                effective={effective}
                hostCeilings={ceilings}
                refusedField={saveError?.field}
                notApplicable={domain === "no_body" && section.id === SOLID_WALL_SECTION ? NO_INTERNAL_BODY_REASON : undefined}
                unknownReason={domain === "unknown" && section.id === SOLID_WALL_SECTION ? DOMAIN_UNKNOWN_REASON : undefined}
                regime={section.id === "interphase" || section.id === "phases" ? saved?.bubble_regime : undefined}
                showRegimeNote={section.id === "interphase"}
                onEdit={(name, text) => setDraft((current) => (current ? editSetting(schema, current, name, text) : current))}
                onReset={(name) => setDraft((current) => (current ? resetSetting(current, name) : current))}
              />
            ))}

            {ceilings && "unavailable" in ceilings ? (
              <p role="status">Host ceilings unavailable: {String(ceilings.unavailable)}</p>
            ) : ceilings ? (
              <p className="draft-hint">
                Host ceilings read {valueText(ceilings.read_at) || "at an unknown time"}; memory from{" "}
                {valueText(ceilings.memory_source) || "unknown"}, disk from{" "}
                {valueText(ceilings.disk_source) || "unknown"}.
              </p>
            ) : null}

            {wallConflict ? (
              <p role="status" className="design-project__error">
                simpleFoam is isothermal and requires {domain === "body" ? "both enclosure_wall_thermal_mode and solid_wall_thermal_mode" : "enclosure_wall_thermal_mode"} to be
                adiabatic.{" "}
                <button
                  type="button"
                  onClick={() =>
                    setDraft((current) => {
                      if (!current) return current;
                      let next = editSetting(schema, current, "enclosure_wall_thermal_mode", "adiabatic");
                      if (domain === "body") next = editSetting(schema, next, "solid_wall_thermal_mode", "adiabatic");
                      return next;
                    })
                  }
                >
                  Set walls to adiabatic
                </button>
              </p>
            ) : null}

            <details className="design-project__fold" aria-label="Deferred OpenFOAM settings">
              <summary>Deferred OpenFOAM settings ({Object.keys(schema.deferred_settings).length})</summary>
              <dl className="design-project__fields">
                {Object.entries(schema.deferred_settings).map(([key, reason]) => (
                  <div key={key}>
                    <dt>{key}</dt>
                    <dd>{reason}</dd>
                  </div>
                ))}
              </dl>
            </details>

            {problems.map((text) => (
              <p key={text} role="status" className="design-project__error">
                {text}
              </p>
            ))}
            <p className="design-project__context-links">
              <button type="button" disabled={busy || problems.length > 0} onClick={() => void save()}>
                Save physics setup
              </button>
              {dirty ? (
                <button type="button" disabled={busy} onClick={discardEdits}>
                  Discard edits
                </button>
              ) : null}
            </p>
            {saveError ? (
              <p role="alert" className="design-project__error">
                {saveError.text}
                {saveError.code && RELOAD_CODES.has(saveError.code) ? (
                  <>
                    {" "}
                    <button type="button" onClick={() => void reload()}>
                      Reload
                    </button>{" "}
                    (unsaved edits are discarded)
                  </>
                ) : null}
              </p>
            ) : null}
            {reloadError ? (
              <p role="alert" className="design-project__error">
                {reloadError}
              </p>
            ) : null}
          </>
        ) : !loadError ? (
          <p>Loading…</p>
        ) : null}
      </section>

      <section aria-label="Generic CFD 3D post-process setup" className="design-project__fold">
        <h3>3D surfaces &amp; cutting planes (Spec 509)</h3>
        <p className="draft-hint">
          Separated from solver <code>setup_digest</code>: changing cutting planes never invalidates solved flow fields.
        </p>
        {ppLoadError ? (
          <p role="alert" className="design-project__error">
            {ppLoadError}
          </p>
        ) : null}
        {ppNotice ? <p role="status">{ppNotice}</p> : null}
        {hasPostprocessChatAttribution(savedPp) ? (
          <div role="status" aria-label="Assistant 3D post-process attribution" className="design-costs__assistant-banner">
            <span className="design-costs__assistant-badge">chat</span>
            <span>
              Assistant-written 3D post-process settings are marked <code>chat</code>.
            </span>
            {(savedPp?.undo_token ?? savedPp?.active_undo_token) ? (
              <button
                type="button"
                disabled={ppBusy}
                onClick={() => void handlePpUndo(String(savedPp?.undo_token ?? savedPp?.active_undo_token ?? ""))}
              >
                Undo assistant write
              </button>
            ) : null}
          </div>
        ) : null}
        {ppDraft ? (
          <>
            <div style={TABLE_SCROLL}>
              <table className="design-project__table" aria-label="3D post-process settings">
                <thead>
                  <tr>
                    <th>Setting</th>
                    <th>Value</th>
                    <th>Default</th>
                    <th>Unit</th>
                    <th>Source</th>
                  </tr>
                </thead>
                <tbody>
                  <tr>
                    <td title={ppSchema?.settings?.surfaces_enabled?.dictionary ?? "system/postProcess3dDict"}>
                      surfaces_enabled
                    </td>
                    <td>
                      <label>
                        <input
                          type="checkbox"
                          aria-label="surfaces_enabled"
                          checked={ppDraft.surfacesEnabled}
                          onChange={(event) =>
                            setPpDraft({
                              ...ppDraft,
                              surfacesEnabled: event.target.checked,
                              surfacesSource: "user",
                            })
                          }
                        />{" "}
                        {ppDraft.surfacesEnabled ? "enabled" : "disabled"}
                      </label>
                    </td>
                    <td>true</td>
                    <td>{ppSchema?.settings?.surfaces_enabled?.unit ?? "boolean"}</td>
                    <td>
                      <span>{ppDraft.surfacesSource}</span>{" "}
                      {ppDraft.surfacesSource !== "default" ? (
                        <button
                          type="button"
                          onClick={() =>
                            setPpDraft({ ...ppDraft, surfacesEnabled: true, surfacesSource: "default" })
                          }
                        >
                          Reset
                        </button>
                      ) : null}
                    </td>
                  </tr>
                  <tr>
                    <td title={ppSchema?.settings?.cutting_planes?.dictionary ?? "system/postProcess3dDict"}>
                      cutting_planes ({ppDraft.cuttingPlanes.length}/{ppSchema?.settings?.cutting_planes?.max_items ?? 6})
                    </td>
                    <td>
                      {ppDraft.cuttingPlanes.map((plane, idx) => (
                        <div key={idx} style={{ marginBottom: "0.45rem" }}>
                          <input
                            aria-label={`Plane ${idx + 1} name`}
                            placeholder="mid_z"
                            value={plane.name}
                            onChange={(event) => {
                              const next = ppDraft.cuttingPlanes.slice();
                              next[idx] = { ...plane, name: event.target.value };
                              setPpDraft({ ...ppDraft, cuttingPlanes: next, planesSource: "user" });
                            }}
                          />{" "}
                          <span>point (m):</span>{" "}
                          {([0, 1, 2] as const).map((axis) => (
                            <input
                              key={`pt-${axis}`}
                              aria-label={`Plane ${idx + 1} point ${["x", "y", "z"][axis]}`}
                              style={{ width: "4.2rem" }}
                              value={plane.point_m[axis]}
                              onChange={(event) => {
                                const next = ppDraft.cuttingPlanes.slice();
                                const pt: [string, string, string] = [...plane.point_m];
                                pt[axis] = event.target.value;
                                next[idx] = { ...plane, point_m: pt };
                                setPpDraft({ ...ppDraft, cuttingPlanes: next, planesSource: "user" });
                              }}
                            />
                          ))}{" "}
                          <span>normal:</span>{" "}
                          {([0, 1, 2] as const).map((axis) => (
                            <input
                              key={`n-${axis}`}
                              aria-label={`Plane ${idx + 1} normal ${["nx", "ny", "nz"][axis]}`}
                              style={{ width: "4.2rem" }}
                              value={plane.normal[axis]}
                              onChange={(event) => {
                                const next = ppDraft.cuttingPlanes.slice();
                                const n: [string, string, string] = [...plane.normal];
                                n[axis] = event.target.value;
                                next[idx] = { ...plane, normal: n };
                                setPpDraft({ ...ppDraft, cuttingPlanes: next, planesSource: "user" });
                              }}
                            />
                          ))}{" "}
                          <button
                            type="button"
                            onClick={() =>
                              setPpDraft({
                                ...ppDraft,
                                cuttingPlanes: ppDraft.cuttingPlanes.filter((_, i) => i !== idx),
                                planesSource: "user",
                              })
                            }
                          >
                            Remove
                          </button>
                        </div>
                      ))}
                      <button
                        type="button"
                        disabled={ppDraft.cuttingPlanes.length >= (ppSchema?.settings?.cutting_planes?.max_items ?? 6)}
                        onClick={() =>
                          setPpDraft({
                            ...ppDraft,
                            cuttingPlanes: [
                              ...ppDraft.cuttingPlanes,
                              {
                                name: nextPlaneName(ppDraft.cuttingPlanes),
                                point_m: ["0", "0", "0"],
                                normal: ["0", "0", "1"],
                              },
                            ],
                            planesSource: "user",
                          })
                        }
                      >
                        Add cutting plane
                      </button>
                    </td>
                    <td>[]</td>
                    <td>{ppSchema?.settings?.cutting_planes?.unit ?? "m"}</td>
                    <td>
                      <span>{ppDraft.planesSource}</span>{" "}
                      {ppDraft.planesSource !== "default" ? (
                        <button
                          type="button"
                          onClick={() =>
                            setPpDraft({ ...ppDraft, cuttingPlanes: [], planesSource: "default" })
                          }
                        >
                          Reset
                        </button>
                      ) : null}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            {ppSchema?.fixed_settings ? (
              <details className="design-project__fold" aria-label="Fixed 3D post-process settings">
                <summary>Fixed 3D post-process settings ({Object.keys(ppSchema.fixed_settings).length})</summary>
                <dl className="design-project__fields">
                  {Object.entries(ppSchema.fixed_settings).map(([key, item]) => (
                    <div key={key} title={item.dictionary}>
                      <dt>{key} = {valueText(item.value)}</dt>
                      <dd>{item.reason}</dd>
                    </div>
                  ))}
                </dl>
              </details>
            ) : null}
            {ppProblems.map((msg) => (
              <p key={msg} role="status" className="design-project__error">
                {msg}
              </p>
            ))}
            <p className="design-project__context-links">
              <button type="button" disabled={ppBusy || ppProblems.length > 0} onClick={() => void savePostprocess()}>
                Save 3D post-process setup
              </button>
              {ppDirty && savedPp ? (
                <button type="button" disabled={ppBusy} onClick={() => setPpDraft(postprocessDraftFrom(savedPp))}>
                  Discard 3D edits
                </button>
              ) : null}
              {savedPp ? (
                <span className="draft-hint">
                  Digest {shortDigest(savedPp.postprocess_setup_digest)} · source {savedPp.source}
                </span>
              ) : null}
            </p>
            {ppSaveError ? (
              <p role="alert" className="design-project__error">
                {ppSaveError.text}
              </p>
            ) : null}
          </>
        ) : null}
      </section>

      <section aria-label="Generic CFD runs">
        <h3>Flow &amp; heat runs</h3>
        <p>
          <button type="button" disabled={busy || !!blocked} title={blocked ?? undefined} onClick={() => void startRun()}>
            Run simulation
          </button>
          {blocked ? <span role="status"> {blocked}</span> : null}
        </p>
        {repostError ? (
          <p role="alert" className="design-project__error">
            {repostError}
          </p>
        ) : null}
        {runError ? (
          <p role="alert" className="design-project__error">
            {runError}
          </p>
        ) : null}
        {listError ? (
          <p role="alert" className="design-project__error">
            {listError}
          </p>
        ) : null}
        <div style={TABLE_SCROLL}>
          <table className="design-project__table" aria-label="Generic CFD flow and heat runs">
            <thead>
              <tr>
                <th>Run</th>
                <th>Solver</th>
                <th>State</th>
                <th>Current</th>
                <th>Mesh</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {!runs.length ? (
                <tr>
                  <td colSpan={6}>
                    <Empty />
                  </td>
                </tr>
              ) : (
                runs.map((item) => (
                  <tr key={item.run_id} title={item.run_id} data-runs-by-itself>
                    <td>{item.queued_at}</td>
                    <td>{item.solver_mode}</td>
                    <td>
                      {readableProse(item.state)}
                      {item.state === "finished" && item.solver_mode !== "twoPhaseEulerFoam" && item.residual_converged !== undefined
                        ? item.residual_converged
                          ? " · converged"
                          : item.user_stopped_kept
                            ? " · stopped (last state kept, not converged)"
                            : " · not converged"
                        : ""}
                    </td>
                    <td>{item.stale ? `Stale: ${formatStaleReasons(item.stale_reasons)}` : "Current"}</td>
                    <td>{item.mesh_run_id.slice(0, 8)}</td>
                    <td>
                      {canStop(item.state) || item.state === "stopping" ? (
                        <>
                          <button
                            type="button"
                            disabled={item.state === "stopping" && item.stop_mode !== "keep_last_state"}
                            onClick={() => void stopRun(item.run_id)}
                          >
                            {item.state === "stopping" && item.stop_mode !== "keep_last_state" ? "Stopping…" : "Stop"}
                          </button>{" "}
                          {item.solver_mode !== "twoPhaseEulerFoam" ? (
                            <button
                              type="button"
                              disabled={item.state === "stopping" || item.state === "queued"}
                              onClick={() => void stopRun(item.run_id, true)}
                            >
                              {item.state === "stopping" ? "Stopping…" : "Ferma e tieni l'ultimo stato"}
                            </button>
                          ) : null}
                        </>
                      ) : null}{" "}
                      <button
                        type="button"
                        aria-pressed={selectedRunId === item.run_id}
                        onClick={() => setSelectedRunId(item.run_id)}
                      >
                        Evidence
                      </button>{" "}
                      <button type="button" onClick={() => setLogRunId(item.run_id)}>
                        Logs
                      </button>{" "}
                      <button type="button" onClick={() => handleEditAndRerun(item)}>
                        Edit &amp; Rerun
                      </button>
                      {item.state === "finished" && item.solver_mode !== "twoPhaseEulerFoam" && item.final_time ? (
                        <>
                          {" "}
                          <button
                            type="button"
                            disabled={repostBusyRunId === item.run_id}
                            onClick={() => void handleRepostprocess(item)}
                          >
                            {repostBusyRunId === item.run_id ? "Rieseguo…" : "Riesegui post-processo 3D"}
                          </button>
                        </>
                      ) : null}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        {logRunId ? (
          <section className={`solver-console solver-console--${logRun?.state ?? "unknown"}`} aria-label="Generic CFD run console">
            <header>
              <strong>Run {logRunId.slice(0, 8)}</strong>
              {logRun ? (
                <span role="status" aria-live="polite" className="solver-console-state">
                  {runStateText(logRun)}
                </span>
              ) : null}
              {logRun && (canStop(logRun.state) || logRun.state === "stopping") ? (
                <button
                  type="button"
                  className="solver-stop"
                  disabled={logRun.state === "stopping"}
                  onClick={() => void stopRun(logRun.run_id)}
                >
                  {logRun.state === "stopping" ? "Stopping…" : "Stop"}
                </button>
              ) : null}
            </header>
            {consoleError ? (
              <p role="alert" className="design-project__error">
                {consoleError}
              </p>
            ) : null}
            {logRun?.solver_mode === "twoPhaseEulerFoam" && consoleState.progress ? (
              <p role="status" aria-label="Live two-phase progress">
                Time {formatObservableValue(consoleState.progress.time_s)} s · Courant max{" "}
                {formatObservableValue(consoleState.progress.courant_max) || "pending"} · gas fraction min/max{" "}
                {formatObservableValue(consoleState.progress.alpha_min) || "pending"} /{" "}
                {formatObservableValue(consoleState.progress.alpha_max) || "pending"}
              </p>
            ) : null}
            {residualRows.length ? (
              <div style={TABLE_SCROLL}>
                <table className="design-project__table" aria-label="Live residuals per field">
                  <caption>Latest residual per field{logLive ? " (live)" : ""}</caption>
                  <thead>
                    <tr>
                      <th>Field</th>
                      <th>Iteration</th>
                      <th>Initial</th>
                      <th>Final</th>
                    </tr>
                  </thead>
                  <tbody>
                    {residualRows.map((row) => (
                      <tr key={row.field}>
                        <td>{row.field}</td>
                        <td>{row.iteration}</td>
                        <td>{fmtResidual(row.initial)}</td>
                        <td>{fmtResidual(row.final)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : logLive ? (
              <p className="draft-hint">Waiting for the first solver iteration…</p>
            ) : null}
            {notice ? <p role="status">{notice}</p> : null}
            <details open aria-label="Generic CFD run log">
              <summary>
                Log of {logRunId.slice(0, 8)}
                {logLive ? " · refreshing while the run is active" : ""}
              </summary>
              <pre style={{ maxHeight: "16rem", overflow: "auto", whiteSpace: "pre-wrap" }}>
                {consoleState.lines.length
                  ? consoleState.lines.map((entry) => `${entry.stream}: ${entry.line.replace(/\r?\n$/, "")}`).join("\n")
                  : logLive
                    ? "Waiting for output…"
                    : "No log lines."}
              </pre>
            </details>
          </section>
        ) : null}

        {runDetail && runDetail.run_id === selectedRunId ? (
          <GenericCfdRunEvidence
            run={runDetail}
            repostBusy={repostBusyRunId === runDetail.run_id}
            onEditAndRerun={handleEditAndRerun}
            onRepostprocess={(r) => void handleRepostprocess(r)}
          />
        ) : null}
      </section>

      <CfdLightHistorySection
        projectId={projectId}
        versionId={versionId}
        component={component}
        flowRuns={runs}
        meshSetup={meshSetup}
        anyRunActive={live}
        onChanged={onChanged}
      />
    </div>
  );
}
