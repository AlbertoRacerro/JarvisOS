import { type Ref, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  CodingRequestError,
  controlRelaySupervisor,
  answerRelayQuestion,
  type RelayControlAction,
  readRelayMonitor,
  readRelayMonitorTimeline,
  type RelayMonitorItem,
  type RelayMonitorSnapshot,
  type RelayWorker,
} from "../../api/coding";

// The server bounds and checks the owner snapshot, timeline and maintainer actions.
const POLL_MS = 3000;
const PAGES_PER_POLL = 5;
const ITEMS_KEPT = 600;

const STATE_LABELS: Record<string, string> = {
  running: "in corso", queued: "in coda", checkpointed: "in corso",
  verified_complete: "completato", held: "fermo per una verifica", paused: "in pausa",
  waiting: "in attesa", idle: "in attesa", stopped: "supervisore non attivo", unknown: "sconosciuto",
};
const NEXT_STEPS: Record<string, string> = {
  running: "prosegue fino al prossimo punto sicuro", queued: "inizia da solo quando arriva il suo turno",
  checkpointed: "riprende dal punto salvato", verified_complete: "attende un nuovo lavoro",
  held: "scrivi a Claude in chat per decidere come proseguire", paused: "premi Riprendi supervisore per continuare",
  waiting: "riprende da solo quando può continuare", idle: "attende un nuovo lavoro",
  stopped: "premi Riavvia supervisore per avviarlo; se non riparte, scrivi a Claude in chat", unknown: "verifica lo stato del supervisore",
};

const REFUSAL_MESSAGES: Record<string, string> = {
  hostops_spool_unavailable: "Impossibile avviare il supervisore: canale di avvio host non disponibile. Scrivi a Claude in chat.",
  start_already_requested: "Avvio del supervisore già richiesto: attendi qualche istante.",
  hostops_request_refused: "Richiesta di avvio rifiutata dal servizio host. Scrivi a Claude in chat.",
  hostops_request_failed: "Avvio del supervisore non riuscito. Scrivi a Claude in chat.",
  owner_liveness_unknown: "Stato del processo supervisore sconosciuto: impossibile riavviare ora.",
  confirmation_required: "Conferma richiesta prima di fermare il supervisore.",
  roadmap_busy: "Piano occupato da un altro aggiornamento: riprova tra poco.",
  control_busy: "Controllo occupato: riprova tra poco.",
  owner_state_missing: "Stato del supervisore non disponibile.",
};

// The terminal marks (⏺, ⎿) are missing from common UI fonts; the browser shows the same kinds with plain glyphs.
const KIND_MARKS: Record<RelayMonitorItem["kind"], string> = {
  message: "●", thinking: "◦", agent: "◆", tool: "▸", output: "↳", edit: "▸", error: "✗", done: "✓", turn: "──", mission: "──", gap: "…",
};

const KIND_LABELS: Partial<Record<RelayMonitorItem["kind"], string>> = {
  done: "Turn finished:",
  error: "Error:",
};

// What a person reads by default: the model's words, not the commands it runs or what they print.
const READABLE = new Set<RelayMonitorItem["kind"]>(["message", "thinking", "agent", "error", "done", "turn", "gap"]);
const QUIET_MINUTES = 10;

function readableText(item: RelayMonitorItem): string {
  if (item.kind === "turn") return "Nuovo turno";
  if (item.kind === "done") return item.failed ? "Turno finito con un errore" : "Turno finito";
  if (item.kind === "agent") return `Avvia un sottoagente: ${item.text}`;
  return item.agent ? `Sottoagente: ${item.text}` : item.text;
}

function minutes(from: string | null | undefined, to: string | undefined): number | null {
  const value = (Date.parse(to ?? "") - Date.parse(from ?? "")) / 60000;
  return Number.isFinite(value) ? Math.max(0, Math.round(value)) : null;
}

function span(value: number): string {
  return value < 60 ? `${value} min` : `${Math.floor(value / 60)} h ${value % 60} min`;
}

function WorkerCard({ worker, at }: Readonly<{ worker: RelayWorker; at?: string }>) {
  const running = minutes(worker.started_at, at);
  const silent = minutes(worker.last_at, at);
  const quiet = silent !== null && silent >= QUIET_MINUTES;
  const last = worker.notes[worker.notes.length - 1];
  const earlier = worker.notes.slice(0, -1);
  return <li data-quiet={quiet ? "true" : undefined}>
    <strong>{worker.label}</strong>
    <span>{worker.calculation ? "calcolo" : worker.worker ?? "worker"}{running === null ? "" : ` · da ${span(running)}`}{quiet ? ` · non scrive da ${span(silent)}` : ""}</span>
    {last ? <p>{last}</p> : null}
    {earlier.length ? <details><summary>Prima</summary>{earlier.map((note, index) => <p key={index}>{note}</p>)}</details> : null}
  </li>;
}

function words(code: string): string {
  return code.replace(/[_|]/g, " ");
}

export function RelayMonitorView({ snapshot, items, error, connected, timelineRef, busyAction, actionFeedback, onControl, onAnswerQuestion, otherDrafts, onOtherDraftChange, showCommands = true, onShowCommands }: Readonly<{
  snapshot: RelayMonitorSnapshot | null;
  items: readonly RelayMonitorItem[];
  error: string | null;
  connected: boolean;
  timelineRef?: Ref<HTMLOListElement>;
  busyAction?: string | null;
  actionFeedback?: string | null;
  onControl?: (action: RelayControlAction) => void;
  onAnswerQuestion?: (questionId: string, answer: { option_index?: number; custom_text?: string }) => void;
  otherDrafts?: Readonly<Record<string, string>>;
  onOtherDraftChange?: (questionId: string, text: string) => void;
  showCommands?: boolean;
  onShowCommands?: (show: boolean) => void;
}>) {
  const [confirmStop, setConfirmStop] = useState(false);
  const state = snapshot?.state ?? "unknown";
  const ownerStopped = snapshot?.owner === false;
  const startPending = ownerStopped && snapshot?.start_pending === true;
  const startProblem = ownerStopped ? snapshot?.start_problem ?? null : null;
  const label = snapshot?.stop ? "fermato da te"
    : startPending ? "avvio richiesto"
    : snapshot?.restart && !ownerStopped ? "riavvio richiesto"
    : state === "waiting"
      ? snapshot?.wait_kind === "network" ? "in attesa della rete" : snapshot?.wait_kind === "quota" ? "in attesa della quota"
        : snapshot?.wait_kind === "jobs" ? "in attesa di lavori lunghi" : "in attesa"
      : STATE_LABELS[state] ?? "sconosciuto";
  const nextStep = snapshot?.stop
    ? (ownerStopped ? "premi Riavvia supervisore per annullare l'arresto e farlo ripartire" : "premi Riprendi supervisore per annullare l'arresto, oppure Riavvia supervisore")
    : startPending ? "attendi che il servizio host avvii il supervisore"
    : startProblem === "refused" ? "avvio rifiutato dal servizio di sistema; scrivi a Claude in chat"
    : startProblem ? "avvio del supervisore non riuscito; puoi riprovare con Riavvia supervisore o scrivere a Claude in chat"
    : snapshot?.restart && !ownerStopped ? "si riavvia da solo al prossimo punto sicuro"
    : state === "waiting" && snapshot?.wait_kind === "network" ? "riprende da solo quando torna la rete"
    : state === "waiting" && snapshot?.wait_kind === "quota" ? "riprende da solo quando torna la quota"
    : state === "waiting" && snapshot?.wait_kind === "jobs" ? "riprende da solo quando finiscono i lavori lunghi"
    : ownerStopped && state === "waiting" ? "il processo supervisore non è attivo: premi Riavvia supervisore per avviarlo"
    : NEXT_STEPS[state] ?? NEXT_STEPS.unknown;
  const startErrorMessage = startProblem === "refused"
    ? "Richiesta di avvio rifiutata dal servizio host. Scrivi a Claude in chat."
    : startProblem ? "Avvio del supervisore non riuscito. Puoi riprovare o scrivere a Claude in chat." : null;
  const canResume = Boolean(snapshot?.roadmap?.paused && !(ownerStopped && snapshot?.stop)) || Boolean(snapshot?.stop && !ownerStopped);
  const canRestart = snapshot != null && snapshot.owner != null && (ownerStopped ? !startPending : snapshot.restart !== true || snapshot.stop === true);
  const mission = snapshot?.mission ?? null;
  const turn = snapshot?.turn ?? {};
  const rawLaunchError = typeof snapshot?.launch_error?.message === "string"
    ? snapshot.launch_error.message.replace(/\s+/g, " ").trim()
    : "";
  const launchError = rawLaunchError.length > 220
    ? `${rawLaunchError.slice(0, 219).trimEnd()}…`
    : rawLaunchError;
  const visibleItems = items.filter((item) => (showCommands || READABLE.has(item.kind))
    && !(launchError && item.kind === "error" && item.text.replace(/\s+/g, " ").trim() === launchError));
  const lastItem = items[items.length - 1];
  const lastAction = [...items].reverse().find((item) => item.kind === "tool");
  const doing = !showCommands && state === "running" && lastItem?.kind !== "done" ? lastAction?.says : null;
  const workers = snapshot?.workers ?? [];
  const alerts = [...(snapshot?.incidents ?? []), ...(snapshot?.problems ?? [])];
  return <section className="coding-control-section coding-relay-monitor" aria-label="Relay owner">
    <header>
      <h3>Relay owner</h3>
      <span className="coding-state" data-state={state}>{label}</span>
      <span>{nextStep}</span>
      <span>{snapshot?.owner === true ? "owner process alive" : snapshot?.owner === false ? "owner process not running" : "owner liveness unknown"}{connected ? "" : " · reconnecting"}</span>
    </header>
    {onControl ? <div className="coding-relay-controls" role="group" aria-label="Controlli supervisore">
      <span>{snapshot?.stop ? "Arresto richiesto" : startPending ? "Avvio richiesto" : snapshot?.restart && !ownerStopped ? "Riavvio richiesto" : snapshot?.roadmap?.paused ? "In pausa" : snapshot?.roadmap?.enabled ? `Ciclo ${snapshot.roadmap.cycle ?? "—"} in corso` : "Piano non attivo"}</span>
      <button type="button" disabled={busyAction != null || !snapshot?.roadmap?.enabled || snapshot.roadmap.paused === "maintainer_stop"} onClick={() => onControl("pause")}>Metti in pausa</button>
      <button type="button" disabled={busyAction != null || !canResume} onClick={() => onControl("resume")}>Riprendi supervisore</button>
      <button type="button" disabled={busyAction != null || !canRestart} onClick={() => onControl("graceful_restart")}>Riavvia supervisore</button>
      <button type="button" disabled={busyAction != null || !snapshot || snapshot.stop === true} onClick={() => setConfirmStop(true)}>Ferma supervisore</button>
      {confirmStop ? <div role="alertdialog" aria-label="Conferma arresto"><p>Vuoi fermare il supervisore? Non ripartirà da solo.</p>
        <button type="button" onClick={() => setConfirmStop(false)}>Annulla</button>
        <button type="button" disabled={busyAction != null} onClick={() => { setConfirmStop(false); onControl("stop"); }}>Conferma arresto</button></div> : null}
      {actionFeedback ? <span role="status">{actionFeedback}</span> : startErrorMessage ? <span role="status">{startErrorMessage}</span> : null}
    </div> : null}
    {launchError ? <p className="coding-relay-launch-error" role="status">Errore avvio Relay: {launchError}</p> : null}
    {snapshot?.open_questions?.length ? <div className="coding-relay-questions" role="region" aria-label="Open maintainer questions">{snapshot.open_questions.map((question) => <div key={question.id}>
      <p>{question.prompt}</p>
      {question.options.map((option) => <div key={option.index}>{onAnswerQuestion ? <button type="button" disabled={busyAction != null} onClick={() => onAnswerQuestion(question.id, { option_index: option.index })}>{option.label}{option.recommended ? " (consigliata)" : ""}</button> : <span>{option.label}</span>}{option.consequence ? <span> · {option.consequence}</span> : null}</div>)}
      {onAnswerQuestion ? <div><label>Altro <input maxLength={400} value={otherDrafts?.[question.id] ?? ""} onChange={(event) => onOtherDraftChange?.(question.id, event.target.value)} /></label><button type="button" disabled={busyAction != null || !(otherDrafts?.[question.id] ?? "").trim()} onClick={() => onAnswerQuestion(question.id, { custom_text: otherDrafts?.[question.id] })}>Invia</button></div> : null}
    </div>)}</div> : null}
    {snapshot === null && !error ? <p className="coding-control-note">Reading owner state…</p> : null}
    {error ? <p className="coding-control-empty" role="status">Owner state unavailable: {words(error)}</p> : null}
    {snapshot && state === "unknown" ? <p className="coding-control-empty" role="status">The owner state cannot be determined{snapshot.reason ? ` (${words(snapshot.reason)})` : ""}. Nothing is shown as running.</p> : null}
    {mission ? <dl className="coding-relay-summary">
      {showCommands ? <><dt>Mission</dt><dd><code>{mission.id}</code>{mission.task ? ` · task ${mission.task}` : ""}{mission.agent ? ` · ${mission.agent}` : ""}</dd></> : null}
      {mission.label ? <><dt>Task</dt><dd>{mission.label}</dd></> : null}
      {showCommands && turn.turn ? <><dt>Turn</dt><dd>{turn.turn}{turn.status ? ` · ${words(turn.status)}` : turn.running ? " · in progress" : ""}</dd></> : null}
      {turn.next_step ? <><dt>Next step</dt><dd>{turn.next_step}</dd></> : null}
      {snapshot?.question && !snapshot.open_questions?.length ? <><dt>Domanda aperta</dt><dd>{snapshot.question}</dd></> : null}
    </dl> : snapshot && state !== "unknown" ? <p className="coding-control-note">No mission is active{snapshot.roadmap?.enabled ? " · roadmap mode on" : ""}.</p> : null}
    {alerts.length ? <ul className="coding-relay-alerts">{alerts.map((code) => <li key={code}>{words(code)}</li>)}</ul> : null}
    {workers.length ? <ul className="coding-relay-workers" aria-label="Lavori in parallelo">{workers.map((worker) => <WorkerCard key={worker.id} worker={worker} at={snapshot?.at} />)}</ul> : null}
    {onShowCommands ? <label className="coding-relay-commands"><input type="checkbox" checked={showCommands} onChange={(event) => onShowCommands(event.target.checked)} /> Mostra i comandi</label> : null}
    {visibleItems.length ? <ol className="coding-relay-timeline" data-readable={showCommands ? undefined : "true"} aria-label="Owner timeline" ref={timelineRef}>{visibleItems.map((item) => {
      const text = showCommands ? `${KIND_LABELS[item.kind] ? `${KIND_LABELS[item.kind]} ` : ""}${item.text}` : readableText(item);
      const line = <><span className="coding-relay-mark" aria-hidden="true">{item.failed && item.kind === "output" ? "✗" : KIND_MARKS[item.kind] ?? item.mark}</span> {text}</>;
      return <li key={`${item.session}/${item.turn}/${item.offset}/${item.kind}/${item.text.slice(0, 40)}`} data-kind={item.kind} data-failed={item.failed ? "true" : undefined}>
        {item.detail ? <details><summary>{line}</summary><pre>{item.detail}</pre></details> : line}
      </li>;
    })}</ol> : snapshot && !error ? <p className="coding-control-note">No timeline events yet.</p> : null}
    {doing ? <p className="coding-relay-doing"><strong>Adesso:</strong> {doing}</p> : null}
  </section>;
}

// A half-written answer survives a look at another view.
let keptDrafts: Record<string, string> = {};

export default function RelayMonitorPanel() {
  const [snapshot, setSnapshot] = useState<RelayMonitorSnapshot | null>(null);
  const [items, setItems] = useState<readonly RelayMonitorItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [connected, setConnected] = useState(true);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [actionFeedback, setActionFeedback] = useState<string | null>(null);
  const [otherDrafts, setOtherDrafts] = useState<Record<string, string>>(keptDrafts);
  useEffect(() => { keptDrafts = otherDrafts; }, [otherDrafts]);
  const [showCommands, setShowCommands] = useState(false);
  const runAction = async (name: string, call: () => ReturnType<typeof controlRelaySupervisor>) => {
    setBusyAction(name); setActionFeedback(null);
    try {
      const result = await call();
      if (result.snapshot) setSnapshot(result.snapshot);
      setActionFeedback(
        result.state === "ok"
          ? "Operazione richiesta"
          : (result.reason && REFUSAL_MESSAGES[result.reason]) || "Operazione non riuscita",
      );
    } catch {
      setActionFeedback("Operazione non riuscita");
    } finally { setBusyAction(null); }
  };
  const cursor = useRef<string | null>(null);
  const timeline = useRef<HTMLOListElement>(null);
  const pinned = useRef(true);

  // Terminal behaviour: stay on the newest line unless the reader has scrolled up.
  useLayoutEffect(() => {
    const list = timeline.current;
    if (list && pinned.current) list.scrollTop = list.scrollHeight;
  }, [items, showCommands]);
  useEffect(() => {
    const list = timeline.current;
    if (!list) return undefined;
    const onScroll = () => { pinned.current = list.scrollHeight - list.scrollTop - list.clientHeight < 24; };
    list.addEventListener("scroll", onScroll);
    return () => list.removeEventListener("scroll", onScroll);
  }, [items.length > 0]);

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      try {
        const next = await readRelayMonitor();
        if (!active) return;
        setSnapshot(next); setError(next.state === "refused" ? next.reason ?? "refused" : null);
        for (let page = 0; page < PAGES_PER_POLL; page += 1) {
          const result = await readRelayMonitorTimeline(cursor.current);
          if (!active) return;
          if (result.state !== "ok") {
            setError(result.reason ?? result.state);
            break;
          }
          cursor.current = result.cursor ?? cursor.current;
          const fresh = result.items ?? [];
          if (fresh.length) setItems((kept) => [...kept, ...fresh].slice(-ITEMS_KEPT));
          if (!result.more) break;
        }
        setConnected(true);
      } catch (cause) {
        if (!active) return;
        setConnected(false);
        const code = cause instanceof CodingRequestError ? cause.code : "unavailable";
        if (code === "cursor_invalid") cursor.current = null;
        setError(code);
      }
      if (active) timer = setTimeout(() => void tick(), POLL_MS);
    };
    void tick();
    return () => { active = false; if (timer) clearTimeout(timer); };
  }, []);

  return <RelayMonitorView snapshot={snapshot} items={items} error={error} connected={connected} timelineRef={timeline} busyAction={busyAction} actionFeedback={actionFeedback}
    showCommands={showCommands} onShowCommands={setShowCommands}
    onControl={(action) => void runAction(action, () => controlRelaySupervisor(action, action === "stop"))}
    onAnswerQuestion={(id, answer) => void runAction(id, () => answerRelayQuestion(id, answer))}
    otherDrafts={otherDrafts} onOtherDraftChange={(id, text) => setOtherDrafts((drafts) => ({ ...drafts, [id]: text }))} />;
}
