import { useEffect, useState } from "react";
import { API_BASE_URL } from "../../api/client";
import NumericInput from "../ui/NumericInput";
import { confirmPaperSketch, correctPaperSketch, dismissPaperSketch, getPaperSketch, getSurfaceBrief, handoffPaperSketch } from "../../api/workspaceActions";
import type { ActionOutcome, PaperSketch, SurfaceRef } from "../../api/workspaceActions";
import { actionOriginLabel, actionStatePresentation, actionSummaryText } from "./workspaceActionPresentation";
import { studioProposalView } from "./studioProposalPresentation";

type Props = { actions: ActionOutcome[]; onApply(actionId: string): Promise<void>; onDismiss(actionId: string): Promise<void>; onUndo(actionId: string): Promise<void>; paperSketch?: PaperSketch | null; processSurface?: SurfaceRef | null; processRevision?: string | null; onPaperChanged?: () => void; technicalDetails?: string | null; technicalInfo?: unknown };

const provenanceLabel: Record<PaperSketch["dimensions"][number]["provenance"], string> = {
  read_from_sketch: "Letta dallo schizzo", assumed: "Ipotizzata", unreadable: "Illeggibile", user_corrected: "Corretta da te"
};

function PaperSketchContents({ sketch, destination }: { sketch: PaperSketch; destination: "cad" | "process" }) {
  const measure = (key: string) => {
    const dim = sketch.dimensions.find(item => item.key === key);
    return !dim || dim.value === null ? "?" : `${dim.value} ${dim.unit}`;
  };
  const lines = destination === "cad"
    ? [
        ...sketch.parts.map(part => `Parte ${part.label ?? part.part_id} [${part.part_id}] (${part.kind}): ${[
          ...Object.entries(part.fixed).map(([name, value]) => `${name} = ${value}`),
          ...Object.entries(part.dimensions).map(([name, key]) => `${name} = ${measure(key)}`)
        ].join(", ")}`),
        ...sketch.cad_connections.map(link => `Collegamento ${link.source} → ${link.target}`)
      ]
    : [
        ...sketch.units.map(unit => `Unità ${unit.tag} (${unit.type})`),
        ...sketch.connections.map(link => `Collegamento ${link.source}.${link.source_port} → ${link.target}.${link.target_port}`),
        ...sketch.endpoints.map(end => `${end.kind === "feed" ? "Alimentazione" : "Prodotto"} ${end.tag ?? "(etichetta automatica)"} ${end.kind === "feed" ? "in" : "da"} ${end.unit}.${end.port}`)
      ];
  return <div className="jarvis-paper-sketch-contents">
    <p>Cosa verrà creato in {destination === "cad" ? "CAD" : "Process"}:</p>
    {lines.length ? lines.map((line, index) => <div key={index}>{line}</div>) : <p role="status">Nulla: lo schizzo non contiene {destination === "cad" ? "parti CAD" : "unità di processo"}.</p>}
  </div>;
}

function PaperSketchCard({ initial, processSurface, processRevision, onChanged }: { initial: PaperSketch; processSurface?: SurfaceRef | null; processRevision?: string | null; onChanged?: () => void }) {
  const [shown, setShown] = useState(initial);
  const [destination, setDestination] = useState<"cad" | "process">(initial.confirmed_destination ?? "cad");
  const [edits, setEdits] = useState<Record<string, { value: string; unit: string }>>({});
  const [processBase, setProcessBase] = useState<{ revision: string; draftId: string | null; summary: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<string | null>(null);
  const refreshProcessBase = () => {
    const surfaceRef: SurfaceRef = processSurface?.route_id === "design-process" ? processSurface : { route_id: "design-process" };
    return getSurfaceBrief(shown.workspace_id, surfaceRef)
      .then(brief => {
        if (brief.base_revision) {
          setProcessBase({ revision: brief.base_revision, draftId: brief.draft_id, summary: brief.summary });
        } else {
          setProcessBase(null);
        }
      })
      .catch(caught => {
        setProcessBase(null);
        setError(caught instanceof Error ? caught.message : "Schema Process non disponibile");
      });
  };
  useEffect(() => {
    setShown(initial);
    if (initial.confirmed_destination) {
      setDestination(initial.confirmed_destination);
    }
  }, [initial.revision, initial.confirmed_destination, initial.handoff_state, initial.handoff_error]);
  useEffect(() => {
    if (destination !== "process") {
      setProcessBase(null);
      return;
    }
    let active = true;
    const surfaceRef: SurfaceRef = processSurface?.route_id === "design-process" ? processSurface : { route_id: "design-process" };
    void getSurfaceBrief(shown.workspace_id, surfaceRef)
      .then(brief => {
        if (!active) return;
        if (brief.base_revision) {
          setProcessBase({ revision: brief.base_revision, draftId: brief.draft_id, summary: brief.summary });
        } else {
          setProcessBase(null);
        }
      })
      .catch(caught => {
        if (!active) return;
        setProcessBase(null);
        setError(caught instanceof Error ? caught.message : "Schema Process non disponibile");
      });
    return () => { active = false; };
  }, [destination, shown.workspace_id, shown.revision, processSurface?.route_id, processSurface?.draft_id, processRevision]);
  const missing = destination === "cad" ? shown.missing_cad : shown.missing_process;
  const baseRevision = destination === "process" ? processBase?.revision : null;
  const draftId = destination === "process" ? processBase?.draftId : null;
  const act = async (operation: () => Promise<PaperSketch | { destination: string; candidate_id?: string; draft_id?: string }>) => {
    setBusy(true); setError(null);
    try {
      const next = await operation();
      if ("revision" in next) {
        setShown(next);
        if (next.confirmed_destination) setDestination(next.confirmed_destination);
        setResult(null);
        onChanged?.();
      } else {
        setResult(next.destination === "cad" ? `Bozza CAD ${next.candidate_id ?? "creata"}` : `Bozza Process ${next.draft_id ?? "creata"}`);
        onChanged?.();
      }
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Operazione non riuscita");
      if (destination === "process") {
        void refreshProcessBase();
      }
      void getPaperSketch(shown.workspace_id, shown.thread_id).then(latest => {
        setShown(latest);
        if (latest.confirmed_destination) setDestination(latest.confirmed_destination);
        onChanged?.();
      }).catch(() => undefined);
    }
    finally { setBusy(false); }
  };
  return <section className="jarvis-cad-sketch-card jarvis-paper-sketch-card" aria-label="Paper sketch interpretation">
    <p><strong>{shown.name}</strong> · vista {shown.view} · revisione <code>{shown.revision.slice(0, 8)}</code></p>
    <p>{shown.draft_note}</p>
    <img src={`${API_BASE_URL}${destination === "process" && shown.process_preview_url ? shown.process_preview_url : shown.preview_url}`} alt={`Anteprima dello schizzo ${shown.name} con dimensioni e connessioni`} style={{ maxWidth: "100%", height: "auto", background: "#fff" }} />
    {(shown.missing_cad.length || shown.missing_process.length) ? <p>Le parti incomplete sono mostrate come schema non metrico, con le dimensioni illeggibili segnate da ?.</p> : null}
    <ul>{shown.dimensions.map(dim => <li key={dim.key}>
      <strong>{dim.label}</strong>: {dim.provenance === "unreadable" ? "?" : `${dim.value} ${dim.unit}`} · {provenanceLabel[dim.provenance]}
      {dim.basis ? ` (${dim.basis})` : null}
      {dim.original ? <small> · lettura originale: {dim.original.provenance} {dim.original.value ?? "?"} {dim.original.unit ?? ""}</small> : null}
      <div><NumericInput aria-label={`Correggi ${dim.label}`} value={edits[dim.key]?.value ?? ""}
        onValueChange={value => setEdits(current => ({ ...current, [dim.key]: { value, unit: current[dim.key]?.unit ?? dim.unit ?? "mm" } }))} />
        <input aria-label={`Unità ${dim.label}`} value={edits[dim.key]?.unit ?? dim.unit ?? "mm"}
          onChange={event => setEdits(current => ({ ...current, [dim.key]: { value: current[dim.key]?.value ?? "", unit: event.target.value } }))} />
        <button type="button" disabled={busy || !Number.isFinite(Number(edits[dim.key]?.value)) || !edits[dim.key]?.value || !edits[dim.key]?.unit}
          onClick={() => void act(() => correctPaperSketch(shown, dim.key, Number(edits[dim.key].value), edits[dim.key].unit))}>Correggi</button></div>
    </li>)}</ul>
    <label>Destinazione <select aria-label="Destinazione schizzo" value={destination}
      disabled={busy || Boolean(shown.confirmed_destination) || shown.handoff_state !== "idle"}
      onChange={event => {
        const nextDest = event.target.value as "cad" | "process";
        setDestination(nextDest);
        if (nextDest !== "process") setProcessBase(null);
        setError(null);
        setResult(null);
      }}>
      <option value="cad">CAD</option><option value="process">Process</option>
    </select></label>
    {destination === "process" ? (
      <p className="jarvis-paper-sketch-base" role="status">
        {processBase
          ? (processBase.revision === "new" || !processBase.draftId
            ? `Base Process: nuovo flowsheet (new)${processBase.summary ? ` · ${processBase.summary}` : ""}`
            : `Base Process: bozza ${processBase.draftId.slice(0, 8)} · revisione ${processBase.revision.slice(0, 12)}${processBase.summary ? ` · ${processBase.summary}` : ""}`)
          : "Caricamento base Process…"}
      </p>
    ) : null}
    <PaperSketchContents sketch={shown} destination={destination} />
    {missing.length ? <p role="status">Dimensioni richieste ancora illeggibili: {missing.join(", ")}</p> : null}
    {shown.handoff_state === "dismissed" ? <p role="status">Interpretazione scartata. Le normali azioni CAD e Process sono di nuovo disponibili.</p> : null}
    {shown.handoff_state === "failed" ? <p role="alert">Creazione bozza interrotta dopo l&apos;avvio della modifica{shown.handoff_error ? `: ${shown.handoff_error}` : ""}. Verifica le bozze esistenti o scarta questo schizzo.</p> : null}
    <div className="jarvis-action-card__buttons">
      <button type="button" disabled={busy || Boolean(missing.length) || shown.handoff_state !== "idle" || Boolean(shown.confirmed_destination) || (destination === "process" && !processBase)}
        onClick={() => void act(() => confirmPaperSketch(shown, destination, baseRevision, draftId))}>Conferma revisione {shown.revision.slice(0, 8)} per {destination === "cad" ? "CAD" : "Process"}</button>
      <button type="button" disabled={busy || Boolean(missing.length) || shown.confirmed_destination !== destination || shown.handoff_state !== "idle" || (destination === "process" && !processBase)}
        onClick={() => void act(() => handoffPaperSketch(shown, destination, baseRevision, draftId))}>Crea bozza {destination === "cad" ? "CAD" : "Process"}</button>
      <button type="button" className="jarvis-link-button" disabled={busy || (shown.handoff_state !== "idle" && shown.handoff_state !== "failed")}
        onClick={() => void act(() => dismissPaperSketch(shown))}>Scarta schizzo</button>
    </div>
    {error ? <p role="alert">{error}</p> : null}{result ? <p role="status">{result}</p> : null}
  </section>;
}

function ColoredDiff({ text }: Readonly<{ text: string }>) {
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  return (
    <div className="jarvis-diff" role="region" aria-label="Diff colorato">
      {lines.map((line, index) => {
        if (line.startsWith("+++") || line.startsWith("---")) {
          return (
            <div key={index} className="jarvis-diff__line jarvis-diff__line--file">
              <span className="jarvis-diff__gutter" aria-hidden="true">·</span>
              <span className="jarvis-diff__code">{line}</span>
            </div>
          );
        }
        if (line.startsWith("@@")) {
          return (
            <div key={index} className="jarvis-diff__line jarvis-diff__line--hunk">
              <span className="jarvis-diff__gutter" aria-hidden="true">@@</span>
              <span className="jarvis-diff__code">{line}</span>
            </div>
          );
        }
        if (line.startsWith("+")) {
          return (
            <div key={index} className="jarvis-diff__line jarvis-diff__line--add">
              <span className="jarvis-diff__gutter" aria-label="Aggiunta">+</span>
              <span className="jarvis-diff__code">{line.slice(1) || " "}</span>
            </div>
          );
        }
        if (line.startsWith("-")) {
          return (
            <div key={index} className="jarvis-diff__line jarvis-diff__line--del">
              <span className="jarvis-diff__gutter" aria-label="Rimossa">−</span>
              <span className="jarvis-diff__code">{line.slice(1) || " "}</span>
            </div>
          );
        }
        return (
          <div key={index} className="jarvis-diff__line jarvis-diff__line--ctx">
            <span className="jarvis-diff__gutter" aria-hidden="true"> </span>
            <span className="jarvis-diff__code">{line.startsWith(" ") ? line.slice(1) || " " : line || " "}</span>
          </div>
        );
      })}
    </div>
  );
}

function studioProposal(action: ActionOutcome) {
  const view = studioProposalView(action);
  if (!view) return null;
  return <div className="jarvis-studio-proposal">
    <p><strong>{view.title}</strong> · {view.category} · {view.mode === "update" ? "update selected draft" : "new draft"}</p>
    {view.question ? <p>{view.question}</p> : null}
    <div><strong>Engineering contract</strong>{view.groups.length ? view.groups.map((group) => <section key={group.title}><h4>{group.title}</h4><ul>{group.rows.map((row, index) => <li key={index}>{row}</li>)}</ul></section>) : <p>Review the proposed contract in technical details.</p>}</div>
    <div><strong>Assumptions and limits</strong><p>{view.assumptions}</p><p>Apply creates a draft only. Test and Publish remain separate actions; scientific status is unqualified.</p></div>
    <details className="jarvis-file-diff"><summary>Python source diff</summary><ColoredDiff text={view.sourceDiff} /></details>
  </div>;
}

function formatSketchSource(source: { stored?: { candidate_id: string; part_id: string }; assumed?: string }): string {
  if (source.stored) return `dal progetto salvato (${source.stored.part_id})`;
  if (source.assumed) return `ipotesi: ${source.assumed}`;
  return "sorgente non specificata";
}

function CadSketchCard({
  action,
  onPromoteResult,
}: {
  action: ActionOutcome;
  onPromoteResult?: (message: string) => void;
}) {
  const sketch = action.sketch;
  const [promoting, setPromoting] = useState(false);
  const [promotedId, setPromotedId] = useState<string | null>(null);
  const [promoteError, setPromoteError] = useState<string | null>(null);
  if (!sketch) return null;

  const handlePromote = async () => {
    setPromoting(true);
    setPromoteError(null);
    try {
      const response = await fetch(`${API_BASE_URL}${sketch.promote_url}`, { method: "POST" });
      if (!response.ok) {
        const body = await response.json().catch(() => null) as { detail?: { error?: string } | string } | null;
        const msg = typeof body?.detail === "string"
          ? body.detail
          : body?.detail && typeof body.detail === "object" && body.detail.error
            ? body.detail.error
            : `Salvataggio bozza non riuscito (${response.status})`;
        throw new Error(msg);
      }
      const candidate = await response.json() as { id: string };
      setPromotedId(candidate.id);
      onPromoteResult?.(`Bozza salvata in Design → CAD (${candidate.id.slice(0, 8)}).`);
    } catch (err) {
      setPromoteError(err instanceof Error ? err.message : "Salvataggio bozza non riuscito.");
    } finally {
      setPromoting(false);
    }
  };

  return (
    <div className="jarvis-cad-sketch-card">
      <p>{sketch.draft_note}</p>
      <div className="jarvis-cad-sketch-card__preview">
        <img
          src={`${API_BASE_URL}${sketch.preview_url}`}
          alt={sketch.draft_note}
          style={{ maxWidth: "100%", height: "auto", background: "#fff", border: "1px solid var(--border-subtle, #ddd)", borderRadius: "4px" }}
        />
      </div>
      {sketch.parts.length > 0 && (
        <ul>
          {sketch.parts.map((part) => (
            <li key={part.part_id}>
              <strong>{part.label ? `${part.label} (${part.kind})` : `${part.part_id} (${part.kind})`}</strong>
              {": "}
              {part.dimensions}
              {" — "}
              <em>{formatSketchSource(part.source)}</em>
            </li>
          ))}
        </ul>
      )}
      <div className="jarvis-action-card__buttons">
        {sketch.stl_url && (
          <a
            href={`${API_BASE_URL}${sketch.stl_url}`}
            download={`sketch-${sketch.sketch_id.slice(0, 8)}.stl`}
            className="jarvis-link-button"
          >
            Scarica STL
          </a>
        )}
        <button
          type="button"
          className="jarvis-primary-button"
          disabled={promoting || Boolean(promotedId)}
          onClick={() => void handlePromote()}
        >
          {promotedId ? "Bozza salvata in Design → CAD" : promoting ? "Salvataggio…" : "Salva come bozza in Design → CAD"}
        </button>
      </div>
      {promoteError && <p className="jarvis-action-card__reason" role="alert">{promoteError}</p>}
    </div>
  );
}

export default function WorkspaceActionCards({ actions, onApply, onDismiss, onUndo, paperSketch, processSurface, processRevision, onPaperChanged, technicalDetails, technicalInfo }: Props) {
  const [busyId, setBusyId] = useState<string | null>(null);
  const [cardErrors, setCardErrors] = useState<Record<string, string>>({});
  const run = async (id: string, fn: (actionId: string) => Promise<void>) => {
    setBusyId(id);
    setCardErrors((current) => {
      if (!(id in current)) return current;
      const next = { ...current };
      delete next[id];
      return next;
    });
    try { await fn(id); }
    catch (caught) {
      const message = caught instanceof Error ? caught.message : "Non sono riuscito ad aggiornare questa azione.";
      setCardErrors((current) => ({ ...current, [id]: message }));
    }
    finally { setBusyId(null); }
  };
  if (!actions.length && !technicalDetails && !technicalInfo && !paperSketch) return null;
  const details = [
    technicalDetails,
    actions.length ? JSON.stringify(actions.map(({ request, request_digest, origin, result_revision }) => ({ request, request_digest, origin, result_revision })), null, 2) : null,
    technicalInfo ? JSON.stringify(technicalInfo, null, 2) : null
  ].filter(Boolean).join("\n\n");
  return <div className="jarvis-action-list">
    {paperSketch ? <PaperSketchCard initial={paperSketch} processSurface={processSurface} processRevision={processRevision} onChanged={onPaperChanged} /> : null}
    {actions.map((action) => {
      const presentation = actionStatePresentation(action.state);
      const cardReason = (action.state === "refused" || action.state === "stale") && action.reason
        ? action.reason
        : cardErrors[action.action_id] ?? null;
      const assistantWritten = (action.surface === "development" || action.surface === "decisions" || action.surface === "queue" || action.surface === "memory" || action.surface === "local_files" || action.surface === "local_shell")
        && action.tier === "immediate"
        && action.state !== "refused"
        && action.state !== "stale";
      if (assistantWritten && action.state === "applied") {
        return <details className="jarvis-action-compact" key={action.action_id} aria-label={`${presentation.label} workspace action`}>
          <summary><span>{actionSummaryText(action)}</span></summary>
          <div className="jarvis-action-compact__body">
            {action.surface === "local_files" && action.changes.map((change, index) => (
              <div key={`${change.label}-${index}`} className="jarvis-file-diff"><small>{change.label}</small><ColoredDiff text={change.after ?? ""} /></div>
            ))}
            {action.surface === "local_shell" && action.changes.map((change, index) => (
              <pre key={`${change.label}-${index}`}>{change.after ?? ""}</pre>
            ))}
            {action.surface !== "local_files" && action.surface !== "local_shell" && action.changes.length > 0 && <ul>{action.changes.map((change, index) => <li key={`${change.label}-${index}`}><strong>{change.label}</strong>: {change.before ? `${change.before} → ` : ""}{change.after ?? "—"}</li>)}</ul>}
            <div className="jarvis-action-compact__footer">
              {action.undo_available && <button type="button" className="jarvis-link-button" disabled={busyId === action.action_id} aria-label={`Annulla ${actionSummaryText(action)}`} onClick={() => void run(action.action_id, onUndo)}>Annulla</button>}
              {action.result_revision && <small>Revisione {action.result_revision.split(":", 1)[0]}</small>}
            </div>
          </div>
        </details>;
      }
      return <section className={`jarvis-action-card jarvis-action-card--${presentation.tone}`} key={action.action_id} aria-label={`${presentation.label} workspace action`}>
        <header>
          <strong>{presentation.label}</strong>
          {assistantWritten && <span className="jarvis-assistant-badge">scritto dall&apos;assistente</span>}
          <span>{actionOriginLabel(action.origin)}</span>
        </header>
        <p>{actionSummaryText(action)}</p>
        {studioProposal(action)}
        {action.sketch && <CadSketchCard action={action} />}
        {action.surface === "local_files" && action.changes.length > 0 && action.changes.map((change, index) => (
          <details key={`${change.label}-${index}`} className="jarvis-file-diff" open={action.state === "proposed"}>
            <summary>Diff · <code>{change.label}</code></summary>
            <ColoredDiff text={change.after ?? ""} />
          </details>
        ))}
        {action.surface === "local_shell" && action.changes.length > 0 && action.changes.map((change, index) => (
          <details key={`${change.label}-${index}`} className="jarvis-file-diff" open={action.state === "proposed"}>
            <summary>Shell · <code>{change.label}</code></summary>
            <pre>{change.after ?? ""}</pre>
          </details>
        ))}
        {action.surface !== "studio" && action.surface !== "local_files" && action.surface !== "local_shell" && !action.sketch && action.changes.length > 0 && <ul>{action.changes.map((change, index) => <li key={`${change.label}-${index}`}><strong>{change.label}</strong>: {change.before ? `${change.before} → ` : ""}{change.after ?? "—"}</li>)}</ul>}
        {cardReason && <p className="jarvis-action-card__reason" role="alert">{cardReason}</p>}
        {action.state === "proposed" && <div className="jarvis-action-card__buttons"><button type="button" className="jarvis-primary-button" disabled={busyId === action.action_id} aria-label={`Applica ${actionSummaryText(action)}`} onClick={() => void run(action.action_id, onApply)}>Applica</button><button type="button" className="jarvis-link-button" disabled={busyId === action.action_id} aria-label={`Scarta ${actionSummaryText(action)}`} onClick={() => void run(action.action_id, onDismiss)}>Scarta</button></div>}
        {action.state === "applied" && action.undo_available && <button type="button" className="jarvis-link-button" disabled={busyId === action.action_id} aria-label={`Annulla ${actionSummaryText(action)}`} onClick={() => void run(action.action_id, onUndo)}>Annulla</button>}
        {action.state === "applied" && action.result_revision && <small>Revisione {action.result_revision.split(":", 1)[0]}</small>}
      </section>;
    })}
    {Boolean(details) && <details className="jarvis-action-technical"><summary>Dettagli tecnici</summary><pre>{details}</pre></details>}
  </div>;
}
