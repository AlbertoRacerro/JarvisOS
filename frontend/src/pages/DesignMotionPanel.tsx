import { useCallback, useEffect, useRef, useState } from "react";
import { motionInputs } from "../components/space3d/space3dLogic";
import { designTarget } from "../app/designTargets";
import {
  createBenchRun,
  getBenchRun,
  listBenchRuns,
  type BenchCheck,
  type BenchOutput,
  type BenchRunDetail,
  type BenchRunRow,
} from "../api/benchRuns";
import { environmentApi } from "../components/environment/api";
import type { Profile, ProfileValues } from "../components/environment/types";
import type { DesignComponent } from "../api/designProject";
import NumericInput from "../components/ui/NumericInput";
import { DesignStatus } from "../components/design/DesignStatus";
import StructuralScreeningSection from "../components/design/StructuralScreeningSection";
import {
  deriveMotionDefaults,
  type MotionDefaults,
  type ProvenanceSource,
} from "../components/design/physicsHandoff";

export interface DesignMotionPanelProps {
  workspaceId: string;
  selectedComponent?: DesignComponent | null;
  /** The result on screen, drawn on the part by the 3D view. */
  onResult?(outputs: BenchOutput[] | null): void;
}

const EVALUATOR_ID = "marine.rigid_body_waves";
const FIELDS: ReadonlyArray<readonly [keyof MotionDefaults, string, string, number, number]> = [
  ["wave_amplitude_m", "Ampiezza dell'onda", "m", 0.01, 50], ["wave_period_s", "Periodo dell'onda", "s", 0.5, 60],
  ["mass_kg", "Massa della struttura", "kg", 1, 1e10], ["waterplane_area_m2", "Area di galleggiamento", "m²", 0.1, 1e6],
  ["gm_pitch_m", "Altezza metacentrica", "m", 0.01, 100], ["pitch_inertia_kg_m2", "Inerzia al beccheggio", "kg·m²", 1, 1e15],
  ["mooring_kx_n_m", "Rigidezza dell'ormeggio", "N/m", 0, 1e9], ["damping_surge_n_s_m", "Smorzamento orizzontale", "N·s/m", 0, 1e9],
  ["damping_heave_n_s_m", "Smorzamento verticale", "N·s/m", 0, 1e9]
];
const SOURCE_WORD: Record<ProvenanceSource, string> = { "from Process": "dall'impianto", "from Environment": "dal mare", manual: "a mano" };
const VERDICT_WORD: Readonly<Record<string, string>> = { usable: "utilizzabile", usable_with_warnings: "con avvisi", not_usable: "non utilizzabile", unchecked: "non controllata" };
const CHECK_NAME: Readonly<Record<string, string>> = { FINITE_RESPONSE: "Risultati finiti", POSITIVE_STIFFNESS: "Torna in equilibrio da sola" };
const CHECK_WORD: Readonly<Record<string, string>> = { pass: "a posto", fail: "non a posto", warn: "avviso", not_evaluated: "non provato" };

export default function DesignMotionPanel({
  workspaceId,
  selectedComponent,
  onResult,
}: Readonly<DesignMotionPanelProps>) {
  const [envProfiles, setEnvProfiles] = useState<Profile[]>([]);
  const [selectedProfile, setSelectedProfile] = useState<Profile | null>(null);
  const [profileValues, setProfileValues] = useState<ProfileValues | null>(null);

  // User input values and provenance tracking
  const [edits, setEdits] = useState<Partial<Record<keyof MotionDefaults, number>>>({});
  const [defaults, setDefaults] = useState<MotionDefaults>(() =>
    deriveMotionDefaults(null, null, selectedComponent, {}),
  );

  const [runs, setRuns] = useState<BenchRunRow[]>([]);
  const [activeRun, setActiveRun] = useState<BenchRunDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const initialAutoSelectDone = useRef(false);
  const current = useRef(workspaceId);
  /** The data of a run started here; a saved run keeps only its results. */
  const [ranWith, setRanWith] = useState<{ id: string; inputs: Record<string, number> } | null>(null);

  useEffect(() => {
    initialAutoSelectDone.current = false;
    // Another version: its part must never show the motion computed for the one left behind.
    current.current = workspaceId; setRuns([]); setActiveRun(null); setRanWith(null);
  }, [workspaceId]);

  // Load environment profiles
  useEffect(() => {
    let live = true;
    void environmentApi<Profile[]>(workspaceId, "/profiles")
      .then((items) => {
        if (!live) return;
        setEnvProfiles(items);
        if (items.length > 0) {
          setSelectedProfile(items[0]);
        }
      })
      .catch(() => {
        // Environment profiles optional; fallback to defaults
      });
    return () => {
      live = false;
    };
  }, [workspaceId]);

  // Load values for the selected profile
  useEffect(() => {
    let live = true;
    if (selectedProfile) {
      void environmentApi<ProfileValues>(
        workspaceId,
        `/profiles/${encodeURIComponent(selectedProfile.digest)}?offset=0&limit=5`,
      )
        .then((vals) => {
          if (live) setProfileValues(vals);
        })
        .catch(() => {
          if (live) setProfileValues(null);
        });
    } else {
      setProfileValues(null);
    }
    return () => {
      live = false;
    };
  }, [workspaceId, selectedProfile]);

  // Recalculate defaults when environment or component changes, preserving user edits
  useEffect(() => {
    const next = deriveMotionDefaults(selectedProfile, profileValues, selectedComponent, edits);
    setDefaults(next);
  }, [selectedProfile, profileValues, selectedComponent, edits]);

  // Load existing bench runs for marine.rigid_body_waves
  const reloadRuns = useCallback(async () => {
    try {
      const res = await listBenchRuns(workspaceId);
      if (current.current !== workspaceId) return;
      const motionRuns = res.runs.filter((r) => r.evaluator_id === EVALUATOR_ID);
      setRuns(motionRuns);
      if (motionRuns.length > 0 && !initialAutoSelectDone.current) {
        initialAutoSelectDone.current = true;
        const first = await getBenchRun(workspaceId, motionRuns[0].run_id);
        if (current.current === workspaceId) setActiveRun(first);
      }
    } catch {
      // Best effort load
    }
  }, [workspaceId]);

  useEffect(() => {
    setLoading(true);
    void reloadRuns().finally(() => setLoading(false));
  }, [reloadRuns]);

  useEffect(() => { onResult?.(activeRun?.outputs ?? null); return () => onResult?.(null); }, [activeRun, onResult]);

  const handleFieldChange = (key: keyof MotionDefaults, val: number) => {
    setEdits((prev) => ({ ...prev, [key]: val }));
  };

  const handleRun = async () => {
    setRunning(true);
    setError(null);
    try {
      const inputs: Record<string, number> = {};
      for (const [k, item] of Object.entries(defaults)) {
        inputs[k] = edits[k as keyof MotionDefaults] ?? item.value;
      }
      const result = await createBenchRun(workspaceId, {
        card_id: EVALUATOR_ID,
        inputs,
        options: {},
      });
      if (current.current !== workspaceId) return;
      setRanWith({ id: result.run_id, inputs }); setActiveRun(result);
      await reloadRuns();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Failed to run motion evaluation.");
    } finally {
      setRunning(false);
    }
  };

  const selectRun = async (runId: string) => {
    try {
      const detail = await getBenchRun(workspaceId, runId);
      if (current.current === workspaceId) setActiveRun(detail);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load run details.");
    }
  };

  const used = activeRun ? motionInputs(activeRun.outputs) : null;
  const formValue = (key: keyof MotionDefaults) => edits[key] ?? defaults[key].value;
  const mine = ranWith && activeRun?.run_id === ranWith.id ? ranWith.inputs : null;
  const differs = mine ? (Object.keys(defaults) as (keyof MotionDefaults)[]).some((key) => formValue(key) !== mine[key]) : used ? ([["wave_amplitude_m", used.wave], ["wave_period_s", used.period], ["mooring_kx_n_m", used.stiffness]] as const)
    .some(([key, value]) => Math.abs(value - formValue(key)) > 1e-3 * Math.max(Math.abs(value), 1e-6)) || Object.keys(edits).length > 0 : false;

  const provenanceBadge = (source: ProvenanceSource) => (
    <span className={`design-project__provenance design-project__provenance--${source.toLowerCase().replace(/ /g, "-")}`}>{SOURCE_WORD[source]}</span>
  );

  return (
    <section className="design-project__panel design-project__main design-project__motion" aria-label="Strutture e moto" {...designTarget("design.panel.mechanics")}>
      <div className="design-project__node-head">
        <h2>Onde e ormeggio</h2>
        {activeRun ? <DesignStatus state={activeRun.verdict === "usable" ? "ready" : activeRun.verdict === "not_usable" ? "failed" : "stale"} title={VERDICT_WORD[activeRun.verdict] ?? activeRun.verdict} /> : null}
      </div>
      {error ? <p role="alert" className="design-project__error">{error}</p> : null}

      <form className="design-project__motion-form" onSubmit={(event) => { event.preventDefault(); void handleRun(); }}>
        <div className="design-field-row">
          <label htmlFor="motion-env-profile">Condizioni del mare</label>
          <select id="motion-env-profile" value={selectedProfile?.digest ?? ""}
            onChange={(event) => setSelectedProfile(envProfiles.find((item) => item.digest === event.target.value) ?? null)}>
            {envProfiles.length === 0 ? <option value="">Nessun profilo ambientale</option>
              : envProfiles.map((profile) => <option key={profile.digest} value={profile.digest}>{profile.name}</option>)}
          </select>
        </div>
        {FIELDS.map(([key, label, unit, min, max]) => (
          <div className="design-field-row design-field-row--inline" key={key}>
            <label htmlFor={`motion-${key}`}>{label} <small>{unit}</small></label>
            <NumericInput id={`motion-${key}`} value={String(defaults[key].value)} min={min} max={max} onValueChange={(value) => handleFieldChange(key, Number(value))} />
            {provenanceBadge(defaults[key].source)}
          </div>
        ))}
        <button type="submit" className="ui-button ui-button--primary" disabled={running}>{running ? "Calcolo il moto…" : "Calcola il moto"}</button>
      {differs ? <p className="design-project__hint">Sul pezzo vedi una prova fatta con altri dati: ricalcola per vedere questi.</p> : null}
      </form>

      {activeRun?.checks?.length ? <div className="design-project__motion-checks">
        <h4>Controlli</h4>
        <ul>{activeRun.checks.map((check: BenchCheck) => <li key={check.id} title={check.hint || (check.limit != null ? `limite ${check.limit}` : undefined)}>
          <span>{CHECK_NAME[check.id] ?? check.id.replace(/_/g, " ")}</span><span className={`check-badge check-badge--${check.status}`}>{CHECK_WORD[check.status] ?? check.status}</span></li>)}</ul>
      </div> : null}

      <div className="design-project__motion-history">
        <h4>Prove salvate ({runs.length})</h4>
        {loading && !runs.length ? <p role="status">Cerco le prove…</p> : null}
        <ul className="design-project__runs-list">{runs.map((run) => <li key={run.run_id}>
          <button type="button" title={run.run_id} aria-pressed={activeRun?.run_id === run.run_id} className={`design-project__run-item${activeRun?.run_id === run.run_id ? " is-active" : ""}`} onClick={() => void selectRun(run.run_id)}>
            <span>{run.completed_at ? new Date(run.completed_at).toLocaleString("it-IT", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "in corso"}</span>
            <span>{VERDICT_WORD[run.verdict] ?? run.verdict}</span>
          </button></li>)}</ul>
      </div>

      <details className="design-project__fold"><summary>Resistenza e fatica</summary>
        <StructuralScreeningSection workspaceId={workspaceId} />
      </details>
    </section>
  );
}
