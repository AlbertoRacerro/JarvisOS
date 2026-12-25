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
import { number } from "../components/space3d/space3dLogic";
import NumericInput from "../components/ui/NumericInput";
import { DesignStatus } from "../components/design/DesignStatus";
import FreecadStaticFemPanel from "../components/design/FreecadStaticFemPanel";
import StructuralScreeningSection from "../components/design/StructuralScreeningSection";
import {
  deriveMotionDefaults,
  type MotionDefaults,
  type ProvenanceSource,
} from "../components/design/physicsHandoff";
import "./fluidSetup.css";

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

const runText = (run: BenchRunRow) => [run.completed_at ? new Date(run.completed_at).toLocaleString("it-IT", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "in corso",
  run.verdict === "usable" ? "" : VERDICT_WORD[run.verdict] ?? run.verdict].filter(Boolean).join(" · ");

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

  /** The run on screen gives the starting data, until a sea condition is chosen instead. */
  const [fromSea, setFromSea] = useState(false);

  const initialAutoSelectDone = useRef(false);
  const current = useRef(workspaceId);

  useEffect(() => {
    initialAutoSelectDone.current = false;
    // Another version: its part must never show the motion computed for the one left behind.
    current.current = workspaceId; setRuns([]); setActiveRun(null);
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
        inputs[k] = formValue(k as keyof MotionDefaults) ?? item.value;
      }
      const result = await createBenchRun(workspaceId, {
        card_id: EVALUATOR_ID,
        inputs,
        options: {},
      });
      if (current.current !== workspaceId) return;
      setActiveRun(result); setEdits({}); setFromSea(false);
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
      if (current.current === workspaceId) { setActiveRun(detail); setEdits({}); setFromSea(false); }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load run details.");
    }
  };

  const used = activeRun ? motionInputs(activeRun.outputs) : null;
  const mine = activeRun?.inputs ?? null;
  const round = (value: number) => Number(value.toPrecision(4));
  // A run gives back what it was computed with; from an older one only the wave, its period and the mooring can be read.
  const known: Partial<Record<string, number>> = mine ?? (used ? { wave_amplitude_m: round(used.wave), wave_period_s: round(used.period), mooring_kx_n_m: round(used.stiffness) } : {});
  // Another sea changes the wave and nothing of the float.
  const seaGives = (key: string) => fromSea && (key === "wave_amplitude_m" || key === "wave_period_s");
  function formValue(key: keyof MotionDefaults): number { return edits[key] ?? (seaGives(key) ? undefined : known[key]) ?? defaults[key].value; }
  const changed = (key: keyof MotionDefaults) => known[key] !== undefined && Math.abs(formValue(key) - known[key]!) > 1e-6 * Math.max(Math.abs(known[key]!), 1);
  const partial = Boolean(activeRun) && !mine;
  const differs = partial || FIELDS.some(([key]) => changed(key));

  const field = ([key, label, unit, min, max]: (typeof FIELDS)[number]) => <div className="fluid-setup__field" key={key} data-changed={changed(key) || undefined}>
    <label htmlFor={`motion-${key}`}>{label}</label>
    <span className="fluid-setup__number"><NumericInput id={`motion-${key}`} value={String(formValue(key))} min={min} max={max} onValueChange={(value) => handleFieldChange(key, Number(value))} /><small>{unit}</small></span>
    {changed(key) ? <p>prima {number(known[key]!)}</p> : edits[key] === undefined && (seaGives(key) || known[key] === undefined) && defaults[key].source !== "manual" ? <p>{SOURCE_WORD[defaults[key].source]}</p> : null}
  </div>;

  return (
    <section className="design-project__panel design-project__main design-project__motion" aria-label="Strutture e moto" {...designTarget("design.panel.mechanics")}>
      <div className="design-project__node-head">
        <h2>Onde e ormeggio</h2>
        {activeRun ? <DesignStatus state={activeRun.verdict === "usable" ? "ready" : activeRun.verdict === "not_usable" ? "failed" : "stale"} title={VERDICT_WORD[activeRun.verdict] ?? activeRun.verdict} /> : null}
      </div>
      {error ? <p role="alert" className="design-project__error">{error}</p> : null}

      <form className="fluid-setup" onSubmit={(event) => { event.preventDefault(); void handleRun(); }}>
        {runs.length ? <div className="fluid-setup__runs" role="group" aria-label="Prove salvate">
          <label htmlFor="motion-run">Sul pezzo</label>
          <select id="motion-run" value={activeRun?.run_id ?? ""} onChange={(event) => void selectRun(event.target.value)}>
            {activeRun ? null : <option value="">Scegli…</option>}{runs.map((run) => <option key={run.run_id} value={run.run_id}>{runText(run)}</option>)}</select>
        </div> : loading ? <p role="status">Cerco le prove…</p> : null}
        <h4>{runs.length ? "Nuova prova" : "Prima prova"}</h4>
        {envProfiles.length ? <div className="fluid-setup__field">
          <label htmlFor="motion-env-profile">Mare</label>
          <select id="motion-env-profile" value={fromSea || !Object.keys(known).length ? selectedProfile?.digest ?? "" : ""}
            onChange={(event) => { setSelectedProfile(envProfiles.find((item) => item.digest === event.target.value) ?? null); setFromSea(true); setEdits(({ wave_amplitude_m: _a, wave_period_s: _p, ...rest }) => rest); }}>
            {fromSea || !Object.keys(known).length ? null : <option value="">Onda di questa prova</option>}
            {envProfiles.map((profile) => <option key={profile.digest} value={profile.digest}>{profile.name}</option>)}
          </select>
        </div> : null}
        {FIELDS.slice(0, 2).map(field)}
        {field(FIELDS.find(([key]) => key === "mooring_kx_n_m")!)}
        <details className="fluid-setup__more"><summary><span>Struttura</span><small>{partial ? "da controllare" : `${number(formValue("mass_kg") / 1000)} t`}</small></summary>
          {FIELDS.filter(([key]) => ["mass_kg", "waterplane_area_m2", "gm_pitch_m", "pitch_inertia_kg_m2"].includes(key)).map(field)}</details>
        <details className="fluid-setup__more"><summary><span>Smorzamento</span>{partial ? <small>da controllare</small> : null}</summary>{FIELDS.filter(([key]) => key.startsWith("damping_")).map(field)}</details>
        <div className="fluid-setup__start">
          {partial ? <p>Di questa prova non sono stati salvati struttura e smorzamento: qui sono valori di partenza, controllali.</p> : null}
          <button type="submit" className="fluid-setup__go" disabled={running}>{running ? "Calcolo il moto…" : differs || !activeRun ? "Calcola il moto" : "Rifai uguale"}</button>
        </div>
      </form>

      {activeRun?.checks?.length ? <div className="design-project__motion-checks">
        <h4>Controlli</h4>
        <ul>{activeRun.checks.map((check: BenchCheck) => <li key={check.id} title={check.hint || (check.limit != null ? `limite ${check.limit}` : undefined)}>
          <span>{CHECK_NAME[check.id] ?? check.id.replace(/_/g, " ")}</span><span className={`check-badge check-badge--${check.status}`}>{CHECK_WORD[check.status] ?? check.status}</span></li>)}</ul>
      </div> : null}

      <details className="design-project__fold"><summary>Resistenza e fatica</summary>
        <StructuralScreeningSection workspaceId={workspaceId} />
      </details>

      <details className="design-project__fold"><summary>Analisi statica (FreeCAD)</summary>
        <FreecadStaticFemPanel workspaceId={workspaceId} />
      </details>
    </section>
  );
}
