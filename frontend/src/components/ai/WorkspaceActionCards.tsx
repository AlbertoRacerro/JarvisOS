import { useState } from "react";
import { API_BASE_URL } from "../../api/client";
import type { ActionOutcome, DirectiveReceipt } from "../../api/workspaceActions";
import { actionOriginLabel, actionStatePresentation, actionSummaryText } from "./workspaceActionPresentation";
import { studioProposalView } from "./studioProposalPresentation";

type Props = { actions: ActionOutcome[]; onApply(actionId: string, surface: ActionOutcome["surface"]): Promise<void>; onDismiss(actionId: string, surface: ActionOutcome["surface"]): Promise<void>; onUndo(actionId: string, surface: ActionOutcome["surface"]): Promise<void>; technicalDetails?: string | null; technicalInfo?: unknown };

export function isDirectiveReceipt(receipt: ActionOutcome["receipt"]): receipt is DirectiveReceipt {
  return Boolean(receipt && typeof receipt === "object" && "schema" in receipt && receipt.schema === "directive-receipt.v1");
}

function DirectiveReceiptView({
  action,
  receipt,
  busy,
  cardReason,
  onApply,
  onDismiss,
  onUndo,
}: Readonly<{
  action: ActionOutcome;
  receipt: DirectiveReceipt;
  busy: boolean;
  cardReason: string | null;
  onApply(): void;
  onDismiss(): void;
  onUndo(): void;
}>) {
  const presentation = actionStatePresentation(action.state);
  const nonAuthorizing = receipt.authorizes_operations === false;
  const conflicts = Array.isArray(receipt.conflicts) ? receipt.conflicts : [];
  const openQuestions = Array.isArray(receipt.open_questions) ? receipt.open_questions : [];
  const warnings = Array.isArray(receipt.warnings) ? receipt.warnings : [];
  const supersedes = Array.isArray(receipt.supersedes) ? receipt.supersedes : [];
  const replaces = Array.isArray(receipt.replaces) ? receipt.replaces : [];
  const intakeLinks = Array.isArray(receipt.intake_links) ? receipt.intake_links : [];
  const sourcesStatus = receipt.sources_status && typeof receipt.sources_status === "object"
    ? Object.entries(receipt.sources_status)
    : [];
  const hasAdvisory = typeof receipt.assistant_advisory === "string" && receipt.assistant_advisory.length > 0;
  const advisoryNonAuth = receipt.advisory_is_authoritative === false;
  const exposed = receipt.exposed_to_running_turn === true;

  return (
    <section
      className={`jarvis-action-card jarvis-action-card--${presentation.tone} jarvis-directive-receipt`}
      aria-label={`${presentation.label} ricevuta direttiva`}
      data-receipt-schema="directive-receipt.v1"
      data-directive-id={receipt.directive_id ?? undefined}
    >
      <header className="jarvis-directive-receipt__header">
        <strong>{presentation.label}</strong>
        {nonAuthorizing && (
          <span className="jarvis-directive-receipt__badge" role="note">
            Ricevuta non autorizzativa · nessun permesso operativo concesso
          </span>
        )}
        <span>{actionOriginLabel(action.origin)}</span>
      </header>
      <p>{actionSummaryText(action)}</p>
      <dl className="jarvis-directive-receipt__facts">
        {receipt.directive_id && (
          <div><dt>Direttiva</dt><dd><code>{receipt.directive_id}</code></dd></div>
        )}
        {receipt.supervisor_state && (
          <div><dt>Supervisore</dt><dd>{receipt.supervisor_state}</dd></div>
        )}
        {receipt.wake_outcome && (
          <div><dt>Sveglia</dt><dd>{receipt.wake_outcome}</dd></div>
        )}
        {receipt.undo_status && (
          <div><dt>Annullamento</dt><dd>{receipt.undo_status}</dd></div>
        )}
        <div>
          <dt>Esposta a turno in corso</dt>
          <dd>{exposed ? "Sì — ritrattazione registrata" : "No"}</dd>
        </div>
        {receipt.retraction_id && (
          <div><dt>Ritrattazione</dt><dd><code>{receipt.retraction_id}</code></dd></div>
        )}
      </dl>

      {typeof receipt.maintainer_verbatim === "string" && (
        <div className="jarvis-directive-receipt__section jarvis-directive-receipt__verbatim-block">
          <h4>Testo fedele del maintainer (autorevole)</h4>
          <pre className="jarvis-directive-receipt__verbatim">{receipt.maintainer_verbatim}</pre>
        </div>
      )}

      {hasAdvisory && (
        <div className="jarvis-directive-receipt__section jarvis-directive-receipt__advisory-block">
          <h4>
            {advisoryNonAuth
              ? "Analisi di supporto dell'assistente (non autorevole · non crea obblighi)"
              : "Analisi di supporto dell'assistente"}
          </h4>
          <pre className="jarvis-directive-receipt__advisory">{receipt.assistant_advisory}</pre>
        </div>
      )}

      {conflicts.length > 0 && (
        <div className="jarvis-directive-receipt__section jarvis-directive-receipt__conflicts">
          <h4>Conflitti e voci aperte sovrapposte ({conflicts.length})</h4>
          <ul>
            {conflicts.map((conflict, index) => (
              <li key={`${conflict.id}-${index}`}>
                <code>{conflict.id}</code> ({conflict.status}{conflict.lane ? ` · lane ${conflict.lane}` : ""}): {conflict.text}
              </li>
            ))}
          </ul>
        </div>
      )}

      {openQuestions.length > 0 && (
        <div className="jarvis-directive-receipt__section">
          <h4>Domande aperte ({openQuestions.length})</h4>
          <ul>
            {openQuestions.map((question, index) => (
              <li key={`${question}-${index}`}><code>{question}</code></li>
            ))}
          </ul>
        </div>
      )}

      {warnings.length > 0 && (
        <div className="jarvis-directive-receipt__section jarvis-directive-receipt__warnings">
          <h4>Avvisi ({warnings.length})</h4>
          <ul>
            {warnings.map((warning, index) => (
              <li key={index}>{warning}</li>
            ))}
          </ul>
        </div>
      )}

      {sourcesStatus.length > 0 && (
        <div className="jarvis-directive-receipt__section">
          <h4>Stato fonti</h4>
          <ul className="jarvis-directive-receipt__sources">
            {sourcesStatus.map(([source, status]) => (
              <li key={source}><strong>{source}</strong>: {status}</li>
            ))}
          </ul>
        </div>
      )}

      {(supersedes.length > 0 || replaces.length > 0 || intakeLinks.length > 0) && (
        <div className="jarvis-directive-receipt__section">
          <h4>Collegamenti</h4>
          <ul>
            {supersedes.length > 0 && <li><strong>Sostituisce direttive</strong>: {supersedes.join(", ")}</li>}
            {replaces.length > 0 && <li><strong>Sostituisce requisiti</strong>: {replaces.join(", ")}</li>}
            {intakeLinks.length > 0 && <li><strong>Voci collegate</strong>: {intakeLinks.map((entry) => JSON.stringify(entry)).join(" · ")}</li>}
          </ul>
        </div>
      )}

      <details className="jarvis-directive-receipt__meta">
        <summary>Metadati tecnici ricevuta</summary>
        <dl>
          {receipt.directive_sha256 && <div><dt>SHA-256 direttiva</dt><dd><code>{receipt.directive_sha256}</code></dd></div>}
          {typeof receipt.directive_bytes === "number" && <div><dt>Byte direttiva</dt><dd>{receipt.directive_bytes}</dd></div>}
          {receipt.verbatim_sha256 && <div><dt>SHA-256 testo fedele</dt><dd><code>{receipt.verbatim_sha256}</code></dd></div>}
          {typeof receipt.verbatim_bytes === "number" && <div><dt>Byte testo fedele</dt><dd>{receipt.verbatim_bytes}</dd></div>}
          {receipt.directive_path && <div><dt>Percorso direttiva</dt><dd><code>{receipt.directive_path}</code></dd></div>}
          {receipt.interaction_id && <div><dt>Interazione</dt><dd><code>{receipt.interaction_id}</code></dd></div>}
          {receipt.idempotency_key && <div><dt>Chiave idempotenza</dt><dd><code>{receipt.idempotency_key}</code></dd></div>}
          {receipt.provenance_class && <div><dt>Classe provenienza</dt><dd><code>{receipt.provenance_class}</code></dd></div>}
          {receipt.provenance_status && <div><dt>Esito provenienza</dt><dd>{receipt.provenance_status}</dd></div>}
          {typeof receipt.intake_committed === "boolean" && <div><dt>Intake registrato</dt><dd>{receipt.intake_committed ? "Sì" : "No"}</dd></div>}
          {Array.isArray(receipt.grants_permissions) && <div><dt>Permessi concessi</dt><dd>{receipt.grants_permissions.length ? receipt.grants_permissions.join(", ") : "nessuno"}</dd></div>}
          {Array.isArray(receipt.restored_ids) && receipt.restored_ids.length > 0 && <div><dt>ID ripristinati</dt><dd>{receipt.restored_ids.join(", ")}</dd></div>}
          {Array.isArray(receipt.missing_restore_ids) && receipt.missing_restore_ids.length > 0 && <div><dt>ID mancanti</dt><dd>{receipt.missing_restore_ids.join(", ")}</dd></div>}
        </dl>
      </details>

      {cardReason && <p className="jarvis-action-card__reason" role="alert">{cardReason}</p>}

      {action.state === "proposed" && (
        <div className="jarvis-action-card__buttons">
          <button type="button" className="jarvis-primary-button" disabled={busy} aria-label={`Applica ${actionSummaryText(action)}`} onClick={onApply}>Applica</button>
          <button type="button" className="jarvis-link-button" disabled={busy} aria-label={`Scarta ${actionSummaryText(action)}`} onClick={onDismiss}>Scarta</button>
        </div>
      )}
      {action.state === "applied" && action.undo_available && (
        <div className="jarvis-action-card__buttons">
          <button type="button" className="jarvis-link-button" disabled={busy} aria-label={`Annulla ${actionSummaryText(action)}`} onClick={onUndo}>Annulla</button>
        </div>
      )}
      {action.state === "applied" && action.result_revision && <small>Revisione {action.result_revision.split(":", 1)[0]}</small>}
    </section>
  );
}

function ColoredDiff({ text }: Readonly<{ text: string }>) {
  // The name of the file is written above already.
  const lines = text.replace(/\r\n/g, "\n").replace(/^--- .*\n\+\+\+ .*\n/, "").split("\n");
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

/** "3 comandi · 2 file modificati": what was done, and whether something on the disk is different now. */
export function doneOnComputer(actions: ActionOutcome[]): string {
  const applied = actions.filter((action) => action.state === "applied");
  const commands = actions.filter((action) => action.surface === "local_shell" && (action.state === "applied" || action.state === "undone")).length;
  const changed = applied.filter((action) => action.undo_available).length;
  const undone = actions.filter((action) => action.state === "undone").length;
  const parts = [
    commands ? `${commands} ${commands === 1 ? "comando" : "comandi"}` : null,
    changed ? `${changed} ${changed === 1 ? "modifica annullabile" : "modifiche annullabili"}` : null,
    undone ? `${undone} ${undone === 1 ? "annullata" : "annullate"}` : null
  ].filter(Boolean);
  return parts.length ? parts.join(" · ") : "Comandi riscritti";
}

/** The command itself; how it went is told only when it did not go well. */
export function rowTitle(action: ActionOutcome): string {
  const said = actionSummaryText(action);
  const ended = /^Comando eseguito \(exit (-?\d+)\): ([\s\S]*)$/.exec(said);
  if (!ended) return said;
  return ended[1] === "0" ? ended[2] : `Errore ${ended[1]} · ${ended[2]}`;
}

function DoneRow({ action, busy, error, onUndo }: Readonly<{ action: ActionOutcome; busy: boolean; error: string | null; onUndo(): void }>) {
  const state = action.state === "undone" ? " · annullato" : action.state === "applied" ? "" : " · non eseguito";
  return <div className="jarvis-done-row">
    <details><summary>{rowTitle(action)}{state}</summary>
      {action.state !== "applied" && action.reason ? <p>{action.reason}</p> : null}
      {action.changes.map((change, index) => {
        const text = change.after ?? "";
        const isDiff = action.surface === "local_files" || /^--- .*\n\+\+\+ /.test(text);
        return isDiff
          ? <div key={index} className="jarvis-file-diff"><small>{change.label}</small><ColoredDiff text={text} /></div>
          : <pre key={index}>{text}</pre>;
      })}
    </details>
    {action.state === "applied" && action.undo_available ? <button type="button" className="jarvis-link-button" disabled={busy} aria-label={`Annulla ${actionSummaryText(action)}`} onClick={onUndo}>Annulla</button> : null}
    {error ? <p className="jarvis-action-card__reason" role="alert">{error}</p> : null}
  </div>;
}

export default function WorkspaceActionCards({ actions, onApply, onDismiss, onUndo, technicalDetails, technicalInfo }: Props) {
  const [busyId, setBusyId] = useState<string | null>(null);
  const [cardErrors, setCardErrors] = useState<Record<string, string>>({});
  const run = async (action: ActionOutcome, fn: Props["onApply"]) => {
    const id = action.action_id;
    setBusyId(id);
    setCardErrors((current) => {
      if (!(id in current)) return current;
      const next = { ...current };
      delete next[id];
      return next;
    });
    try { await fn(id, action.surface); }
    catch (caught) {
      const message = caught instanceof Error ? caught.message : "Non sono riuscito ad aggiornare questa azione.";
      setCardErrors((current) => ({ ...current, [id]: message }));
    }
    finally { setBusyId(null); }
  };
  if (!actions.length && !technicalDetails && !technicalInfo) return null;
  const details = [
    technicalDetails,
    actions.length ? JSON.stringify(actions.map(({ request, request_digest, origin, result_revision }) => ({ request, request_digest, origin, result_revision })), null, 2) : null,
    technicalInfo ? JSON.stringify(technicalInfo, null, 2) : null
  ].filter(Boolean).join("\n\n");
  // What the chat did on the computer goes in one drawer, also a call it had to write again: only the row tells.
  const done = actions.filter((action) => (action.surface === "local_shell" || action.surface === "local_files") && action.state !== "proposed");
  const shown = actions.filter((action) => !done.includes(action));
  return <div className="jarvis-action-list">
    {done.length ? <details className="jarvis-action-compact"><summary><span>{doneOnComputer(done)}</span></summary>
      <div className="jarvis-action-compact__body">{done.map((action) => <DoneRow key={action.action_id} action={action} busy={busyId === action.action_id} error={cardErrors[action.action_id] ?? null} onUndo={() => void run(action, onUndo)} />)}</div></details> : null}
    {shown.map((action) => {
      const presentation = actionStatePresentation(action.state);
      const cardReason = (action.state === "refused" || action.state === "stale") && action.reason
        ? action.reason
        : cardErrors[action.action_id] ?? null;
      if (isDirectiveReceipt(action.receipt)) {
        return <DirectiveReceiptView
          key={action.action_id}
          action={action}
          receipt={action.receipt}
          busy={busyId === action.action_id}
          cardReason={cardReason}
          onApply={() => void run(action, onApply)}
          onDismiss={() => void run(action, onDismiss)}
          onUndo={() => void run(action, onUndo)}
        />;
      }
      const assistantWritten = (action.surface === "development" || action.surface === "decisions" || action.surface === "queue" || action.surface === "memory")
        && action.tier === "immediate"
        && action.state !== "refused"
        && action.state !== "stale";
      if (assistantWritten && action.state === "applied") {
        return <details className="jarvis-action-compact" key={action.action_id} aria-label={`${presentation.label} workspace action`}>
          <summary><span>{actionSummaryText(action)}</span></summary>
          <div className="jarvis-action-compact__body">
            {action.changes.length > 0 && <ul>{action.changes.map((change, index) => <li key={`${change.label}-${index}`}><strong>{change.label}</strong>: {change.before ? `${change.before} → ` : ""}{change.after ?? "—"}</li>)}</ul>}
            {cardReason && <p className="jarvis-action-card__reason" role="alert">{cardReason}</p>}
            <div className="jarvis-action-compact__footer">
              {action.undo_available && <button type="button" className="jarvis-link-button" disabled={busyId === action.action_id} aria-label={`Annulla ${actionSummaryText(action)}`} onClick={() => void run(action, onUndo)}>Annulla</button>}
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
        {action.state === "proposed" && <div className="jarvis-action-card__buttons"><button type="button" className="jarvis-primary-button" disabled={busyId === action.action_id} aria-label={`Applica ${actionSummaryText(action)}`} onClick={() => void run(action, onApply)}>Applica</button><button type="button" className="jarvis-link-button" disabled={busyId === action.action_id} aria-label={`Scarta ${actionSummaryText(action)}`} onClick={() => void run(action, onDismiss)}>Scarta</button></div>}
        {action.state === "applied" && action.undo_available && <button type="button" className="jarvis-link-button" disabled={busyId === action.action_id} aria-label={`Annulla ${actionSummaryText(action)}`} onClick={() => void run(action, onUndo)}>Annulla</button>}
        {action.state === "applied" && action.result_revision && <small>Revisione {action.result_revision.split(":", 1)[0]}</small>}
      </section>;
    })}
    {Boolean(details) && <details className="jarvis-action-technical"><summary>Dettagli tecnici</summary><pre>{details}</pre></details>}
  </div>;
}
