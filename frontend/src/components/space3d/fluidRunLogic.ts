import type { CfdRun, CfdRunEvents, FluidDomain } from "../../api/designProject";

// A run being computed: what the solver has written so far, how far it is from its target, and how long is left.
export type ResidualPoint = Readonly<{ iteration: number; at: number; fields: Readonly<Record<string, number | null>> }>;
export type Follow = Readonly<{ runId: string | null; cursor: number; points: readonly ResidualPoint[]; lastLine: string | null }>;
export const noFollow = (runId: string | null = null): Follow => ({ runId, cursor: 0, points: [], lastLine: null });

/** One page of events added to what is known; a page of another run changes nothing. */
export function follow(current: Follow, page: CfdRunEvents): Follow {
  if (page.run_id !== current.runId) return current;
  const fresh = page.events.filter((event) => event.seq > current.cursor);
  if (!fresh.length) return current;
  const points = [...current.points];
  let lastLine = current.lastLine;
  for (const event of fresh) {
    if (event.kind === "log") lastLine = event.line.trim() || lastLine;
    else if (event.kind === "residual") points.push({ iteration: event.iteration, at: Date.parse(event.emitted_at), fields: event.initial });
  }
  return { runId: current.runId, cursor: fresh[fresh.length - 1]!.seq, points, lastLine };
}

/** The run converges when every field is under the target, so the slowest one says where it is. */
export const worst = (point: ResidualPoint): number | null => {
  const values = Object.values(point.fields).filter((value): value is number => typeof value === "number" && value > 0);
  return values.length ? Math.max(...values) : null;
};

/** `reaches` is the iteration where the target is met: a past one when it already is, null when the run will not arrive. */
export type Estimate = Readonly<{ seconds: number; reaches: number | null }>;
/**
 * Time left, read from the run itself: how fast the slowest residual has been falling says at which iteration it will
 * be under the target, where the solver stops; a run that will not arrive goes on to the last iteration it may do.
 * `null` until there is enough of the run to say something.
 */
export function timeLeft(points: readonly ResidualPoint[], target: number, maxIterations: number): Estimate | null {
  if (points.length < 20) return null;
  const last = points[points.length - 1]!, recent = points.slice(-Math.max(20, Math.floor(points.length * 0.4)));
  const first = recent[0]!, steps = last.iteration - first.iteration;
  const each = steps > 0 ? (last.at - first.at) / 1000 / steps : NaN;
  if (!Number.isFinite(each) || each < 0) return null;
  const now = worst(last);
  if (now !== null && now <= target) return { seconds: 0, reaches: last.iteration };
  const rows = recent.flatMap((point) => { const value = worst(point); return value === null ? [] : [{ x: point.iteration, y: Math.log10(value) }]; });
  const mx = rows.reduce((sum, row) => sum + row.x, 0) / rows.length, my = rows.reduce((sum, row) => sum + row.y, 0) / rows.length;
  const spread = rows.reduce((sum, row) => sum + (row.x - mx) ** 2, 0);
  const slope = spread ? rows.reduce((sum, row) => sum + (row.x - mx) * (row.y - my), 0) / spread : 0;
  const at = slope < 0 ? Math.max(last.iteration, Math.ceil(mx + (Math.log10(target) - my) / slope)) : Infinity;
  const reaches = at <= maxIterations ? at : null;
  return { seconds: Math.max(0, (reaches ?? maxIterations) - last.iteration) * each, reaches };
}

/** The share of the orders of magnitude between the first residual and the target already gained. */
export function progress(points: readonly ResidualPoint[], target: number, maxIterations: number): number {
  const start = points.map(worst).find((value) => value !== null), now = points.length ? worst(points[points.length - 1]!) : null;
  if (!start || !now) return 0;
  const gained = Math.log10(start / now), needed = Math.log10(start / target);
  return Math.min(1, Math.max(0, needed > 0 ? gained / needed : 1, points[points.length - 1]!.iteration / maxIterations));
}

export function duration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "–";
  if (seconds < 60) return `${Math.max(1, Math.round(seconds))} s`;
  const minutes = seconds / 60;
  if (minutes < 60) { const whole = Math.floor(minutes), rest = Math.round((seconds - whole * 60) / 10) * 10; return whole < 10 && rest && rest < 60 ? `${whole} min ${rest} s` : `${Math.round(minutes)} min`; }
  const hours = Math.floor(minutes / 60), rest = Math.round(minutes - hours * 60);
  return rest ? `${hours} h ${rest} min` : `${hours} h`;
}

export type Series = Readonly<{ id: "flow" | "pressure" | "turbulence"; label: string; points: readonly Readonly<{ iteration: number; value: number }>[] }>;
const GROUPS: ReadonlyArray<readonly [Series["id"], string, (field: string) => boolean]> = [
  ["flow", "Velocità", (field) => /^U/.test(field)], ["pressure", "Pressione", (field) => /^p/.test(field)], ["turbulence", "Turbolenza", (field) => ["k", "omega", "epsilon"].includes(field)]];
/** Three lines at most: the components of one quantity are its worst one. Long runs are thinned, never smoothed. */
export function residualSeries(points: readonly ResidualPoint[], limit = 240): Series[] {
  const step = Math.max(1, Math.ceil(points.length / limit));
  const kept = points.filter((_, index) => index % step === 0 || index === points.length - 1);
  return GROUPS.flatMap(([id, label, mine]) => {
    const line = kept.flatMap((point) => {
      const values = Object.entries(point.fields).filter(([field, value]) => mine(field) && typeof value === "number" && value > 0).map(([, value]) => value as number);
      return values.length ? [{ iteration: point.iteration, value: Math.max(...values) }] : [];
    });
    return line.length ? [{ id, label, points: line }] : [];
  });
}

/** Where a run is, in the operator's words. Before the first iteration the time goes into the mesh. */
export function stageText(state: string, iterations: number, userStoppedKept?: boolean): string {
  if (state === "queued") return "In coda";
  if (state === "stopping") return "Si sta fermando";
  if (state === "running") return iterations ? "Risolve il flusso" : "Prepara la mesh";
  if (state === "finished" && userStoppedKept) return "Fermata (ultimo stato tenuto, non a convergenza)";
  return state === "finished" ? "Finita" : state === "stopped" ? "Fermata da te" : state === "interrupted" ? "Interrotta" : "Non riuscita";
}

/** Label when the operator stopped a run keeping the last state, marked as not converged. */
export function stopKeptText(run: Pick<CfdRun, "state" | "user_stopped_kept">): string | null {
  return run.state === "finished" && run.user_stopped_kept
    ? "Fermata da te tenendo l'ultimo stato (non a convergenza)."
    : null;
}

const REASONS: ReadonlyArray<readonly [RegExp, string]> = [
  [/time.?out|wall_time|time limit/i, "Ha superato il tempo massimo. Alza «Tempo massimo» o parti da una mesh meno fitta."],
  [/fatal|sigfpe|nan|diverg/i, "Il calcolo è esploso (divergenza). Prova una mesh più regolare o una velocità più bassa, poi risali."],
  [/mesh|checkmesh|blockmesh|quality/i, "La mesh non ha passato i controlli. Cambia «Finezza della mesh»."],
  [/restart|interrupt|backend/i, "Jarvis si è fermato durante il calcolo. Puoi rifarla con gli stessi dati."]];
/** What went wrong and what to try; the solver's own words stay available beside it. */
export function failureText(run: Pick<CfdRun, "state" | "message" | "solver_reason" | "mesh_reason">): { text: string; detail: string | null } {
  const detail = run.message || run.solver_reason || run.mesh_reason || null;
  if (run.state === "stopped") return { text: "Fermata prima della fine: nessun risultato salvato.", detail: null };
  return { text: REASONS.find(([pattern]) => detail && pattern.test(detail))?.[1] ?? "Il calcolo si è fermato senza un risultato.", detail };
}

export const LAMINAR_MAX = 2000, TURBULENT_MIN = 4000;
/** The regime follows from Reynolds; between the two limits neither model holds. */
export const regimeFor = (reynolds: number | null): "laminar" | "turbulent_rans" | null =>
  reynolds === null ? null : reynolds <= LAMINAR_MAX ? "laminar" : reynolds >= TURBULENT_MIN ? "turbulent_rans" : null;

/** The same entrance length the server asks for before the first pressure station, so a refusal is told before Start. */
export function entranceProblem(regime: string, reynolds: number | null, domain: FluidDomain | null): string | null {
  if (reynolds === null || !domain) return null;
  if (reynolds > LAMINAR_MAX && reynolds < TURBULENT_MIN) return `Reynolds ${Math.round(reynolds)}: fra ${LAMINAR_MAX} e ${TURBULENT_MIN} il flusso è in transizione e nessuno dei due modelli vale. Cambia velocità o diametro.`;
  if (regime === "laminar" && reynolds > LAMINAR_MAX) return "Con questo Reynolds il flusso è turbolento: cambia regime.";
  if (regime !== "laminar" && reynolds < TURBULENT_MIN) return "Con questo Reynolds il flusso è laminare: cambia regime.";
  const needed = 1.5 * domain.inner_diameter_m * (regime === "laminar" ? 0.06 * reynolds : 4.4 * reynolds ** (1 / 6));
  return 0.65 * domain.length_m >= needed ? null
    : `Il tubo è corto: per un flusso sviluppato servono circa ${(needed / 0.65).toLocaleString("it-IT", { maximumFractionDigits: 1 })} m, questo è ${domain.length_m.toLocaleString("it-IT", { maximumFractionDigits: 2 })} m.`;
}

/** The settings in the operator's words; an unknown one keeps the name the solver's contract gives it. */
export const SETTING_WORD: Readonly<Record<string, string>> = {
  "inlet.mean_velocity_m_s": "Velocità media", "inlet.flow_rate_m3_s": "Portata", "inlet.turbulence_intensity": "Turbolenza all'ingresso", "inlet.mixing_length_over_d": "Lunghezza di mescolamento / D",
  "fluid.name": "Nome", "fluid.density_kg_m3": "Densità", "fluid.dynamic_viscosity_pa_s": "Viscosità", outlet_pressure_pa: "Pressione all'uscita",
  regime: "Regime", turbulence_model: "Modello", wall_treatment: "Alla parete", mesh_level: "Finezza della mesh",
  "solver.max_iterations": "Iterazioni al massimo", "solver.residual_target": "Tolleranza", "solver.wall_time_limit_s": "Tempo massimo" };
/**
 * Offered, never imposed: the residual at which a run stops. Against a ten times stricter one the pressure drop of the
 * reference tube moves by 0.2 % (turbulent) and by less than 0.1 % (laminar, where 1e-4 would leave 0.5 %).
 */
export const suggestedTolerance = (regime: string): string => regime === "laminar" ? "0.00001" : "0.0001";
export const TOLERANCE = "solver.residual_target";
const OWN = ["turbulence_model", "wall_treatment", TOLERANCE];
type Values = Readonly<Record<string, string>>;
/**
 * Another regime, by hand or because Reynolds crossed the limit while typing. What was chosen for the regime left behind
 * is kept in `kept` and comes back with it; a tolerance still at its suggestion follows the suggestion.
 */
export function switchRegime(values: Values, to: string, kept: Record<string, Values>): Record<string, string> {
  const from = values.regime ?? "";
  if (from === to) return { ...values };
  kept[from] = Object.fromEntries(OWN.map((path) => [path, values[path] ?? ""]));
  const atSuggestion = Number(values[TOLERANCE]) === Number(suggestedTolerance(from));
  return { ...values, regime: to, turbulence_model: values.turbulence_model || "kOmegaSST", wall_treatment: to === "laminar" ? "resolved" : "low_re_resolved",
    ...(atSuggestion ? { [TOLERANCE]: suggestedTolerance(to) } : {}), ...kept[to] };
}
/** 0.0001 → "10⁻⁴", 0.00005 → "5·10⁻⁵". */
export function toleranceText(text: string): string {
  const value = Number(text);
  if (!(value > 0)) return "–";
  const [head = "", power = "0"] = Number(value.toPrecision(3)).toExponential().split("e");
  const raised = String(Number(power)).replace(/[-0-9]/g, (sign) => "⁻⁰¹²³⁴⁵⁶⁷⁸⁹"["-0123456789".indexOf(sign)]!);
  return `${head === "1" ? "" : `${head.replace(".", ",")}·`}10${raised}`;
}
export const OPTION_WORD: Readonly<Record<string, string>> = {
  laminar: "Laminare", turbulent_rans: "Turbolento", kOmegaSST: "k-ω SST", kEpsilon: "k-ε standard", resolved: "Risolta", low_re_resolved: "Risolta fino alla parete", wall_function: "Leggi di parete" };
const MESH_WORD: Readonly<Record<string, string>> = { "-2": "Molto grezza (solo prova)", "-1": "Grezza (solo prova)", "0": "Normale", "1": "Fine", "2": "Molto fine", "3": "Finissima", "4": "Massima" };
export const meshWord = (level: string) => MESH_WORD[level] ?? level;

/** Which settings differ from the run the operator started from. */
export function changed(now: Readonly<Record<string, string>>, base: Readonly<Record<string, string>> | null, shown: readonly string[]): string[] {
  const same = (a: string, b: string) => a === b || (a.trim() !== "" && b.trim() !== "" && Math.abs(Number(a) - Number(b)) <= 1e-6 * Math.abs(Number(b)));
  return base ? shown.filter((path) => !same(now[path] ?? "", base[path] ?? "")) : [];
}
/** Seconds a finished run took, for "the last one took". */
export function tookSeconds(run: Pick<CfdRun, "started_at" | "finished_at"> | null | undefined): number | null {
  const took = (Date.parse(run?.finished_at ?? "") - Date.parse(run?.started_at ?? "")) / 1000;
  return Number.isFinite(took) && took >= 0 ? took : null;
}
