import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { designTarget } from "../app/designTargets";
import { getComponentCfdRun, getComponentCfdToolchain, getComponentFluidDomainStatus, getComponentStudyContractSchema, listComponentStudyTemplates, setComponentStudyTemplate, startComponentCfdRun,
  type CfdRun, type DesignComponent, type FluidDomain, type GenericCfdRun, type JsonSchema, type PipeStudyContract } from "../api/designProject";
import FluidJourneyPanel from "./FluidJourneyPanel";
import { runLabel } from "../components/design/designText";
import { changed, duration, entranceProblem, meshWord, OPTION_WORD, regimeFor, SETTING_WORD, suggestedTolerance, switchRegime, TOLERANCE, toleranceText, tookSeconds } from "../components/space3d/fluidRunLogic";
import { number } from "../components/space3d/space3dLogic";
import NumericInput from "../components/ui/NumericInput";
import { isActiveState } from "./cfdRunConsole";
import { newestFirst } from "./cfdResultsCompare";
import { boundsText, buildStudyContract, fieldId, fieldProblem, formFromStudyContract, initialStudyTemplateForm, inletChoices, leafFields, normalizeStudyTemplateForm, serverFieldErrors, wallTreatmentsFor,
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
  /** Spec 518: Freeform generic CFD journey props. */
  genericRuns?: readonly GenericCfdRun[];
  selectedGenericRunId?: string | null;
  editGenericRun?: GenericCfdRun | null;
  onEditGenericRunConsumed?(): void;
  onGenericRunsChange?(runs: GenericCfdRun[]): void;
  onCompareGeneric?(ids: string[]): void;
}>;
const stateWord = (run: CfdRun) => isActiveState(run.state) ? "in corso" : run.state === "finished" ? "" : run.state === "stopped" ? "fermata" : "non riuscita";
const optionText = (run: CfdRun) => [runLabel(run), stateWord(run)].filter(Boolean).join(" · ");
/** The same flow given as the other quantity (mean velocity or flow rate). */
const sameFlow = (text: string, to: string, domain: FluidDomain): string => {
  const area = Math.PI * domain.inner_diameter_m ** 2 / 4, value = Number(text);
  return value > 0 ? String(Number((to.endsWith("flow_rate_m3_s") ? value * area : value / area).toPrecision(7))) : "";
};
const suggested = (form: StudyTemplateFormState): StudyTemplateFormState => ({ ...form, values: { ...form.values, [TOLERANCE]: suggestedTolerance(form.values.regime ?? "") } });
/** What is being prepared, by part: looking at another view and coming back does not lose it. */
const drafts = new Map<string, Readonly<{ from: string; form: StudyTemplateFormState; processors: string }>>();
const ONLY_TURBULENT = ["turbulence_model", "wall_treatment", "inlet.turbulence_intensity", "inlet.mixing_length_over_d"];
const settled = <T,>(result: PromiseSettledResult<T>) => result.status === "fulfilled" ? result.value : null;
const noop = () => undefined;

/**
 * A new simulation starts from the one on screen: every setting it was computed with is here, a change is marked
 * against it, and one button saves the settings and starts the run.
 */
export default function FluidSetup({
  projectId, versionId, component, runs, shown, compared, onChoose, onSaved, onStarted, onOpenNode,
  genericRuns = [], selectedGenericRunId, editGenericRun = null, onEditGenericRunConsumed = noop,
  onGenericRunsChange = noop, onCompareGeneric = noop,
}: Props) {
  const [schema, setSchema] = useState<JsonSchema | null>(null);
  const [schemaFailed, setSchemaFailed] = useState(false);
  const [domain, setDomain] = useState<FluidDomain | null>(null);
  const [ready, setReady] = useState<"loading" | "tube" | "free" | "none" | "error">("loading");
  const [tools, setTools] = useState<boolean | null>(null);
  const [form, setForm] = useState<StudyTemplateFormState | null>(null);
  const [base, setBase] = useState<Readonly<{ id: string; values: Record<string, string>; run: CfdRun | null }> | null>(null);
  const [unreadable, setUnreadable] = useState(false);
  const [processors, setProcessors] = useState("1");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const fields = useMemo(() => schema ? leafFields(schema) : null, [schema]);

  const draftKey = `${versionId}:${component.id}`, origin = useRef(""), kept = useRef<Record<string, Readonly<Record<string, string>>>>({});
  // The settings a run can have do not change with the part's revision: reading them again would restart the form.
  useEffect(() => {
    let live = true;
    void getComponentStudyContractSchema(projectId, versionId, component.id).then((contract) => { if (live) setSchema(contract); }).catch(() => { if (live) setSchemaFailed(true); });
    return () => { live = false; };
  }, [projectId, versionId, component.id]);
  useEffect(() => {
    let live = true;
    void Promise.allSettled([getComponentFluidDomainStatus(projectId, versionId, component.id), getComponentCfdToolchain(projectId, versionId, component.id)])
      .then(([bore, chain]) => {
        if (!live) return;
        setDomain(settled(bore)?.domain ?? null);
        setReady(bore.status === "rejected" ? "error" : bore.value.domain ? "tube" : component.geometry_candidate_id ? "free" : "none");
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
      const mine = drafts.get(draftKey), draft = mine?.from === from ? mine : null;
      origin.current = from; kept.current = {};
      setForm(draft?.form ?? read ?? suggested(initialStudyTemplateForm(fields))); setErrors({}); setProblem(null);
      setBase(read && from ? { id: from, values: read.values, run: detail } : null);
      setProcessors(draft?.processors ?? String(detail?.processors ?? 1));
    };
    void start();
    return () => { live = false; };
  }, [fields, from, runs === null, projectId, versionId, component.id]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { if (form) drafts.set(draftKey, { from: origin.current, form, processors }); }, [draftKey, form, processors]);

  const list = useMemo(() => newestFirst(runs ?? []), [runs]);
  const active = list.find((run) => isActiveState(run.state));
  // A setting the laminar regime does not use cannot stop the run from a place where it is not shown.
  const sent = form && fields && form.values.regime === "laminar" ? { ...form, values: { ...form.values,
    ...Object.fromEntries(fields.filter((field) => ONLY_TURBULENT.includes(field.path) && fieldProblem(field, form.values[field.path] ?? "")).map((field) => [field.path, field.fallback])) } } : form;
  const built = sent && fields ? buildStudyContract(sent, fields, domain) : null;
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
      if (fits) next = normalizeStudyTemplateForm({ ...next, values: switchRegime(next.values, fits, kept.current) });
    }
    setForm(next);
  };
  const chooseRegime = (value: string) => form && setForm(normalizeStudyTemplateForm({ ...form, values: switchRegime(form.values, value, kept.current) }));
  const chooseInlet = (path: string) => {
    if (!form || !domain) return;
    setForm({ inletChoice: path, values: { ...form.values, [form.inletChoice]: "", [path]: sameFlow(form.values[form.inletChoice] ?? "", path, domain) } });
  };

  const byPath = new Map((fields ?? []).map((field) => [field.path, field]));
  const hidden = (path: string) => (choices.some((field) => field.path === path) && path !== form?.inletChoice)
    || (!turbulent && ONLY_TURBULENT.includes(path));
  const visible = (fields ?? []).filter((field) => field.kind !== "fixed" && !hidden(field.path)).map((field) => field.path);
  // The starting run's flow said the way the form says it now, so choosing the other quantity is not a change.
  const baseInlet = choices.find((field) => base?.values[field.path]?.trim())?.path;
  const before = base && form && domain && baseInlet && baseInlet !== form.inletChoice ? { ...base.values, [form.inletChoice]: sameFlow(base.values[baseInlet]!, form.inletChoice, domain) } : base?.values ?? null;
  const differs = new Set(form ? changed(form.values, before, visible) : []);
  const was = String(base?.run?.processors ?? 1);
  const same = Boolean(base) && differs.size === 0 && processors === was;
  const said = (path: string, value: string) => path === "mesh_level" ? meshWord(value) : path === TOLERANCE ? toleranceText(value) : OPTION_WORD[value] ?? (value.trim() && Number.isFinite(Number(value)) ? number(Number(value)) : value || "–");

  const control = (path: string) => {
    const field = byPath.get(path);
    if (!field || !form || hidden(path)) return null;
    const id = `run-${fieldId(path)}`, value = form.values[path] ?? "", wrong = errors[path] ?? (built?.fieldErrors[path] ? value.trim() && (field.kind === "number" || field.kind === "integer") ? `valori ammessi: ${boundsText({ ...field, unit: null })}` : "da completare" : undefined);
    const heard = { "aria-invalid": wrong ? true : undefined, "aria-describedby": wrong ? `${id}-why` : undefined } as const;
    const unit = field.unit && !["-", "level", "iterations"].includes(field.unit) ? field.unit : null;
    const options = path === "wall_treatment" ? wallTreatmentsFor(regime, form.values.turbulence_model ?? "") : field.options;
    return <div key={path} className="fluid-setup__field" data-changed={differs.has(path) || undefined}>
      <label htmlFor={id}>{SETTING_WORD[path] ?? field.label}</label>
      {path === "mesh_level" && field.min !== undefined && field.max !== undefined
        ? <select id={id} {...heard} value={value} onChange={(event) => set(path, event.target.value)}>{Array.from({ length: field.max - field.min + 1 }, (_, index) => String(field.min! + index)).map((level) => <option key={level} value={level}>{meshWord(level)}</option>)}</select>
        : options ? <select id={id} {...heard} value={value} onChange={(event) => path === "regime" ? chooseRegime(event.target.value) : set(path, event.target.value)}>{options.map((item) => <option key={item} value={item}>{OPTION_WORD[item] ?? item}</option>)}</select>
        : field.kind === "text" ? <input id={id} {...heard} value={value} onChange={(event) => set(path, event.target.value)} />
        : <span className="fluid-setup__number"><NumericInput id={id} {...heard} value={value} min={field.min} max={field.max} minExclusive={field.minExclusive} integer={field.kind === "integer"} onValueChange={(text) => set(path, text)} />{unit ? <small>{unit}</small> : null}</span>}
      {path === TOLERANCE && Number(value) !== Number(suggestedTolerance(regime)) ? <p>suggerita {toleranceText(suggestedTolerance(regime))} <button type="button" className="fluid-setup__back" onClick={() => set(TOLERANCE, suggestedTolerance(regime))}>Usa</button></p> : null}
      {wrong ? <p id={`${id}-why`} role="alert">{wrong}</p> : differs.has(path) ? <p>prima {said(path, before?.[path] ?? "")}</p> : null}
    </div>;
  };
  const section = (title: string, paths: string[], summary: string, more: ReactNode = null) => {
    const mine = paths.filter((path) => byPath.has(path) && !hidden(path));
    if (!mine.length) return null;
    const count = mine.filter((path) => differs.has(path)).length, broken = mine.some((path) => errors[path] ?? built?.fieldErrors[path]);
    return <details key={title} className="fluid-setup__more"><summary><span>{title}</span><small>{broken ? "da correggere" : count ? `${count === 1 ? "1 modifica" : `${count} modifiche`}` : summary}</small></summary>{mine.map(control)}{more}</details>;
  };

  const area = domain ? Math.PI * domain.inner_diameter_m ** 2 / 4 : 0, inlet = Number(form?.values[form.inletChoice] ?? "");
  const perMinute = area && inlet > 0 && form ? (form.inletChoice.endsWith("flow_rate_m3_s") ? inlet : inlet * area) * 60000 : null;
  const reynolds = built?.reynolds ?? null, physical = entranceProblem(regime, reynolds, domain);
  const blocked = active ? "Un calcolo alla volta: aspetta che finisca o fermalo." : tools === false ? "OpenFOAM non risulta a posto su questo computer: vedi «Registro completo»." : physical ?? (built?.contract ? null : `Da correggere: ${Object.keys(built?.fieldErrors ?? {}).map((path) => SETTING_WORD[path] ?? byPath.get(path)?.label ?? path).join(", ") || "la geometria del tubo non si legge"}.`);
  const start = async () => {
    if (!built?.contract || blocked) return;
    setBusy(true); setProblem(null); setErrors({});
    try {
      await setComponentStudyTemplate(projectId, versionId, component, built.contract);
      const run = await startComponentCfdRun(projectId, versionId, component.id, regime, undefined, Math.min(64, Math.max(1, Math.trunc(Number(processors)) || 1)));
      drafts.delete(draftKey);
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

  if (ready === "error") return <div className="fluid-setup">{picker}<p role="alert">Impossibile verificare il dominio fluido.</p></div>;
  if (ready === "none") return <div className="fluid-setup"><p>Per simulare il flusso serve prima la forma del pezzo.</p><button type="button" className="fluid-setup__go" onClick={() => onOpenNode("Geometry")}>Disegna la geometria</button></div>;
  if (ready === "free") return <FluidJourneyPanel projectId={projectId} versionId={versionId} component={component}
    runs={genericRuns} selectedRunId={selectedGenericRunId} editRun={editGenericRun} onEditRunConsumed={onEditGenericRunConsumed}
    onSaved={onSaved} onGenericRunsChange={onGenericRunsChange} onCompareGeneric={onCompareGeneric} onOpenNode={onOpenNode} />;
  if (!form || !fields) return <div className="fluid-setup">{picker}<p role="status">{schemaFailed ? "I parametri della simulazione non si sono letti." : "Leggo i parametri…"}</p></div>;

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
    <p className="fluid-setup__re" data-alert={physical ? true : undefined}>{reynolds === null ? "Reynolds –" : `Reynolds ${number(reynolds)}`}{perMinute ? ` · ${number(perMinute)} L/min` : ""}{domain ? ` · tubo Ø ${number(domain.inner_diameter_m * 1000)} mm, ${number(domain.length_m)} m` : ""}</p>
    {section("Fluido", ["fluid.name", "fluid.density_kg_m3", "fluid.dynamic_viscosity_pa_s", "outlet_pressure_pa"], `${number(Number(form.values["fluid.density_kg_m3"]))} kg/m³`)}
    {section("Turbolenza", ["turbulence_model", "wall_treatment", "inlet.turbulence_intensity", "inlet.mixing_length_over_d"], OPTION_WORD[form.values.turbulence_model ?? ""] ?? "")}
    {section("Solutore", [TOLERANCE, "solver.max_iterations", "solver.wall_time_limit_s"], `tolleranza ${toleranceText(form.values[TOLERANCE] ?? "")}`, <div className="fluid-setup__field" data-changed={processors !== was || undefined}>
      <label htmlFor="run-processors">Processori</label><NumericInput id="run-processors" min={1} max={64} integer value={processors} onValueChange={setProcessors} /></div>)}
    {section("Altro", visible.filter((path) => !(path in SETTING_WORD)), "")}
    <div className="fluid-setup__start">
      {problem ? <p role="alert">{Object.keys(errors).length ? "Alcuni valori non sono accettati: sono segnati sopra." : problem}</p> : blocked && !busy ? <p role="status">{blocked}</p>
        : quick && took !== null ? <p>La prova di partenza ha impiegato {duration(took)}.</p> : null}
      <button type="submit" className="fluid-setup__go" disabled={busy || Boolean(blocked)}>{busy ? "Parte…" : same ? "Rifai uguale" : "Avvia la simulazione"}</button>
      {base && (differs.size || processors !== was) ? <button type="button" className="fluid-setup__back" onClick={() => { setForm({ ...form, values: { ...base.values }, inletChoice: choices.find((field) => base.values[field.path]?.trim())?.path ?? form.inletChoice }); kept.current = {}; setProcessors(was); setErrors({}); setProblem(null); }}>Torna ai dati di partenza</button> : null}
    </div>
  </form>;
}
