import { useEffect, useState } from "react";
import { getComponentGenericCfdRunEvents, getComponentGenericCfdSchema, type GenericCfdSchema } from "../../api/designProject";
import { listCfdEligibleRuns, type CfdBinding, type CfdEligibleRun, type StoredQuantity } from "../../api/processDraft";
import AppLink, { type Navigate } from "../../app/AppLink";
import { formatStaleReasons } from "../../pages/cfdGenericFlowSetup";
import { applyEvents, emptyConsole, type ConsoleState } from "../../pages/cfdRunConsole";
import { designViewHref } from "../../pages/designView";
import SourceChip from "./SourceChip";
import {
  CFD_STATUS_TEXT, cfdRecordRows, cfdSettingRows, gateLabel, gateValueText, operatingPointText,
} from "./cfdBindingLogic";

type Bind = (componentId: string, runId: string) => void;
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

export function CfdLinkPicker({ workspaceId, draftId, buttonText, disabledReason, onBind }: Readonly<{
  workspaceId: string; draftId: string; buttonText: string; disabledReason?: string; onBind: Bind;
}>) {
  const [open, setOpen] = useState(false);
  const [runs, setRuns] = useState<CfdEligibleRun[] | null>(null);
  const [error, setError] = useState<string | null>(null);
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
      <button type="button" aria-expanded={open} disabled={Boolean(disabledReason)} onClick={() => setOpen((value) => !value)}>{buttonText}</button>
      {disabledReason ? <p className="draft-hint">{disabledReason}</p> : null}
      {open && !disabledReason ? (
        error ? <p role="alert">{error}</p>
          : runs ? <CfdRunList runs={runs} onBind={(componentId, runId) => { setOpen(false); onBind(componentId, runId); }} />
            : <p role="status">Lettura delle simulazioni…</p>
      ) : null}
    </div>
  );
}

function RunSettings({ binding }: Readonly<{ binding: CfdBinding }>) {
  const [open, setOpen] = useState(false);
  const [schema, setSchema] = useState<GenericCfdSchema | null>(null);
  useEffect(() => {
    if (!open) return;
    let live = true;
    getComponentGenericCfdSchema(binding.project_id, binding.version_id, binding.component_id)
      .then((next) => { if (live) setSchema(next); })
      .catch(() => { if (live) setSchema(null); });
    return () => { live = false; };
  }, [open, binding.project_id, binding.version_id, binding.component_id]);
  return (
    <details onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>Impostazioni del run e loro fonte</summary>
      <table aria-label="Impostazioni del run collegato">
        <thead><tr><th>Impostazione</th><th>Valore</th><th>Unità</th><th>Fonte</th></tr></thead>
        <tbody>
          {cfdSettingRows(binding.settings, schema?.settings ?? null).map((row) => (
            <tr key={row.name}><td>{row.name}</td><td>{row.value}</td><td>{row.unit}</td><td>{row.source}</td></tr>
          ))}
        </tbody>
      </table>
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
      {log?.droppedLines ? <p className="draft-hint">Mostrate le ultime {log.lines.length} righe; il log completo è in Design → CFD → Physics.</p> : null}
      <pre aria-label="Log della simulazione collegata">
        {log ? log.lines.map((entry) => `${entry.stream}: ${entry.line.replace(/\r?\n$/, "")}`).join("\n") || "Nessuna riga di log." : "Lettura…"}
      </pre>
    </details>
  );
}

/** A linked parameter: read-only, with where the number came from and whether Process may use it. */
export function CfdBoundValue({ workspaceId, draftId, label, stored, binding, navigate, onBind, onUnbind }: Readonly<{
  workspaceId: string; draftId: string; label: string; stored?: StoredQuantity; binding: CfdBinding;
  navigate?: Navigate; onBind: Bind; onUnbind: () => void;
}>) {
  const current = binding.status === "current";
  const source = stored?.source ? { ...stored.source, check_state: binding.status === "stale" ? ("stale" as const) : stored.source.check_state } : null;
  const errors = binding.run ? binding.run.observable_errors ?? [] : null;
  const designHref = designViewHref({ stage: "CFD", componentId: binding.component_id, node: "Physics", runId: binding.run_id }, "");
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
          <button type="button" onClick={() => onBind(binding.component_id, binding.newer_run!.run_id)}>Ricollega a questa simulazione</button>
        </div>
      ) : null}
      <p className={binding.operating_point.status === "mismatch" ? "draft-cfd-link__warning" : "draft-hint"}>{operatingPointText(binding.operating_point)}</p>
      <p className="draft-hint">Effetti non modellati sul valore:</p>
      <ul className="draft-cfd-link__effects" aria-label="Effetti non modellati">
        {binding.skipped_effects.length ? binding.skipped_effects.map((effect) => <li key={effect.id}>{effect.label}: {effect.detail}</li>)
          : <li>Nessun effetto saltato registrato per {binding.observable}.</li>}
      </ul>
      <p className="draft-hint">
        Errori registrati: {errors === null ? "non disponibili, la simulazione non si legge" : errors.join("; ") || "nessuno"}
      </p>
      {navigate ? <AppLink href={designHref} navigate={navigate}>Apri la simulazione in Design → CFD → Physics</AppLink> : null}
      <RunSettings binding={binding} />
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
      <CfdLinkPicker workspaceId={workspaceId} draftId={draftId} buttonText="Ricollega a un'altra simulazione" onBind={onBind} />
      <button type="button" onClick={onUnbind}>Scollega (rimuove il valore)</button>
    </section>
  );
}
