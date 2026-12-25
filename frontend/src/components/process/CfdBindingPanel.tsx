import { useEffect, useRef, useState } from "react";
import {
  getComponentGenericCfdRunEvents, getComponentGenericCfdSchema, listDesignComponents, listDesignVersions, type GenericCfdSchema,
} from "../../api/designProject";
import { listCfdEligibleRuns, type CfdBinding, type CfdEligibleRun, type StoredQuantity } from "../../api/processDraft";
import AppLink, { type Navigate } from "../../app/AppLink";
import { formatStaleReasons } from "../../pages/cfdGenericFlowSetup";
import { applyEvents, emptyConsole, type ConsoleState } from "../../pages/cfdRunConsole";
import { designViewHref } from "../../pages/designView";
import SourceChip from "./SourceChip";
import {
  CFD_STATUS_TEXT, cfdRecordRows, cfdRunErrorsText, cfdSettingRows, gateLabel, gateValueText, operatingPointText,
} from "./cfdBindingLogic";

type Bind = (componentId: string, runId: string) => void;
type FocusRef = (node: HTMLElement | null) => void;
const errorText = (cause: unknown) => (cause instanceof Error ? cause.message : "Lettura non riuscita.");

export function CfdRunList({ runs, onBind }: Readonly<{ runs: CfdEligibleRun[]; onBind: Bind }>) {
  const eligible = runs.filter((run) => run.eligible);
  const refused = runs.filter((run) => !run.eligible);
  const title = (run: CfdEligibleRun) => `${run.component_name} · simulazione ${run.run_id.slice(0, 8)} · ${run.finished_at ?? run.queued_at ?? ""}`;
  const value = (run: CfdEligibleRun) => (run.value_si == null ? "valore mancante" : `${run.value_si} ${run.unit}`);
  return (
    <div className="draft-cfd-link__runs" role="group" aria-label="Simulazioni di flusso">
      <p className="draft-hint">
        Caduta di pressione statica (pressure_drop_pa, Pa) letta dal risultato della simulazione, senza conversioni.
      </p>
      {!runs.length ? <p role="status">Nessuna simulazione di flusso in questo progetto.</p>
        : !eligible.length ? <p role="status">Nessuna simulazione idonea.</p> : null}
      <ul>
        {eligible.map((run) => (
          <li key={run.run_id}>
            <span>{title(run)}</span>
            <strong>{value(run)} · {run.label}</strong>
            <button type="button" aria-label={`Collega la simulazione ${run.run_id.slice(0, 8)}`} onClick={() => onBind(run.component_id, run.run_id)}>Collega</button>
          </li>
        ))}
      </ul>
      {refused.length ? (
        <details>
          <summary>Non idonee ({refused.length})</summary>
          <ul>
            {refused.map((run) => (
              <li key={run.run_id}>
                <span>{title(run)} · {value(run)}</span>
                <small>{run.refusal?.message}{run.refusal?.stale_reasons.length ? ` · ${formatStaleReasons(run.refusal.stale_reasons)}` : ""}</small>
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}

export function CfdLinkPicker({ workspaceId, draftId, buttonText, disabledReason, buttonRef, onBind }: Readonly<{
  workspaceId: string; draftId: string; buttonText: string; disabledReason?: string; buttonRef?: FocusRef; onBind: Bind;
}>) {
  const [open, setOpen] = useState(false);
  const [runs, setRuns] = useState<CfdEligibleRun[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const toggle = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    if (!open) return;
    let live = true;
    setRuns(null);
    setError(null);
    listCfdEligibleRuns(workspaceId, draftId)
      .then((next) => { if (live) setRuns(next); })
      .catch((cause: unknown) => { if (live) setError(errorText(cause)); });
    return () => { live = false; };
  }, [open, workspaceId, draftId]);
  return (
    <div className="draft-cfd-link__picker">
      <button type="button" ref={(node) => { toggle.current = node; buttonRef?.(node); }} aria-expanded={open}
        disabled={Boolean(disabledReason)} onClick={() => setOpen((value) => !value)}>{buttonText}</button>
      {disabledReason ? <p className="draft-hint">{disabledReason}</p> : null}
      {open && !disabledReason ? (
        error ? <p role="alert">{error}</p>
          // The list closes on a choice: focus goes to the button that stays, not to the page.
          : runs ? <CfdRunList runs={runs} onBind={(componentId, runId) => { toggle.current?.focus(); setOpen(false); onBind(componentId, runId); }} />
            : <p role="status">Lettura delle simulazioni…</p>
      ) : null}
    </div>
  );
}

function RunSettings({ binding, summaryRef }: Readonly<{ binding: CfdBinding; summaryRef?: FocusRef }>) {
  const [open, setOpen] = useState(false);
  const [schema, setSchema] = useState<GenericCfdSchema | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!open) return;
    let live = true;
    setError(null);
    getComponentGenericCfdSchema(binding.project_id, binding.version_id, binding.component_id)
      .then((next) => { if (live) setSchema(next); })
      .catch((cause: unknown) => { if (live) setError(errorText(cause)); });
    return () => { live = false; };
  }, [open, binding.project_id, binding.version_id, binding.component_id]);
  return (
    <details onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary ref={summaryRef}>Impostazioni del run e loro fonte</summary>
      {error ? <p role="alert">Unità non lette: {error} Chiudi e riapri per riprovare.</p> : null}
      <ul aria-label="Impostazioni del run collegato">
        {cfdSettingRows(binding.settings, schema?.settings ?? null, error ? "non disponibile" : "in lettura").map((row) => (
          <li key={row.name}>{row.name}: <strong>{row.value} {row.unit}</strong> · fonte {row.source}</li>
        ))}
      </ul>
    </details>
  );
}

function RunLog({ binding }: Readonly<{ binding: CfdBinding }>) {
  const [open, setOpen] = useState(false);
  const [log, setLog] = useState<ConsoleState | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!open) return;
    let live = true;
    setError(null);
    const read = async () => {
      let state = emptyConsole(binding.run_id);
      for (;;) {
        const page = await getComponentGenericCfdRunEvents(binding.project_id, binding.version_id, binding.component_id, binding.run_id, state.cursor);
        if (!live) return;
        const next = applyEvents(state, page);
        const more = page.events.length >= 500 && next.cursor > state.cursor;
        state = next;
        if (!more) break;
      }
      setLog(state);
    };
    read().catch((cause: unknown) => { if (live) setError(errorText(cause)); });
    return () => { live = false; };
  }, [open, binding.project_id, binding.version_id, binding.component_id, binding.run_id]);
  return (
    <details onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>Log della simulazione</summary>
      {error ? <p role="alert">{error}</p> : null}
      {log?.droppedLines ? <p className="draft-hint">Mostrate solo le ultime {log.lines.length} righe di log.</p> : null}
      <pre aria-label="Log della simulazione collegata">
        {log ? log.lines.map((entry) => `${entry.stream}: ${entry.line.replace(/\r?\n$/, "")}`).join("\n") || "Nessuna riga di log."
          : error ? "Log non letto. Chiudi e riapri per riprovare." : "Lettura…"}
      </pre>
    </details>
  );
}

type RunTarget =
  | { state: "reading" | "version_missing" | "component_missing" | "active" }
  | { state: "inactive"; label: string }
  | { state: "failed"; error: string };

/** Component ids differ between Design versions: the link names the bound run's version and exists only if it does. */
function DesignRunLink({ binding, navigate }: Readonly<{ binding: CfdBinding; navigate: Navigate }>) {
  const [target, setTarget] = useState<RunTarget>({ state: "reading" });
  const reasons = binding.stale_reasons.join();
  useEffect(() => {
    let live = true;
    setTarget({ state: "reading" });
    const read = async (): Promise<RunTarget> => {
      const set = await listDesignVersions(binding.project_id);
      const version = set.versions.find((item) => item.id === binding.version_id);
      if (!version) return { state: "version_missing" };
      const components = await listDesignComponents(binding.project_id, binding.version_id);
      if (!components.some((item) => item.id === binding.component_id)) return { state: "component_missing" };
      return set.active_version_id === version.id ? { state: "active" } : { state: "inactive", label: version.label };
    };
    read().then((next) => { if (live) setTarget(next); })
      .catch((cause: unknown) => { if (live) setTarget({ state: "failed", error: errorText(cause) }); });
    return () => { live = false; };
  }, [binding.project_id, binding.version_id, binding.component_id, reasons]);
  if (target.state === "reading") return <p className="draft-hint">Verifica della versione di Design del run…</p>;
  if (target.state === "version_missing") return <p className="draft-hint">Simulazione non apribile: la versione di Design del run collegato non esiste più.</p>;
  if (target.state === "component_missing") return <p className="draft-hint">Simulazione non apribile: il componente del run collegato non esiste più nella sua versione di Design.</p>;
  if (target.state === "failed") return <p role="alert">Simulazione non apribile: la versione di Design del run non si legge. {target.error}</p>;
  const href = designViewHref({ stage: "CFD", componentId: binding.component_id, node: "Physics", runId: binding.run_id, versionId: binding.version_id }, "");
  return (
    <AppLink href={href} navigate={navigate}>
      Apri la simulazione in Design → CFD → Physics{target.state === "inactive" ? ` (attiva la versione «${target.label}»)` : ""}
    </AppLink>
  );
}

/** A linked parameter: read-only, with where the number came from and whether Process may use it. */
export function CfdBoundValue({ workspaceId, draftId, label, stored, binding, navigate, rebindBlock, focusRef, onBind, onUnbind }: Readonly<{
  workspaceId: string; draftId: string; label: string; stored?: StoredQuantity; binding: CfdBinding;
  navigate?: Navigate; rebindBlock?: string; focusRef?: FocusRef; onBind: Bind; onUnbind: () => void;
}>) {
  const current = binding.status === "current";
  const source = stored?.source ? { ...stored.source, check_state: binding.status === "stale" ? ("stale" as const) : stored.source.check_state } : null;
  return (
    <section className={`draft-cfd-link${current ? "" : " is-stale"}`} aria-label={`${label} da risultato CFD`} data-status={binding.status}>
      <span className="draft-quantity__label-row"><span>{label}</span><SourceChip source={source} /></span>
      <p className="draft-cfd-link__value">
        <strong>{binding.value_si} {binding.unit}</strong> · {binding.label} · <span data-testid="cfd-link-status">{CFD_STATUS_TEXT[binding.status]}</span>
      </p>
      <p className="draft-hint">
        Origine: simulazione CFD {binding.run_id.slice(0, 8)} ({binding.solver_mode}{binding.run?.finished_at ? `, finita ${binding.run.finished_at}` : ""})
      </p>
      {current ? null : (
        <div role="alert" className="draft-cfd-link__reasons">
          <p>Il calcolo di Process non usa questo valore.</p>
          <ul>{binding.reasons.map((reason) => <li key={reason.code} title={reason.code}>{reason.message}</li>)}</ul>
          {binding.stale_reasons.length ? <p>Motivo: {formatStaleReasons(binding.stale_reasons)}</p> : null}
        </div>
      )}
      {binding.newer_run ? (
        <div role="status" className="draft-cfd-link__newer">
          <p>
            Esiste una simulazione più recente: {binding.newer_run.run_id.slice(0, 8)}, {binding.newer_run.value_si} {binding.newer_run.unit} · unvalidated.
            Il collegamento non cambia da solo.
          </p>
          <button type="button" disabled={Boolean(rebindBlock)} onClick={() => onBind(binding.component_id, binding.newer_run!.run_id)}>Ricollega a questa simulazione</button>
        </div>
      ) : null}
      <p className={binding.operating_point.status === "mismatch" ? "draft-cfd-link__warning" : "draft-hint"}>{operatingPointText(binding.operating_point)}</p>
      <p className="draft-hint">Effetti non modellati sul valore:</p>
      <ul className="draft-cfd-link__effects" aria-label="Effetti non modellati">
        {binding.skipped_effects.length ? binding.skipped_effects.map((effect) => <li key={effect.id}>{effect.label}: {effect.detail}</li>)
          : <li>Nessun effetto saltato registrato per {binding.observable}.</li>}
      </ul>
      <p className="draft-hint">Errori registrati: {cfdRunErrorsText(binding)}</p>
      {navigate ? <DesignRunLink binding={binding} navigate={navigate} /> : null}
      <RunSettings binding={binding} summaryRef={focusRef} />
      <details>
        <summary>Controlli di idoneità registrati</summary>
        <dl className="draft-results-inline">
          {binding.gates.map((gate) => (
            <div key={gate.gate}><dt>{gateLabel(gate.gate)}</dt><dd>{gateValueText(gate.value, gate.gate, binding.unit)} · {gate.passed ? "superato" : "non superato"}</dd></div>
          ))}
        </dl>
      </details>
      <RunLog key={binding.run_id} binding={binding} />
      <details>
        <summary>Tutti i campi del collegamento</summary>
        <dl className="draft-results-inline">
          {cfdRecordRows(binding).map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}
        </dl>
      </details>
      <CfdLinkPicker workspaceId={workspaceId} draftId={draftId} buttonText="Ricollega a un'altra simulazione" disabledReason={rebindBlock} onBind={onBind} />
      <button type="button" onClick={onUnbind}>Scollega (rimuove il valore)</button>
    </section>
  );
}
