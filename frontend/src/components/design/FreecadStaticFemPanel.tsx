import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { getWorkspaceMaterials, type MaterialCard } from "../../api/materials";
import { StudioApiError } from "../../api/studio";
import {
  confirmFemProposal,
  dismissFemProposal,
  femRunAnalysisUrl,
  getFemContract,
  getFemInspection,
  getFemProposal,
  getFemRun,
  getFemSetup,
  getFemStatus,
  inspectFemPart,
  listFemFiles,
  listFemRuns,
  putFemSetup,
  startFemRun,
  undoFemSetup,
  type FemConstraint,
  type FemContract,
  type FemField,
  type FemFile,
  type FemInspection,
  type FemOverride,
  type FemProposal,
  type FemRun,
  type FemRunSummary,
  type FemSetup,
  type FemSource,
  type FemStatus,
  type FemValues,
} from "../../api/freecadFem";
import NumericInput from "../ui/NumericInput";

export interface FreecadStaticFemPanelProps {
  workspaceId: string;
}

const SOURCE_LABEL: Record<FemSource, string> = {
  default: "predefinito",
  local_model: "assistente",
  user: "utente",
  chat: "chat",
};

const FIELD_LABEL: Record<string, string> = {
  material_id: "Materiale (libreria Materiali)",
  fixed: "Vincoli fissi",
  forces: "Forze",
  pressures: "Pressioni",
  self_weight_enabled: "Peso proprio",
  gravity_m_s2: "Gravità (x, y, z)",
  mesh_max_length_mm: "Dimensione massima mesh",
  mesh_min_length_mm: "Dimensione minima mesh",
  mesh_element_order: "Ordine degli elementi",
  mesh_algorithm_2d: "Algoritmo mesh 2D",
  mesh_algorithm_3d: "Algoritmo mesh 3D",
  solver_matrix_type: "Solutore matriciale",
  solver_cpus: "CPU del solutore",
  solver_timeout_s: "Tempo massimo del solutore",
};

const SECTION_TITLE: Record<string, string> = {
  material: "Materiale",
  constraints: "Vincoli e carichi",
  mesh: "Mesh",
  solver: "Solutore",
};

type Row = { faces: string; magnitude: string; direction: [string, string, string]; reversed: boolean };
type Draft = string | boolean | string[] | Row[];

const emptyRow = (): Row => ({ faces: "", magnitude: "", direction: ["0", "0", "-1"], reversed: false });

function magnitudeKey(name: string): "magnitude_n" | "magnitude_mpa" | null {
  if (name === "forces") return "magnitude_n";
  if (name === "pressures") return "magnitude_mpa";
  return null;
}

function toRows(name: string, value: unknown): Row[] {
  const key = magnitudeKey(name);
  return (Array.isArray(value) ? (value as FemConstraint[]) : []).map((entry) => ({
    faces: entry.faces.map((ref) => ref.face).join(", "),
    magnitude: key ? String(entry[key] ?? "") : "",
    direction: (entry.direction ?? [0, 0, -1]).map(String) as [string, string, string],
    reversed: entry.reversed === true,
  }));
}

function fromRows(name: string, rows: Row[]): FemConstraint[] {
  const key = magnitudeKey(name);
  return rows.map((row) => ({
    faces: row.faces.split(/[\s,;]+/).filter(Boolean).map((token) => ({ face: Number(token) })),
    ...(key ? { [key]: Number(row.magnitude) } : {}),
    ...(name === "forces" ? { direction: row.direction.map(Number) } : {}),
    ...(key ? { reversed: row.reversed } : {}),
  }));
}

function toDraft(name: string, field: FemField, value: unknown): Draft {
  if (field.kind === "constraint_list") return toRows(name, value);
  if (field.kind === "bool") return value === true;
  if (field.kind === "real3") return (Array.isArray(value) ? value : [0, 0, 0]).map(String);
  return value === null || value === undefined ? "" : String(value);
}

function fromDraft(name: string, field: FemField, draft: Draft): unknown {
  if (field.kind === "constraint_list") return fromRows(name, draft as Row[]);
  if (field.kind === "bool") return draft === true;
  if (field.kind === "real3") return (draft as string[]).map(Number);
  if (field.kind === "real" || field.kind === "int") return Number(draft);
  if (field.kind === "enum") return (field.choices ?? []).find((choice) => String(choice) === draft);
  return String(draft).trim() === "" ? null : String(draft).trim();
}

function canonical(name: string, field: FemField, value: unknown): string {
  return JSON.stringify(fromDraft(name, field, toDraft(name, field, value)));
}

function fmt(value: number | null | undefined, unit: string, digits = 4): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "manca il dato";
  const abs = Math.abs(value);
  const text = abs !== 0 && (abs >= 1e5 || abs < 1e-3) ? value.toExponential(3) : value.toFixed(digits);
  return `${text} ${unit}`.trim();
}

function fmtVec(values: number[] | null | undefined, unit: string): string {
  return values && values.length === 3 ? `(${values.map((v) => fmt(v, "", 3)).join(", ")}) ${unit}`.trim() : "manca il dato";
}

function runBadgeTone(status: string, verdict: string | null): string {
  if (status === "completed") {
    if (verdict === "pass") return "pass";
    if (verdict === "warning") return "warning";
    return "not_evaluated";
  }
  if (status === "running") return "warning";
  return "fail";
}

function runStatusLabel(status: string, verdict: string | null): string {
  if (status === "completed") return `completata: ${verdict ?? "manca il dato"}`;
  if (status === "interrupted") return "interrotta";
  if (status === "running") return "in corso";
  return "fallita";
}

function runListVerdict(item: FemRunSummary): string {
  if (item.status === "completed") return item.verdict ?? "";
  if (item.status === "interrupted") return "interrotta";
  if (item.status === "running") return "in corso";
  return "fallita";
}

function meshElementTypeLabel(mesh: Record<string, unknown>): string {
  if (typeof mesh.element_type === "string" && mesh.element_type.trim()) return mesh.element_type;
  if (mesh.element_order === 2) return "C3D10 (2° ordine)";
  if (mesh.element_order === 1) return "C3D4 (1° ordine)";
  return "manca il dato";
}

function SourceBadge({ source }: Readonly<{ source: FemSource | undefined }>) {
  const value = source ?? "default";
  return (
    <span className={`check-badge fem-source fem-source--${value}`} data-fem-source={value}>
      {SOURCE_LABEL[value]}
    </span>
  );
}

function proposalSummary(proposal: FemProposal): string {
  const values = proposal.setup_values;
  const count = (name: string) => (Array.isArray(values[name]) ? (values[name] as unknown[]).length : 0);
  return [
    `Solido: ${proposal.object_name ?? "automatico"}`,
    `Materiale: ${proposal.material.name}`,
    `vincoli fissi: ${count("fixed")}`,
    `forze: ${count("forces")}`,
    `pressioni: ${count("pressures")}`,
    `peso proprio: ${values.self_weight_enabled ? "sì" : "no"}`,
    `mesh max ${shown(values.mesh_max_length_mm)} mm, ordine ${shown(values.mesh_element_order)}`,
    `solutore ${shown(values.solver_matrix_type)}, ${shown(values.solver_cpus)} CPU, timeout ${shown(values.solver_timeout_s)} s`,
  ].join("; ");
}

function shown(value: unknown): string {
  return typeof value === "string" ? value : JSON.stringify(value);
}

export default function FreecadStaticFemPanel({ workspaceId }: Readonly<FreecadStaticFemPanelProps>) {
  const [status, setStatus] = useState<FemStatus | null>(null);
  const [contract, setContract] = useState<FemContract | null>(null);
  const [files, setFiles] = useState<FemFile[]>([]);
  const [fileSha, setFileSha] = useState("");
  const [objectName, setObjectName] = useState("");
  const [materials, setMaterials] = useState<MaterialCard[]>([]);
  const [setup, setSetup] = useState<FemSetup | null>(null);
  const [setupCorrupt, setSetupCorrupt] = useState(false);
  const [draft, setDraft] = useState<Record<string, Draft>>({});
  const [inspection, setInspection] = useState<FemInspection | null>(null);
  const [overrides, setOverrides] = useState<FemOverride[]>([]);
  const [proposal, setProposal] = useState<FemProposal | null>(null);
  const [runs, setRuns] = useState<FemRunSummary[]>([]);
  const [activeRun, setActiveRun] = useState<FemRun | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const activeWorkspace = useRef(workspaceId);
  const activeFileSha = useRef(fileSha);
  const contextSeq = useRef(0);
  const runSeq = useRef(0);

  activeWorkspace.current = workspaceId;
  activeFileSha.current = fileSha;

  const fail = (cause: unknown) => setError(cause instanceof Error ? cause.message : "Operazione non riuscita.");

  const loadRuns = useCallback(async (targetWorkspace = workspaceId) => {
    try {
      const nextRuns = await listFemRuns(targetWorkspace);
      if (activeWorkspace.current === targetWorkspace) {
        setRuns(nextRuns);
      }
    } catch {
      // The run list is best effort; a failed run is still shown from its own response.
    }
  }, [workspaceId]);

  const applySetup = useCallback((next: FemSetup, fields: FemContract) => {
    setSetup(next);
    setSetupCorrupt(false);
    setDraft(Object.fromEntries(Object.entries(fields.editable).map(([name, field]) => [name, toDraft(name, field, next.values[name])])));
  }, []);

  useEffect(() => {
    const targetWorkspace = workspaceId;
    const seq = ++contextSeq.current;
    runSeq.current += 1;

    setStatus(null);
    setContract(null);
    setFiles([]);
    setFileSha("");
    setObjectName("");
    setMaterials([]);
    setSetup(null);
    setSetupCorrupt(false);
    setDraft({});
    setInspection(null);
    setOverrides([]);
    setProposal(null);
    setRuns([]);
    setActiveRun(null);
    setBusy(null);
    setError(null);

    void (async () => {
      try {
        const [nextStatus, nextContract, nextFiles, nextProposal] = await Promise.all([
          getFemStatus(targetWorkspace),
          getFemContract(targetWorkspace),
          listFemFiles(targetWorkspace),
          getFemProposal(targetWorkspace),
        ]);
        if (contextSeq.current !== seq || activeWorkspace.current !== targetWorkspace) return;
        setStatus(nextStatus);
        setContract(nextContract);
        setFiles(nextFiles);
        setProposal(nextProposal);
        setFileSha((previous) =>
          nextFiles.some((file) => file.file_sha256 === previous)
            ? previous
            : (nextProposal?.file_sha256 ?? nextFiles[0]?.file_sha256 ?? ""),
        );
      } catch (cause) {
        if (contextSeq.current !== seq || activeWorkspace.current !== targetWorkspace) return;
        fail(cause);
      }
      try {
        const nextMaterials = (await getWorkspaceMaterials(targetWorkspace)).materials;
        if (contextSeq.current !== seq || activeWorkspace.current !== targetWorkspace) return;
        setMaterials(nextMaterials);
      } catch {
        // The material list only fails on an unreachable workspace; the run reports a missing material itself.
      }
      if (contextSeq.current === seq && activeWorkspace.current === targetWorkspace) {
        await loadRuns(targetWorkspace);
      }
    })();
  }, [workspaceId, loadRuns]);

  useEffect(() => {
    setSetup(null);
    setSetupCorrupt(false);
    setDraft({});
    setInspection(null);
    setOverrides([]);
    setObjectName("");
    setError(null);

    if (!fileSha || !contract) {
      return;
    }
    const targetWorkspace = workspaceId;
    const targetSha = fileSha;
    let cancelled = false;
    void (async () => {
      try {
        const nextSetup = await getFemSetup(targetWorkspace, targetSha);
        if (cancelled || activeWorkspace.current !== targetWorkspace) return;
        const nextInspection = await getFemInspection(targetWorkspace, targetSha).catch(() => null);
        if (cancelled || activeWorkspace.current !== targetWorkspace) return;
        applySetup(nextSetup, contract);
        setInspection(nextInspection);
        setObjectName(
          nextInspection?.object ?? (nextInspection?.solids?.length === 1 ? nextInspection.solids[0].object : ""),
        );
        setOverrides(
          (nextInspection as (FemInspection & { parameter_overrides?: FemOverride[] }) | null)?.parameter_overrides?.map(
            ({ alias, expression }) => ({ alias, expression }),
          ) ?? [],
        );
      } catch (cause) {
        if (cancelled || activeWorkspace.current !== targetWorkspace) return;
        setSetup(null);
        setDraft({});
        setInspection(null);
        setOverrides([]);
        setObjectName("");
        setSetupCorrupt(cause instanceof StudioApiError && cause.code === "FREECAD_FEM_SETUP_CORRUPT");
        fail(cause);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [workspaceId, fileSha, contract, applySetup]);

  const dirtyFields = useMemo(() => {
    if (!contract || !setup) return [] as string[];
    return Object.entries(contract.editable)
      .filter(([name, field]) => name in draft && JSON.stringify(fromDraft(name, field, draft[name])) !== canonical(name, field, setup.values[name]))
      .map(([name]) => name);
  }, [contract, setup, draft]);

  const cleanOverrides = overrides.filter((item) => item.alias.trim() && item.expression.trim());
  const selectedObject =
    objectName.trim() ||
    inspection?.object ||
    (inspection?.solids?.length === 1 ? inspection.solids[0].object : "") ||
    null;

  const run = async (action: () => Promise<FemRun>, label: string) => {
    const targetWorkspace = workspaceId;
    const seq = ++runSeq.current;
    setBusy(label);
    setError(null);
    try {
      const nextRun = await action();
      if (activeWorkspace.current !== targetWorkspace || runSeq.current !== seq) return;
      setActiveRun(nextRun);
      setProposal(null);
    } catch (cause) {
      if (activeWorkspace.current !== targetWorkspace) return;
      fail(cause);
      const nextProposal = await getFemProposal(targetWorkspace).catch(() => null);
      if (activeWorkspace.current === targetWorkspace) {
        setProposal(nextProposal);
      }
    } finally {
      if (activeWorkspace.current === targetWorkspace) {
        setBusy(null);
        await loadRuns(targetWorkspace);
      }
    }
  };

  const saveSettings = async () => {
    if (!contract) return;
    const targetWorkspace = workspaceId;
    const targetSha = fileSha;
    setBusy("save");
    setError(null);
    try {
      const patch: FemValues = Object.fromEntries(dirtyFields.map((name) => [name, fromDraft(name, contract.editable[name], draft[name])]));
      const saved = await putFemSetup(targetWorkspace, targetSha, patch);
      if (activeWorkspace.current !== targetWorkspace || activeFileSha.current !== targetSha) return;
      applySetup(saved, contract);
    } catch (cause) {
      if (activeWorkspace.current === targetWorkspace && activeFileSha.current === targetSha) fail(cause);
    } finally {
      if (activeWorkspace.current === targetWorkspace) setBusy(null);
    }
  };

  const resetCorruptSetup = async () => {
    if (!contract || !fileSha) return;
    const targetWorkspace = workspaceId;
    const targetSha = fileSha;
    setBusy("reset");
    setError(null);
    try {
      const defaults: FemValues = Object.fromEntries(
        Object.entries(contract.editable).map(([name, field]) => [name, field.default]),
      );
      const saved = await putFemSetup(targetWorkspace, targetSha, defaults);
      if (activeWorkspace.current !== targetWorkspace || activeFileSha.current !== targetSha) return;
      applySetup(saved, contract);
      const nextInspection = await getFemInspection(targetWorkspace, targetSha).catch(() => null);
      if (activeWorkspace.current !== targetWorkspace || activeFileSha.current !== targetSha) return;
      setInspection(nextInspection);
      setObjectName(
        nextInspection?.object ?? (nextInspection?.solids?.length === 1 ? nextInspection.solids[0].object : ""),
      );
    } catch (cause) {
      if (activeWorkspace.current === targetWorkspace && activeFileSha.current === targetSha) fail(cause);
    } finally {
      if (activeWorkspace.current === targetWorkspace) setBusy(null);
    }
  };

  const undoChat = async () => {
    if (!contract || !setup?.undo_token) return;
    const targetWorkspace = workspaceId;
    const targetSha = fileSha;
    setBusy("undo");
    setError(null);
    try {
      const restored = await undoFemSetup(targetWorkspace, targetSha, setup.undo_token);
      if (activeWorkspace.current !== targetWorkspace || activeFileSha.current !== targetSha) return;
      applySetup(restored, contract);
    } catch (cause) {
      if (activeWorkspace.current === targetWorkspace && activeFileSha.current === targetSha) fail(cause);
    } finally {
      if (activeWorkspace.current === targetWorkspace) setBusy(null);
    }
  };

  const inspectPart = async () => {
    const targetWorkspace = workspaceId;
    const targetSha = fileSha;
    setBusy("inspect");
    setError(null);
    try {
      const nextInspection = await inspectFemPart(targetWorkspace, targetSha, cleanOverrides, selectedObject);
      if (activeWorkspace.current !== targetWorkspace || activeFileSha.current !== targetSha) return;
      setInspection(nextInspection);
      setObjectName(
        nextInspection.object ?? (nextInspection.solids?.length === 1 ? nextInspection.solids[0].object : objectName),
      );
    } catch (cause) {
      if (activeWorkspace.current === targetWorkspace && activeFileSha.current === targetSha) fail(cause);
    } finally {
      if (activeWorkspace.current === targetWorkspace) setBusy(null);
    }
  };

  const selectRun = async (runId: string) => {
    const targetWorkspace = workspaceId;
    const seq = ++runSeq.current;
    try {
      const detail = await getFemRun(targetWorkspace, runId);
      if (runSeq.current !== seq || activeWorkspace.current !== targetWorkspace) return;
      setActiveRun(detail);
    } catch (cause) {
      if (runSeq.current !== seq || activeWorkspace.current !== targetWorkspace) return;
      fail(cause);
    }
  };

  const setDraftField = (name: string, value: Draft) => setDraft((previous) => ({ ...previous, [name]: value }));
  const ready = status?.ready === true;
  const confirmBlock = !proposal
    ? null
    : proposal.file_sha256 !== fileSha
      ? "La proposta riguarda un'altra parte: selezionala per confermare."
      : dirtyFields.length > 0
        ? "Hai modifiche non salvate: salvale o annullale prima di confermare."
        : null;
  const canConfirm = ready && busy === null && confirmBlock === null;
  const canRun = ready && !!fileSha && !setupCorrupt && dirtyFields.length === 0 && busy === null;
  const results = activeRun?.results ?? null;

  const renderScalar = (name: string, field: FemField) => {
    const value = draft[name];
    const label = FIELD_LABEL[name] ?? name;
    const hint = `${field.domain}${field.unit ? ` (${field.unit})` : ""}`;
    if (field.kind === "bool") {
      return <input type="checkbox" aria-label={label} checked={value === true} onChange={(e) => setDraftField(name, e.target.checked)} />;
    }
    if (field.kind === "real3") {
      return (
        <span className="fem-panel__vector">
          {(value as string[]).map((component, index) => (
            <NumericInput
              key={index}
              aria-label={`${label} ${"xyz"[index]}`}
              value={component}
              onValueChange={(text) => setDraftField(name, (value as string[]).map((old, i) => (i === index ? text : old)))}
            />
          ))}
        </span>
      );
    }
    if (field.kind === "enum") {
      return (
        <select aria-label={label} value={String(value)} onChange={(e) => setDraftField(name, e.target.value)}>
          {(field.choices ?? []).map((choice) => (
            <option key={String(choice)} value={String(choice)}>{String(choice)}</option>
          ))}
        </select>
      );
    }
    if (name === "material_id") {
      return (
        <select aria-label={label} value={String(value)} onChange={(e) => setDraftField(name, e.target.value)}>
          <option value="">manca il dato</option>
          {materials.map((card) => (
            <option key={card.material_id} value={card.material_id}>{card.name}</option>
          ))}
          {String(value) && !materials.some((card) => card.material_id === value) ? <option value={String(value)}>{String(value)}</option> : null}
        </select>
      );
    }
    return (
      <NumericInput
        aria-label={label}
        title={hint}
        value={String(value)}
        min={field.minimum}
        max={field.maximum}
        integer={field.kind === "int"}
        onValueChange={(text) => setDraftField(name, text)}
      />
    );
  };

  const renderConstraints = (name: string, field: FemField) => {
    const rows = draft[name] as Row[];
    const update = (index: number, patch: Partial<Row>) => setDraftField(name, rows.map((row, i) => (i === index ? { ...row, ...patch } : row)));
    const label = FIELD_LABEL[name] ?? name;
    return (
      <div className="fem-panel__constraints">
        {rows.map((row, index) => (
          <div key={index} className="fem-panel__constraint">
            <input
              aria-label={`${label}: facce`}
              placeholder="facce, es. 1, 2"
              value={row.faces}
              onChange={(e) => update(index, { faces: e.target.value })}
            />
            {magnitudeKey(name) ? (
              <NumericInput
                aria-label={`${label}: intensità (${field.unit})`}
                value={row.magnitude}
                min={0}
                minExclusive
                onValueChange={(text) => update(index, { magnitude: text })}
              />
            ) : null}
            {name === "forces"
              ? row.direction.map((component, axis) => (
                  <NumericInput
                    key={axis}
                    aria-label={`${label}: direzione ${"xyz"[axis]}`}
                    value={component}
                    onValueChange={(text) => update(index, { direction: row.direction.map((old, i) => (i === axis ? text : old)) as Row["direction"] })}
                  />
                ))
              : null}
            {magnitudeKey(name) ? (
              <label>
                <input type="checkbox" checked={row.reversed} onChange={(e) => update(index, { reversed: e.target.checked })} /> invertita
              </label>
            ) : null}
            <button type="button" onClick={() => setDraftField(name, rows.filter((_, i) => i !== index))}>Rimuovi</button>
          </div>
        ))}
        <button type="button" onClick={() => setDraftField(name, [...rows, emptyRow()])}>Aggiungi {label.toLowerCase()}</button>
      </div>
    );
  };

  const sections = contract
    ? Object.entries(contract.editable).reduce<Record<string, [string, FemField][]>>((acc, entry) => {
        (acc[entry[1].section] ??= []).push(entry);
        return acc;
      }, {})
    : {};

  return (
    <section className="structural-screening fem-panel" aria-label="Analisi statica (FreeCAD)">
      <div className="structural-screening__head">
        <div>
          <h3>Analisi statica (FreeCAD)</h3>
          <p className="design-project__dynamic-intro">
            Analisi strutturale statica di una parte FreeCAD registrata (Gmsh + CalculiX), in <code>mm, N, MPa</code>. Ogni
            impostazione mostra chi l&apos;ha scelta: predefinito, assistente, utente o chat.
          </p>
        </div>
        <div className="fem-panel__status" role="status">
          {status === null ? "Stato di FreeCAD in verifica…" : ready ? (
            <span className="check-badge check-badge--pass" data-fem-ready="true">FreeCAD pronto</span>
          ) : (
            <span className="check-badge check-badge--fail" data-fem-ready="false">FreeCAD non disponibile</span>
          )}
        </div>
      </div>

      {status && !ready ? (
        <p role="alert" className="structural-screening__blocking">
          Analisi non disponibile: {status.message ?? "FreeCAD non è configurato."} <code>{status.code}</code>. Le impostazioni
          restano modificabili, ma l&apos;analisi non può partire.
        </p>
      ) : null}
      {error ? <p role="alert" className="design-project__error">{error}</p> : null}

      {setupCorrupt && contract && fileSha ? (
        <div role="alert" className="structural-screening__blocking" data-fem-setup-corrupt="">
          <p>Le impostazioni salvate per questa parte non sono leggibili e vanno sostituite per intero.</p>
          <button type="button" disabled={busy !== null} onClick={() => void resetCorruptSetup()}>
            {busy === "reset" ? "Ripristino…" : "Ripristina impostazioni predefinite"}
          </button>
        </div>
      ) : null}

      {proposal ? (
        <div className="structural-screening__card fem-panel__proposal" aria-label="Analisi proposta dalla chat">
          <strong>La chat propone di avviare l&apos;analisi</strong>
          <span>
            Parte: {files.find((file) => file.file_sha256 === proposal.file_sha256)?.file_name ?? proposal.file_sha256.slice(0, 12)}
            {proposal.parameter_overrides.length > 0
              ? `; parametri: ${proposal.parameter_overrides.map((item) => `${item.alias} = ${item.expression}`).join(", ")}`
              : ""}
          </span>
          <span data-fem-proposal-setup="">{proposalSummary(proposal)}</span>
          <div>
            <button type="button" disabled={!canConfirm} onClick={() => void run(() => confirmFemProposal(workspaceId, proposal.proposal_id), "run")}>
              Conferma e avvia
            </button>{" "}
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => void dismissFemProposal(workspaceId, proposal.proposal_id).then(() => setProposal(null)).catch(fail)}
            >
              Rifiuta
            </button>
            {confirmBlock ? <span data-fem-proposal-block="">{" "}{confirmBlock}</span> : null}
          </div>
        </div>
      ) : null}

      <fieldset className="structural-screening__fieldset">
        <legend>Parte e parametri</legend>
        {files.length === 0 ? (
          <p>Nessun documento FreeCAD registrato in questo workspace: caricalo da BlueCad e riapri questa sezione.</p>
        ) : (
          <>
            <label>
              Documento FreeCAD{" "}
              <select aria-label="Documento FreeCAD" value={fileSha} disabled={busy !== null} onChange={(e) => setFileSha(e.target.value)}>
                {files.map((file) => (
                  <option key={`${file.file_sha256}:${file.file_name}`} value={file.file_sha256}>{file.file_name}</option>
                ))}
              </select>
            </label>
            <label>
              Solido della parte{" "}
              {inspection?.solids && inspection.solids.length > 0 ? (
                <select
                  aria-label="Solido della parte"
                  value={selectedObject ?? ""}
                  onChange={(e) => setObjectName(e.target.value)}
                >
                  {inspection.solids.map((solid) => (
                    <option key={solid.object} value={solid.object}>
                      {solid.label && solid.label !== solid.object ? `${solid.label} (${solid.object})` : solid.object}
                    </option>
                  ))}
                  {objectName && !inspection.solids.some((solid) => solid.object === objectName) ? (
                    <option value={objectName}>{objectName}</option>
                  ) : null}
                </select>
              ) : (
                <input
                  aria-label="Solido della parte"
                  placeholder="automatico se un solo solido"
                  value={objectName}
                  onChange={(e) => setObjectName(e.target.value)}
                />
              )}
            </label>
          </>
        )}
        <div className="fem-panel__overrides">
          <strong>Parametri nominati della parte</strong>
          <datalist id="fem-aliases">
            {(inspection?.aliases ?? []).map((item) => <option key={item.alias} value={item.alias} />)}
          </datalist>
          {overrides.map((item, index) => (
            <div key={index} className="fem-panel__constraint">
              <input
                aria-label="Nome del parametro"
                list="fem-aliases"
                value={item.alias}
                onChange={(e) => setOverrides(overrides.map((old, i) => (i === index ? { ...old, alias: e.target.value } : old)))}
              />
              <input
                aria-label="Espressione del parametro"
                placeholder="es. 210 mm"
                value={item.expression}
                onChange={(e) => setOverrides(overrides.map((old, i) => (i === index ? { ...old, expression: e.target.value } : old)))}
              />
              <SourceBadge source="user" />
              <button type="button" onClick={() => setOverrides(overrides.filter((_, i) => i !== index))}>Rimuovi</button>
            </div>
          ))}
          <button type="button" onClick={() => setOverrides([...overrides, { alias: "", expression: "" }])}>Aggiungi parametro</button>
          <p className="design-project__dynamic-intro">I parametri valgono per l&apos;ispezione e per l&apos;analisi; il file originale non viene modificato.</p>
        </div>
        <div>
          <button type="button" disabled={!ready || !fileSha || busy !== null} onClick={() => void inspectPart()}>
            {busy === "inspect" ? "Ispezione…" : "Ispeziona la parte"}
          </button>
        </div>
        {inspection ? (
          <table className="fem-panel__faces" aria-label="Facce della parte">
            <thead>
              <tr><th>Faccia</th><th>Tipo</th><th>Area (mm²)</th><th>Baricentro (mm)</th><th>Normale</th></tr>
            </thead>
            <tbody>
              {inspection.faces.map((face) => (
                <tr key={face.face}>
                  <td>{face.face}</td>
                  <td>{face.surface ?? ""}</td>
                  <td>{fmt(face.area_mm2, "", 3)}</td>
                  <td>{fmtVec(face.centroid_mm, "")}</td>
                  <td>{face.normal ? fmtVec(face.normal, "") : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="design-project__dynamic-intro">Ispeziona la parte per elencare le facce da usare in vincoli e carichi.</p>
        )}
      </fieldset>

      {setup && contract ? (
        <form
          aria-label="Impostazioni analisi statica"
          onSubmit={(e) => {
            e.preventDefault();
            void saveSettings();
          }}
        >
          {Object.entries(sections).map(([section, entries]) => (
            <fieldset key={section} className="structural-screening__fieldset">
              <legend>{SECTION_TITLE[section] ?? section}</legend>
              {entries.map(([name, field]) => (
                <div key={name} className="fem-panel__field" data-fem-field={name}>
                  <span className="fem-panel__label">
                    {FIELD_LABEL[name] ?? name}
                    {field.unit ? ` (${field.unit})` : ""}
                  </span>
                  {field.kind === "constraint_list" ? renderConstraints(name, field) : renderScalar(name, field)}
                  <SourceBadge source={setup.sources[name]} />
                  <span className="fem-panel__range">{field.domain}</span>
                </div>
              ))}
            </fieldset>
          ))}
          <div className="fem-panel__actions">
            <button type="submit" disabled={dirtyFields.length === 0 || busy !== null}>Salva impostazioni</button>
            <button
              type="button"
              disabled={dirtyFields.length === 0 || busy !== null}
              onClick={() => {
                if (setup && contract) {
                  applySetup(setup, contract);
                  setError(null);
                }
              }}
            >
              Annulla modifiche
            </button>
            {setup.undo_token ? (
              <>
                <button type="button" disabled={busy !== null} onClick={() => void undoChat()}>Annulla modifica della chat</button>
                <span data-fem-undo-note="">Si può annullare solo l&apos;ultima modifica della chat.</span>
              </>
            ) : null}
            <button type="button" disabled={!canRun} onClick={() => void run(() => startFemRun(workspaceId, fileSha, cleanOverrides, selectedObject), "run")}>
              {busy === "run" ? "Analisi in corso…" : "Avvia analisi"}
            </button>
            {dirtyFields.length > 0 ? <span>Salva le modifiche prima di avviare l&apos;analisi.</span> : null}
          </div>
        </form>
      ) : null}

      {contract ? (
        <details className="structural-screening__details">
          <summary>Impostazioni non ancora modificabili ({Object.keys(contract.not_yet_editable).length})</summary>
          <ul className="structural-screening__gates">
            {Object.entries(contract.not_yet_editable).map(([name, reason]) => (
              <li key={name}>
                <strong>{name}</strong>: {reason}
              </li>
            ))}
          </ul>
        </details>
      ) : null}

      {activeRun ? (
        <div key={activeRun.run_id} className="structural-screening__card" aria-label="Risultati analisi statica" data-fem-run-status={activeRun.status}>
          <div className="structural-screening__card-head">
            <strong>
              Analisi {activeRun.run_id}
              {activeRun.object_name ? ` (${activeRun.object_name})` : ""}
            </strong>
            <span className={`check-badge check-badge--${runBadgeTone(activeRun.status, activeRun.verdict)}`}>
              {runStatusLabel(activeRun.status, activeRun.verdict)}
            </span>
          </div>
          {activeRun.analysis_file ? (
            <p>
              <a href={femRunAnalysisUrl(workspaceId, activeRun.run_id)} download>
                Scarica analysis.FCStd
              </a>
            </p>
          ) : null}
          {activeRun.errors.length > 0 ? (
            <ul role="alert" className="structural-screening__blocking">
              {activeRun.errors.map((item, index) => (
                <li key={index}><code>{item.code}</code>: {item.message}</li>
              ))}
            </ul>
          ) : null}
          {results ? (
            <dl className="fem-panel__results">
              <dt>Spostamento massimo</dt>
              <dd>{fmt(results.max_displacement.value_mm, "mm")} in {fmtVec(results.max_displacement.location_mm, "mm")}</dd>
              <dt>Von Mises massima</dt>
              <dd>{fmt(results.max_von_mises.value_mpa, "MPa")} in {fmtVec(results.max_von_mises.location_mm, "mm")}</dd>
              <dt>Reazioni vincolari</dt>
              <dd>
                forza {fmtVec(results.reactions.total_force_n, "N")}; momento {fmtVec(results.reactions.total_moment_n_mm, "N·mm")}
                {results.reactions.per_constraint.length > 0 ? (
                  <ul>
                    {results.reactions.per_constraint.map((item, index) => (
                      <li key={`${item.set}-${index}`}>
                        <code>{item.set}</code>: forza {fmtVec(item.force_n, "N")}
                        {item.moment_n_mm ? `; momento ${fmtVec(item.moment_n_mm, "N·mm")}` : ""}
                        {item.shared_nodes_counted_earlier ? ` (${item.shared_nodes_counted_earlier} nodi condivisi già contati)` : ""}
                      </li>
                    ))}
                  </ul>
                ) : null}
              </dd>
              <dt>Controllo di equilibrio</dt>
              <dd>
                <span className={`check-badge check-badge--${results.equilibrium.status === "ok" ? "pass" : results.equilibrium.status}`}>
                  {results.equilibrium.status}
                </span>{" "}
                {results.equilibrium.residual_relative !== null
                  ? `residuo ${(results.equilibrium.residual_relative * 100).toFixed(4)} %`
                  : `non valutato: ${results.equilibrium.reason ?? "manca il dato"}`}
              </dd>
              <dt>Mesh e qualità</dt>
              <dd>
                {typeof results.mesh.nodes === "number" ? `${results.mesh.nodes} nodi` : "nodi: manca il dato"},{" "}
                {typeof results.mesh.volumes === "number" ? `${results.mesh.volumes} elementi` : "elementi: manca il dato"}{" "}
                ({meshElementTypeLabel(results.mesh)}) — qualità {results.mesh.quality.status}:{" "}
                {fmt(results.mesh.quality.min_quality, "", 3)} (limite {results.mesh.quality.limit})
              </dd>
              <dt>Utilizzo rispetto allo snervamento</dt>
              <dd>{results.utilisation.value !== null ? `${(results.utilisation.value * 100).toFixed(1)} %` : (results.utilisation.reason ?? "manca il dato")}</dd>
            </dl>
          ) : null}
          <details className="structural-screening__details">
            <summary>Impostazioni di questa analisi (confronto con quelle attuali)</summary>
            <table aria-label="Impostazioni dell'analisi">
              <thead>
                <tr><th>Impostazione</th><th>Valore usato</th><th>Sorgente</th><th>Valore attuale</th></tr>
              </thead>
              <tbody>
                {Object.entries(activeRun.settings.values).map(([name, value]) => {
                  const current = setup?.values[name];
                  return (
                    <tr key={name} className={current !== undefined && shown(current) !== shown(value) ? "is-changed" : undefined}>
                      <td>{FIELD_LABEL[name] ?? name}</td>
                      <td><code>{shown(value)}</code></td>
                      <td><SourceBadge source={activeRun.settings.sources[name]} /></td>
                      <td>{activeRun.file_sha256 === fileSha && current !== undefined ? <code>{shown(current)}</code> : "—"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {activeRun.fixed_native_settings && Object.keys(activeRun.fixed_native_settings).length > 0 ? (
              <div data-fem-fixed-native="">
                <strong>Impostazioni native fissate</strong>
                <ul>
                  {Object.entries(activeRun.fixed_native_settings).map(([key, value]) => (
                    <li key={key}>
                      <code>{key}</code>: <code>{shown(value)}</code>
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
            <div data-fem-tools="">
              <strong>Versioni e hash degli strumenti</strong>
              <ul>
                <li>
                  FreeCAD: {activeRun.freecad_version ?? "manca il dato"}
                  {activeRun.tools?.freecad?.runtime_sha256 ? <> (<code>{activeRun.tools.freecad.runtime_sha256.slice(0, 12)}</code>)</> : null}
                </li>
                {Object.entries(activeRun.tools ?? {})
                  .filter(([name]) => name !== "freecad")
                  .map(([name, info]) => (
                    <li key={name}>
                      <code>{name}</code>: {info.version ?? "manca il dato"}
                      {info.sha256 ? <> (<code>{info.sha256.slice(0, 12)}</code>)</> : null}
                    </li>
                  ))}
                {activeRun.worker_sha256 ? (
                  <li>
                    worker: <code>{activeRun.worker_sha256.slice(0, 12)}</code>
                  </li>
                ) : null}
              </ul>
            </div>
            {activeRun.parameter_overrides.length > 0 ? (
              <p>
                Parametri: {activeRun.parameter_overrides.map((item) => `${item.alias} = ${item.expression} (${item.source})`).join(", ")}
              </p>
            ) : null}
          </details>
          <details className="structural-screening__details" open={activeRun.status === "failed" || activeRun.status === "interrupted"}>
            <summary>Log del solutore</summary>
            <pre className="fem-panel__log">{activeRun.log || "Nessun log."}</pre>
          </details>
        </div>
      ) : null}

      {runs.length > 0 ? (
        <ul className="design-project__run-list" aria-label="Analisi precedenti">
          {runs.map((item) => (
            <li key={item.run_id}>
              <button
                type="button"
                className={`design-project__run-item ${activeRun?.run_id === item.run_id ? "is-active" : ""}`}
                onClick={() => void selectRun(item.run_id)}
              >
                <span className="run-id">{item.run_id}</span>
                <span className="run-verdict">{runListVerdict(item)}</span>
                <span className="run-time">{item.created_at ? new Date(item.created_at).toLocaleString() : ""}</span>
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
