import { useEffect, useMemo, useState, type ReactNode } from "react";
import { designTarget } from "../app/designTargets";
import { getComponentCfdRun, getComponentCfdToolchain, getComponentFluidDomain, getComponentStudyContractSchema, listComponentStudyTemplates, setComponentStudyTemplate, startComponentCfdRun,
  type CfdRun, type DesignComponent, type FluidDomain, type JsonSchema, type PipeStudyContract } from "../api/designProject";
import { runLabel } from "../components/design/designText";
import { changed, duration, entranceProblem, meshWord, OPTION_WORD, regimeFor, SETTING_WORD, tookSeconds } from "../components/space3d/fluidRunLogic";
import { number } from "../components/space3d/space3dLogic";
import NumericInput from "../components/ui/NumericInput";
import { isActiveState } from "./cfdRunConsole";
import { newestFirst } from "./cfdResultsCompare";
import { buildStudyContract, fieldId, formFromStudyContract, initialStudyTemplateForm, inletChoices, leafFields, normalizeStudyTemplateForm, serverFieldErrors, wallTreatmentsFor,
  type LeafField, type StudyTemplateFormState } from "./studyTemplateForm";
import "./fluidSetup.css";

type Props = Readonly<{
  projectId: string; versionId: string; component: DesignComponent;
  runs: readonly CfdRun[] | null;
  /** The run on the part and the one it is compared with. */
  shown: CfdRun | undefined; compared: CfdRun | undefined;
  onChoose(ids: string[]): void;
  /** The saved settings changed the component's revision. */
  onSaved(): Promise<void>;
  onStarted(run: CfdRun): Promise<void>;
  /** The step where a free shape gets its mesh and its physics. */
  onOpenNode(node: "Geometry" | "Mesh" | "Physics"): void;
}>;
const stateWord = (run: CfdRun) => isActiveState(run.state) ? "in corso" : run.state === "finished" ? "" : run.state === "stopped" ? "fermata" : "non riuscita";
const optionText = (run: CfdRun) => [runLabel(run), stateWord(run)].filter(Boolean).join(" · ");
/** Known units of measure read better scaled; the value sent stays in the contract's own unit. */
const settled = <T,>(result: PromiseSettledResult<T>) => result.status === "fulfilled" ? result.value : null;

/**
 * A new simulation starts from the one on screen: every setting it was computed with is here, a change is marked
 * against it, and one button saves the settings and starts the run.
 */
export default function FluidSetup({ projectId, versionId, component, runs, shown, compared, onChoose, onSaved, onStarted, onOpenNode }: Props) {
  const [schema, setSchema] = useState<JsonSchema | null>(null);
  const [domain, setDomain] = useState<FluidDomain | null>(null);
  const [ready, setReady] = useState<"loading" | "tube" | "free" | "none">("loading");
  const [tools, setTools] = useState<boolean | null>(null);
  const [form, setForm] = useState<StudyTemplateFormState | null>(null);
  const [base, setBase] = useState<Readonly<{ id: string; values: Record<string, string>; run: CfdRun | null }> | null>(null);
  const [unreadable, setUnreadable] = useState(false);
  const [processors, setProcessors] = useState("1");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const fields = useMemo(() => schema ? leafFields(schema) : null, [schema]);

  useEffect(() => {
    let live = true;
    void Promise.allSettled([getComponentStudyContractSchema(projectId, versionId, component.id), getComponentFluidDomain(projectId, versionId, component.id), getComponentCfdToolchain(projectId, versionId, component.id)])
      .then(([contract, bore, chain]) => {
        if (!live) return;
        setSchema(settled(contract)); setDomain(settled(bore));
        setReady(bore.status === "fulfilled" ? "tube" : component.geometry_candidate_id ? "free" : "none");
        setTools(settled(chain)?.binary_verified ?? null);
      });
    return () => { live = false; };
  }, [projectId, versionId, component.id, component.revision, component.geometry_candidate_id]);

  // The form follows the run on screen; without one, the last saved settings, then the defaults.
  const from = shown?.run_id ?? "";
  useEffect(() => {
    if (!fields || runs === null) return;
    let live = true;
    const start = async () => {
      const detail = from ? await getComponentCfdRun(projectId, versionId, component.id, from).catch(() => null) : null;
      const saved = detail?.contract ?? (from ? null : (await listComponentStudyTemplates(projectId, versionId, component.id).catch(() => []))[0]?.contract ?? null);
      if (!live) return;
      const read = saved ? formFromStudyContract(saved as PipeStudyContract, fields) : null;
      setUnreadable(Boolean(from) && !read);
      setForm(read ?? initialStudyTemplateForm(fields)); setErrors({}); setProblem(null);
      setBase(read && from ? { id: from, values: read.values, run: detail } : null);
      setProcessors(String(detail?.processors ?? 1));
    };
    void start();
    return () => { live = false; };
  }, [fields, from, runs === null, projectId, versionId, component.id]); // eslint-disable-line react-hooks/exhaustive-deps

  const list = useMemo(() => newestFirst(runs ?? []), [runs]);
  const active = list.find((run) => isActiveState(run.state));
  const built = form && fields ? buildStudyContract(form, fields, domain) : null;
  const regime = form?.values.regime ?? "", turbulent = regime !== "laminar";
  const choices = fields ? inletChoices(fields) : [];
  const flow = ["inlet.mean_velocity_m_s", "fluid.density_kg_m3", "fluid.dynamic_viscosity_pa_s", "inlet.flow_rate_m3_s"];
  const set = (path: string, value: string) => {
    if (!form || !fields) return;
    setErrors(({ [path]: _gone, ...rest }) => rest);
    let next = normalizeStudyTemplateForm({ ...form, values: { ...form.values, [path]: value } });
    // Reynolds chooses the regime as the flow changes; choosing it by hand stays possible.
    if (flow.includes(path)) {
      const fits = regimeFor(buildStudyContract(next, fields, domain).reynolds);
      if (fits && fits !== next.values.regime) next = normalizeStudyTemplateForm({ ...next, values: { ...next.values, regime: fits,
        // Back in the regime of the starting run, its own turbulence settings come back too.
        ...(base?.values.regime === fits ? { turbulence_model: base.values.turbulence_model ?? "", wall_treatment: base.values.wall_treatment ?? "" }
          : { turbulence_model: next.values.turbulence_model || "kOmegaSST", wall_treatment: fits === "laminar" ? "resolved" : "low_re_resolved" }) } });
    }
    setForm(next);
  };
  const chooseRegime = (value: string) => form && setForm(normalizeStudyTemplateForm({ ...form, values: { ...form.values, regime: value, turbulence_model: form.values.turbulence_model || "kOmegaSST" } }));
  const chooseInlet = (path: string) => {
    if (!form || !domain) return;
    // The same flow, said the other way: the number is converted, not left empty.
    const area = Math.PI * domain.inner_diameter_m ** 2 / 4, old = Number(form.values[form.inletChoice]);
    const value = !(old > 0) ? "" : String(Number((path.endsWith("flow_rate_m3_s") ? old * area : old / area).toPrecision(5)));
    setForm({ inletChoice: path, values: { ...form.values, [form.inletChoice]: "", [path]: value } });
  };

  const byPath = new Map((fields ?? []).map((field) => [field.path, field]));
  const hidden = (path: string) => (choices.some((field) => field.path === path) && path !== form?.inletChoice)
    || (!turbulent && ["turbulence_model", "wall_treatment", "inlet.turbulence_intensity", "inlet.mixing_length_over_d"].includes(path));
  const visible = (fields ?? []).filter((field) => field.kind !== "fixed" && !hidden(field.path)).map((field) => field.path);
  const differs = new Set(form ? changed(form.values, base?.values ?? null, visible) : []);
  const was = String(base?.run?.processors ?? 1);
  const same = Boolean(base) && differs.size === 0 && processors === was;
  const said = (path: string, value: string) => path === "mesh_level" ? meshWord(value) : OPTION_WORD[value] ?? (value.trim() && Number.isFinite(Number(value)) ? number(Number(value)) : value || "–");

  const control = (path: string) => {
    const field = byPath.get(path);
    if (!field || !form || hidden(path)) return null;
    const id = `run-${fieldId(path)}`, value = form.values[path] ?? "", wrong = errors[path] ?? (value.trim() ? built?.fieldErrors[path] : undefined);
    const unit = field.unit && !["-", "level", "iterations"].includes(field.unit) ? field.unit : null;
    const options = path === "wall_treatment" ? wallTreatmentsFor(regime, form.values.turbulence_model ?? "") : field.options;
    return <div key={path} className="fluid-setup__field" data-changed={differs.has(path) || undefined}>
      <label htmlFor={id}>{SETTING_WORD[path] ?? field.label}</label>
      {path === "mesh_level" && field.min !== undefined && field.max !== undefined
        ? <select id={id} value={value} onChange={(event) => set(path, event.target.value)}>{Array.from({ length: field.max - field.min + 1 }, (_, index) => String(field.min! + index)).map((level) => <option key={level} value={level}>{meshWord(level)}</option>)}</select>
        : options ? <select id={id} value={value} onChange={(event) => path === "regime" ? chooseRegime(event.target.value) : set(path, event.target.value)}>{options.map((item) => <option key={item} value={item}>{OPTION_WORD[item] ?? item}</option>)}</select>
        : field.kind === "text" ? <input id={id} value={value} onChange={(event) => set(path, event.target.value)} />
        : <span className="fluid-setup__number"><NumericInput id={id} value={value} min={field.min} max={field.max} minExclusive={field.minExclusive} integer={field.kind === "integer"} onValueChange={(text) => set(path, text)} />{unit ? <small>{unit}</small> : null}</span>}
      {wrong ? <p role="alert">{wrong}</p> : differs.has(path) ? <p>prima {said(path, base!.values[path] ?? "")}</p> : null}
    </div>;
  };
  const section = (title: string, paths: string[], summary: string, more: ReactNode = null) => {
    const mine = paths.filter((path) => byPath.has(path) && !hidden(path));
    if (!mine.length) return null;
    const count = mine.filter((path) => differs.has(path)).length;
    return <details key={title} className="fluid-setup__more"><summary><span>{title}</span><small>{count ? `${count === 1 ? "1 modifica" : `${count} modifiche`}` : summary}</small></summary>{mine.map(control)}{more}</details>;
  };

  const reynolds = built?.reynolds ?? null, physical = entranceProblem(regime, reynolds, domain);
  const blocked = active ? "Un calcolo alla volta: aspetta che finisca o fermalo." : tools === false ? "OpenFOAM non risulta a posto su questo computer: vedi «Registro completo»." : physical ?? (built?.contract ? null : "Completa i valori segnati.");
  const start = async () => {
    if (!built?.contract || blocked) return;
    setBusy(true); setProblem(null); setErrors({});
    try {
      await setComponentStudyTemplate(projectId, versionId, component, built.contract);
      const run = await startComponentCfdRun(projectId, versionId, component.id, regime, undefined, Math.min(64, Math.max(1, Math.trunc(Number(processors)) || 1)));
      await onStarted(run);
    } catch (cause) {
      const text = cause instanceof Error ? cause.message : "";
      setErrors(serverFieldErrors(text)); setProblem(text || "La simulazione non è partita.");
    } finally { setBusy(false); void onSaved(); }
  };

  const picker = list.length ? <div className="fluid-setup__runs" {...designTarget("design.field.run")} role="group" aria-label="Prova mostrata">
    <label htmlFor="fluid-run">Sul pezzo</label>
    <select id="fluid-run" value={shown?.run_id ?? ""} onChange={(event) => onChoose([event.target.value, ...(compared && compared.run_id !== event.target.value ? [compared.run_id] : [])])}>
      {list.map((run) => <option key={run.run_id} value={run.run_id}>{optionText(run)}</option>)}</select>
    {list.length > 1 ? <><label htmlFor="fluid-compare">Confronta con</label>
      <select id="fluid-compare" value={compared?.run_id ?? ""} onChange={(event) => shown && onChoose([shown.run_id, ...(event.target.value ? [event.target.value] : [])])}>
        <option value="">Nessuna</option>{list.filter((run) => run.run_id !== shown?.run_id && run.state === "finished").map((run) => <option key={run.run_id} value={run.run_id}>{optionText(run)}</option>)}</select></> : null}
  </div> : null;

  if (ready === "none") return <div className="fluid-setup"><p>Per simulare il flusso serve prima la forma del pezzo.</p><button type="button" className="fluid-setup__go" onClick={() => onOpenNode("Geometry")}>Disegna la geometria</button></div>;
  if (ready === "free") return <div className="fluid-setup">{picker}<p>Questa forma non è un tubo dritto: si calcola con la mesh su forma libera, in due passi.</p>
    <button type="button" className="fluid-setup__go" onClick={() => onOpenNode("Mesh")}>1. Prepara la mesh</button><button type="button" onClick={() => onOpenNode("Physics")}>2. Scegli il flusso e avvia</button></div>;
  if (!form || !fields) return <div className="fluid-setup">{picker}<p role="status">{ready === "loading" || runs === null ? "Leggo i parametri…" : schema ? "Leggo i parametri…" : "I parametri della simulazione non si sono letti."}</p></div>;

  const took = tookSeconds(base?.run), quick = !differs.has("mesh_level") && took !== null;
  return <form className="fluid-setup" aria-label="Nuova simulazione" onSubmit={(event) => { event.preventDefault(); void start(); }} {...designTarget("design.fluid.setup")}>
    {picker}
    <h4>{list.length ? "Nuova prova" : "Prima prova"}</h4>
    {unreadable ? <p role="status">I dati di questa prova non si leggono qui: parti da valori normali.</p> : null}
    <div className="fluid-setup__choice" role="group" aria-label="Come dai il flusso">{choices.map((field) => <button key={field.path} type="button" aria-pressed={form.inletChoice === field.path}
      onClick={() => { if (form.inletChoice !== field.path) chooseInlet(field.path); }}>{SETTING_WORD[field.path] ?? field.label}</button>)}</div>
    {control(form.inletChoice)}
    {control("mesh_level")}
    {control("regime")}
    <p className="fluid-setup__re" data-alert={physical ? true : undefined}>{reynolds === null ? "Reynolds –" : `Reynolds ${number(reynolds)}`}{domain ? ` · tubo Ø ${number(domain.inner_diameter_m * 1000)} mm, ${number(domain.length_m)} m` : ""}</p>
    {section("Fluido", ["fluid.name", "fluid.density_kg_m3", "fluid.dynamic_viscosity_pa_s", "outlet_pressure_pa"], `${number(Number(form.values["fluid.density_kg_m3"]))} kg/m³`)}
    {section("Turbolenza", ["turbulence_model", "wall_treatment", "inlet.turbulence_intensity", "inlet.mixing_length_over_d"], OPTION_WORD[form.values.turbulence_model ?? ""] ?? "")}
    {section("Solutore", ["solver.residual_target", "solver.max_iterations", "solver.wall_time_limit_s"], `${number(Number(form.values["solver.max_iterations"]))} iterazioni`, <div className="fluid-setup__field" data-changed={processors !== was || undefined}>
      <label htmlFor="run-processors">Processori</label><NumericInput id="run-processors" min={1} max={64} integer value={processors} onValueChange={setProcessors} /></div>)}
    {section("Altro", visible.filter((path) => !(path in SETTING_WORD)), "")}
    <div className="fluid-setup__start">
      {problem ? <p role="alert">{Object.keys(errors).length ? "Alcuni valori non sono accettati: sono segnati sopra." : problem}</p> : blocked && !busy ? <p role="status">{blocked}</p>
        : quick && took !== null ? <p>La prova di partenza ha impiegato {duration(took)}.</p> : null}
      <button type="submit" className="fluid-setup__go" disabled={busy || Boolean(blocked)}>{busy ? "Parte…" : same ? "Rifai uguale" : "Avvia la simulazione"}</button>
      {differs.size && base ? <button type="button" className="fluid-setup__back" onClick={() => { setForm({ ...form, values: { ...base.values }, inletChoice: choices.find((field) => base.values[field.path]?.trim())?.path ?? form.inletChoice }); setErrors({}); setProblem(null); }}>Torna ai dati di partenza</button> : null}
    </div>
  </form>;
}
