import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { designTarget } from "../app/designTargets";
import { DesignStatus, Empty } from "../components/design/DesignStatus";
import { readableKey, regimeLabel, shortWhen } from "../components/design/designText";
import CfdRunsPanel from "./CfdRunsPanel";
import ReducedModelPublishPanel from "./ReducedModelPublishPanel";
import NumericInput from "../components/ui/NumericInput";
import { getComponentCfdToolchain, getComponentFluidDomainStatus, getComponentStudyContractSchema, listComponentStudyTemplates, setComponentStudyTemplate,
  type CfdRun, type CfdToolchainStatus, type DesignComponent, type FluidDomain, type JsonSchema, type PipeStudyContract, type StudyTemplate } from "../api/designProject";
import { sourceLabel } from "./studyTemplateForm";
import { boundsText, buildStudyContract, fieldId, formFromStudyContract, initialStudyTemplateForm, inletChoices, isCoarseMesh, leafFields,
  normalizeStudyTemplateForm, serverFieldErrors, shortDigest, wallTreatmentsFor, type LeafField, type StudyTemplateFormState } from "./studyTemplateForm";

type Props = {
  projectId: string; versionId: string; component: DesignComponent;
  /** Called after a template is recorded so the page reloads the component (revision) and reduced-model status. */
  onChanged: () => Promise<void> | void;
  /** Passed to the runs panel: the page's results comparison follows the runs read there. */
  onRunsChange?(runs: CfdRun[]): void;
};

const message = (cause: unknown, fallback: string) => cause instanceof Error ? cause.message : fallback;
const toolReason = (reason: string | null) => ({
  TOOL_DISABLED: "disabled in the tool registry", TOOL_BINARY_MISSING: "binary missing",
  TOOL_HASH_MISMATCH: "binary digest mismatch", TOOL_UNKNOWN: "not registered",
  TOOL_ACCESS_ERROR: "binary cannot be read",
}[reason ?? ""] ?? "registry check failed");

export default function StudyTemplatesPanel({ projectId, versionId, component, onChanged, onRunsChange }: Props) {
  const [templates, setTemplates] = useState<StudyTemplate[] | null>(null);
  const [domain, setDomain] = useState<FluidDomain | null>(null);
  const [domainFailed, setDomainFailed] = useState(false);
  const [domainWhy, setDomainWhy] = useState<string | null>(null);
  const [toolchain, setToolchain] = useState<CfdToolchainStatus | null>(null);
  const [toolchainWhy, setToolchainWhy] = useState<string | null>(null);
  const [schema, setSchema] = useState<JsonSchema | null>(null);
  const [schemaWhy, setSchemaWhy] = useState<string | null>(null);
  const [formState, setFormState] = useState<StudyTemplateFormState | null>(null);
  const [serverErrors, setServerErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const loadSeq = useRef(0);

  const load = useCallback(async () => {
    const seq = ++loadSeq.current;
    const [list, derived, tools, contractSchema] = await Promise.allSettled([
      listComponentStudyTemplates(projectId, versionId, component.id), getComponentFluidDomainStatus(projectId, versionId, component.id),
      getComponentCfdToolchain(projectId, versionId, component.id), getComponentStudyContractSchema(projectId, versionId, component.id)]);
    if (seq !== loadSeq.current) return;
    if (list.status === "fulfilled") setTemplates(list.value); else { setTemplates([]); setError(message(list.reason, "Study templates are unavailable.")); }
    setDomainFailed(derived.status === "rejected");
    if (derived.status === "fulfilled") { setDomain(derived.value.domain); setDomainWhy(derived.value.reason); }
    else { setDomain(null); setDomainWhy(message(derived.reason, "The tube fluid domain is unavailable.")); }
    if (contractSchema.status === "fulfilled") { setSchema(contractSchema.value); setSchemaWhy(null); }
    else { setSchema(null); setSchemaWhy(message(contractSchema.reason, "The study contract schema is unavailable.")); }
    if (tools.status === "fulfilled") { setToolchain(tools.value); setToolchainWhy(null); }
    else { setToolchain(null); setToolchainWhy(message(tools.reason, "CFD tool status is unavailable.")); }
  }, [projectId, versionId, component.id]);
  const currentComponentId = useRef(component.id);
  if (currentComponentId.current !== component.id && templates !== null) {
    currentComponentId.current = component.id;
    setTemplates(null);
  }
  useEffect(() => { currentComponentId.current = component.id; loadSeq.current++; setTemplates(null); setError(null); setEditing(null); setFormState(null); setServerErrors({}); }, [component.id]);
  useEffect(() => { void load(); }, [load, component.revision]);

  const fields = useMemo(() => schema ? leafFields(schema) : null, [schema]);
  const form = formState ?? (fields ? initialStudyTemplateForm(fields) : null);
  const update = (path: string, value: string) => {
    if (!form) return;
    setServerErrors((current) => { const { [path]: _drop, ...rest } = current; return rest; });
    setFormState(normalizeStudyTemplateForm({ ...form, values: { ...form.values, [path]: value } }));
  };
  const built = form && fields ? buildStudyContract(form, fields, domain) : null;
  const turbulent = form?.values.regime === "turbulent_rans";

  const record = async () => {
    if (!built?.contract) return;
    setBusy(true); setError(null); setServerErrors({});
    try {
      await setComponentStudyTemplate(projectId, versionId, component, built.contract);
      await onChanged();
    } catch (cause) {
      const text = message(cause, "Recording the study template failed.");
      setError(text); setServerErrors(serverFieldErrors(text));
      void onChanged();
    } finally { setBusy(false); await load(); }
  };

  const edit = (item: StudyTemplate) => {
    const loaded = fields ? formFromStudyContract(item.contract as PipeStudyContract, fields) : null;
    if (!loaded) { setError("This template holds a setting this form has no control for, so it is not opened for editing."); return; }
    setFormState(loaded); setEditing(item.regime); setError(null); setServerErrors({});
  };

  const control = (field: LeafField) => {
    if (!form) return null;
    const id = fieldId(field.path);
    const value = form.values[field.path] ?? "";
    const problem = serverErrors[field.path] ?? (value.trim() ? built?.fieldErrors[field.path] : undefined);
    const unit = field.unit && field.unit !== "-" ? ` (${field.unit})` : "";
    const hint = field.kind === "number" || field.kind === "integer" ? boundsText(field) : "";
    const coarse = field.path === "mesh_level" && Number.isInteger(Number(value)) && value.trim() && isCoarseMesh(Number(value));
    const describedBy = `${id}-note`;
    let input;
    if (field.kind === "fixed") input = <output id={id}>{field.fallback}</output>;
    else if (field.kind === "enum") {
      const options = field.path === "wall_treatment"
        ? wallTreatmentsFor(form.values.regime ?? "", form.values.turbulence_model ?? "").filter((item) => field.options?.includes(item))
        : field.options ?? [];
      input = <select id={id} value={value} aria-describedby={describedBy} onChange={(event) => update(field.path, event.target.value)}>
        {options.map((item) => <option key={item} value={item}>{field.path === "regime" ? regimeLabel(item) : readableKey(item)}</option>)}
      </select>;
    } else if (field.kind === "text") input = <input id={id} value={value} aria-describedby={describedBy} onChange={(event) => update(field.path, event.target.value)} />;
    else input = <NumericInput id={id} aria-describedby={describedBy} value={value} min={field.min} max={field.max} minExclusive={field.minExclusive}
      integer={field.kind === "integer"} onValueChange={(text) => update(field.path, text)} />;
    return <div key={field.path} className="design-project__field">
      <label htmlFor={id}>{field.label}{unit}</label>{input}
      <small id={describedBy} className={problem ? "design-project__error" : undefined} role={problem ? "alert" : undefined}>
        {problem ?? [hint, coarse ? "coarse mesh: screening only, not production evidence" : ""].filter(Boolean).join(" · ")}</small>
    </div>;
  };
  const choices = fields ? inletChoices(fields) : [];
  const shown = (fields ?? []).filter((field) => {
    if (field.path === "regime") return false;
    if (!turbulent && (field.path === "turbulence_model" || field.path === "wall_treatment")) return false;
    return !choices.includes(field) || field.path === form?.inletChoice;
  });
  const regimeField = fields?.find((field) => field.path === "regime");
  const firstChoice = choices[0];

  return <section aria-label="CFD study templates" className="design-project__reduced" {...designTarget("design.panel.cfd-studies")}>
    <h3>CFD study templates</h3>
    {domainFailed ? <p role="alert" className="design-project__error">{domainWhy}</p> : null}
    {error ? <p role="alert" className="design-project__error">{error}</p> : null}
    <dl className="design-project__fields">
      <div><dt>CFD tools</dt><dd>{toolchain ? toolchain.binary_verified
        ? <DesignStatus state="ready" title="Pinned binaries verified; only a run proves the case" />
        : <DesignStatus state="failed" title={toolchain.tools.filter((tool) => !tool.binary_verified).map((tool) => `${tool.tool_id}: ${toolReason(tool.reason)}`).join(", ")} />
        : toolchainWhy ? <DesignStatus state="unknown" title={toolchainWhy} /> : <DesignStatus state="checking" />}</dd></div>
      <div><dt>Tube diameter</dt><dd>{domain ? `${Number((domain.inner_diameter_m * 1000).toPrecision(4))} mm` : <Empty title={domainWhy ?? undefined} />}</dd></div>
      <div><dt>Tube length</dt><dd>{domain ? `${Number(domain.length_m.toPrecision(4))} m` : <Empty title={domainWhy ?? undefined} />}</dd></div>
    </dl>
    <table className="design-project__table" aria-label="Saved study templates">
      <thead><tr><th>Regime</th><th>Updated</th><th>Source</th><th /></tr></thead>
      <tbody>{templates === null ? <tr><td colSpan={4}>Loading…</td></tr>
        : !templates.length ? <tr><td><Empty /></td><td><Empty /></td><td><Empty /></td><td /></tr>
        : templates.map((item) => <tr key={item.regime} title={`Template ${shortDigest(item.template_digest)}`}>
          <td>{regimeLabel(item.regime)}</td><td>{shortWhen(item.updated_at)}</td><td>{sourceLabel(item.source)}</td>
          <td><button type="button" onClick={() => edit(item)}>Edit template</button></td>
        </tr>)}</tbody>
    </table>
    {templates ? <CfdRunsPanel projectId={projectId} versionId={versionId} componentId={component.id} templates={templates} onRunsChange={onRunsChange} /> : null}
    {templates ? <ReducedModelPublishPanel projectId={projectId} versionId={versionId} component={component} onChanged={onChanged} /> : null}
    {editing ? <p title="The current tube geometry is used when recording">Editing the {regimeLabel(editing)} template</p> : null}
    <form onSubmit={(event) => { event.preventDefault(); void record(); }} aria-label="Record a study template">
      {regimeField ? control(regimeField) : null}
      {shown.map((field) => <Fragment key={field.path}>
        {firstChoice && field.path === form?.inletChoice ? <div className="design-project__field">
          <label htmlFor="study-inlet-mode">Inlet specified by</label>
          <select id="study-inlet-mode" value={form?.inletChoice} onChange={(event) => form && setFormState({ ...form, inletChoice: event.target.value })}>
            {choices.map((item) => <option key={item.path} value={item.path}>{item.label}</option>)}
          </select><small>exactly one of these is sent</small></div> : null}
        {control(field)}
      </Fragment>)}
      {built?.reynolds != null ? <p>Re {Math.round(built.reynolds)}</p> : null}
      {built?.problems.length ? <ul aria-label="Study template problems">{built.problems.map((text) => <li key={text}>{text}</li>)}</ul> : null}
      {schemaWhy ? <p role="alert" className="design-project__error">{schemaWhy}</p> : null}
      <button type="submit" disabled={busy || !built?.contract}>Record {turbulent ? "turbulent" : "laminar"} study template</button>
    </form>
  </section>;
}
