import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Info, Pause, Play } from "@phosphor-icons/react";
import { gpuLight } from "./gpuLight";

import { getLiveUsage, type ActiveModel, type Effort, type LiveUsage, type Thinking, type TurnUsage } from "../../api/chatTools";
import type { LocalModelEntry, LocalModels, LocalWorkerPauseStatus } from "../../api/llamaRuntime";
import { compactTokens, contextFill } from "./chatPresentation";
import { shortModelLabel } from "./modelDisplayName";

/** Tokens and reasoning of the answer being written, read every second. */
export function useLiveUsage(running: boolean, interactionId: string | null): (LiveUsage & { interactionId: string | null }) | null {
  const [live, setLive] = useState<(LiveUsage & { interactionId: string | null }) | null>(null);
  useEffect(() => {
    setLive(null);
    if (!running) return;
    let alive = true;
    let known = "";
    let end = 0;
    // Only the new part of the reasoning travels; what was already read stays here.
    const refresh = () => void getLiveUsage(interactionId, end).then((next) => {
      if (!alive) return;
      const thinking = next.thinking;
      if (thinking && (thinking.start === end || thinking.start === 0)) {
        known = thinking.start === 0 ? thinking.text : known + thinking.text;
        end = thinking.end;
      }
      setLive({ ...next, interactionId, thinking: thinking && { ...thinking, start: 0, text: known } });
    }).catch(() => {});
    refresh();
    const timer = window.setInterval(refresh, 1000);
    return () => { alive = false; window.clearInterval(timer); };
  }, [running, interactionId]);
  return live;
}

export function LiveTokens({ live }: Readonly<{ live: LiveUsage | null }>) {
  const engine = live?.engine;
  if (!engine) return live?.turn ? <span>{compactTokens(live.turn.output_tokens)} token scritti</span> : null;
  if (!engine.generated_tokens && engine.prompt_tokens) {
    return <span className="jarvis-live-tokens"><span>Legge {compactTokens(engine.reading_tokens)} di {compactTokens(engine.prompt_tokens)} token</span>
      <progress max={engine.prompt_tokens} value={engine.reading_tokens} aria-label="Legge la conversazione" /></span>;
  }
  const written = (live?.turn?.output_tokens ?? 0) + engine.generated_tokens;
  return <span className="jarvis-live-tokens">{compactTokens(written)} token scritti{engine.tokens_per_second ? ` · ${Math.round(engine.tokens_per_second)}/s` : ""}</span>;
}

/** The model's own reasoning, in a box that opens and closes; while it grows it follows the last line. */
export function ThinkingBox({ thinking, running, effort }: Readonly<{ thinking: Thinking | null | undefined; running: boolean; effort?: Effort | null }>) {
  const body = useRef<HTMLDivElement | null>(null);
  const following = useRef(true);
  useEffect(() => {
    if (running && following.current && body.current) body.current.scrollTop = body.current.scrollHeight;
  }, [thinking?.text, running]);
  if (!thinking?.text) return null;
  return <details className="jarvis-thinking" open={running}>
    <summary>{running ? `Ragionamento${effort ? ` · ${effort}` : ""}` : "Come ha ragionato"}{running && thinking.repeating ? <span className="jarvis-thinking__warning" role="status">Forse si sta ripetendo</span> : null}</summary>
    <div ref={body} className="jarvis-thinking__text" tabIndex={0} aria-live="off" aria-label="Ragionamento"
      onScroll={(event) => { const box = event.currentTarget; following.current = box.scrollHeight - box.scrollTop - box.clientHeight < 24; }}>{thinking.text}</div>
  </details>;
}

const STATE_LABELS: Readonly<Record<string, string>> = {
  ready: "pronto",
  loading: "in caricamento",
  stopped: "fermo",
  failed: "errore",
  "requires host start": "avvio host richiesto",
};

function isModelSelectable(entry: LocalModelEntry): boolean {
  if (entry.runtime === "llama_cpp") {
    return entry.installed && entry.digest_state !== "mismatch";
  }
  return entry.state !== "requires host start";
}

function isSuperseded(entry: LocalModelEntry): boolean {
  return /\bsuperato\b/i.test(entry.label);
}

function engineDisplay(entry: LocalModelEntry): string {
  if (entry.engine) return entry.engine;
  return entry.runtime === "llama_cpp" ? "llama.cpp" : "Strata";
}

function ModelDetailsList({ entry, fallback }: Readonly<{ entry: LocalModelEntry | null; fallback: ActiveModel }>) {
  const modelExact = entry
    ? (entry.model_file && entry.served_model && entry.model_file !== entry.served_model
      ? `${entry.served_model} (${entry.model_file})`
      : entry.model_file || entry.served_model || entry.id)
    : fallback.id;
  const engine = entry ? engineDisplay(entry) : "Locale";
  const ctx = entry?.ctx_size ?? fallback.context_window;
  const vision = entry?.vision != null ? entry.vision : fallback.reads_images;
  const stateKey = entry?.state ?? null;
  const stateLabel = stateKey ? (STATE_LABELS[stateKey] ?? stateKey) : null;
  const capabilities = [
    `Immagini: ${vision ? "sì" : "no"}`,
    entry?.native_tools != null ? `Tool nativi: ${entry.native_tools ? "sì" : "no"}` : null,
    entry?.thinking ? `Ragionamento: ${entry.thinking === "off" ? "spento" : entry.thinking === "on" ? "attivo" : "predefinito"}` : null,
  ].filter(Boolean).join(" · ");

  return <dl className="jarvis-model-details">
    <div><dt>Modello</dt><dd><code>{modelExact}</code></dd></div>
    <div><dt>Engine</dt><dd>{engine}</dd></div>
    {ctx ? <div><dt>Contesto</dt><dd>{compactTokens(ctx)} token ({ctx.toLocaleString("it-IT")})</dd></div> : null}
    <div><dt>Capacità</dt><dd>{capabilities}</dd></div>
    {stateLabel || entry?.port ? (
      <div>
        <dt>Stato</dt>
        <dd>
          {stateLabel ?? "configurato"}
          {stateKey === "loading" && entry?.elapsed_seconds ? ` (${entry.elapsed_seconds}s)` : ""}
          {entry?.port ? ` · 127.0.0.1:${entry.port}` : ""}
        </dd>
      </div>
    ) : null}
    {entry?.unit ? <div><dt>Servizio</dt><dd><code>{entry.unit}</code></dd></div> : null}
    {entry?.state_reason ? <div><dt>Nota</dt><dd>{entry.state_reason}</dd></div> : null}
  </dl>;
}

function AnchoredPopover({
  anchor,
  label,
  className,
  testId,
  onClose,
  children,
}: Readonly<{
  anchor: HTMLElement | null;
  label: string;
  className: string;
  testId?: string;
  onClose(): void;
  children: React.ReactNode;
}>) {
  const ref = useRef<HTMLDivElement | null>(null);
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null);

  useLayoutEffect(() => {
    if (!anchor || !ref.current) { setPos(null); return; }
    const rect = anchor.getBoundingClientRect();
    const box = ref.current.getBoundingClientRect();
    const gap = 6;
    const preferTop = rect.top - box.height - gap;
    const top = preferTop >= 8 ? preferTop : Math.min(window.innerHeight - box.height - 8, rect.bottom + gap);
    const left = Math.max(8, Math.min(rect.left, window.innerWidth - box.width - 8));
    setPos({ left, top: Math.max(8, top) });
  }, [anchor, children]);

  useEffect(() => {
    if (!anchor) return;
    const onPointerDown = (event: Event) => {
      const target = event.target;
      if (target instanceof Node && (ref.current?.contains(target) || anchor.contains(target))) return;
      onClose();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); onClose(); }
    };
    window.addEventListener("pointerdown", onPointerDown, true);
    window.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("resize", onClose);
    return () => {
      window.removeEventListener("pointerdown", onPointerDown, true);
      window.removeEventListener("keydown", onKeyDown, true);
      window.removeEventListener("resize", onClose);
    };
  }, [anchor, onClose]);

  if (!anchor) return null;

  return createPortal(
    <div
      ref={ref}
      className={className}
      role="dialog"
      aria-label={label}
      data-testid={testId}
      style={{ left: pos?.left ?? 8, top: pos?.top ?? 8, visibility: pos ? "visible" : "hidden" }}
    >
      {children}
    </div>,
    document.body
  );
}

export type ChatHudProps = Readonly<{
  model: ActiveModel | null;
  live: LiveUsage | null;
  last: TurnUsage | null | undefined;
  localModels?: LocalModels | null;
  switchingModelId?: string | null;
  unloadingModel?: boolean;
  workerPause?: LocalWorkerPauseStatus | null;
  togglingWorkerPause?: boolean;
  disabled?: boolean;
  onSelectModel?: (modelId: string) => void;
  onUnloadModel?: () => void;
  onToggleWorkerPause?: (paused: boolean, unloadModel?: boolean) => void;
}>;

/** One line that is always there: which model answers (with quick switcher + info dot), local worker pause, and memory fill. */
export function ChatHud({
  model,
  live,
  last,
  localModels,
  switchingModelId,
  unloadingModel,
  workerPause,
  togglingWorkerPause,
  disabled,
  onSelectModel,
  onUnloadModel,
  onToggleWorkerPause,
}: ChatHudProps) {
  const [menuOpen, setMenuOpen] = useState(false);
  const [infoOpen, setInfoOpen] = useState(false);
  const [expandedInfoId, setExpandedInfoId] = useState<string | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const infoBtnRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (!menuOpen) setExpandedInfoId(null);
  }, [menuOpen]);

  if (!model) return null;

  const entries = localModels?.registry_present ? localModels.models : [];
  const activeId = localModels?.active_id ?? model.id;
  const activeEntry = entries.find((item) => item.id === activeId) ?? entries.find((item) => item.id === model.id) ?? null;
  const targetEntry = switchingModelId ? entries.find((item) => item.id === switchingModelId) ?? null : null;
  const isLoading = Boolean(switchingModelId) || activeEntry?.state === "loading";
  const displayEntry = targetEntry ?? activeEntry;
  const displayName = displayEntry
    ? shortModelLabel(displayEntry.label, displayEntry.id)
    : shortModelLabel(model.label, model.id);
  const elapsed = displayEntry?.elapsed_seconds ?? null;
  const canSwitch = Boolean(entries.length > 0 && onSelectModel);
  const light = gpuLight(workerPause);

  const primaryModels = entries.filter((entry) => !isSuperseded(entry));
  const legacyModels = entries.filter((entry) => isSuperseded(entry));

  const running = live?.engine ? live.engine.prompt_tokens + live.engine.generated_tokens : 0;
  const used = Math.max(running, live?.turn?.context_tokens ?? 0) || last?.context_tokens;
  const fill = contextFill(used, model.context_window);
  const help = fill && used && model.context_window
    ? `${compactTokens(used)} di ${compactTokens(model.context_window)} token. ${fill.tone === "ok" ? "È quanto il modello può tenere a mente insieme." : "Quasi piena: per un altro argomento apri una nuova conversazione."}`
    : "Quanta memoria del modello occupa questa conversazione";

  const renderModelRow = (entry: LocalModelEntry) => {
    const isActive = entry.id === activeId;
    const isTarget = entry.id === switchingModelId;
    const selectable = isModelSelectable(entry);
    const shortName = shortModelLabel(entry.label, entry.id);
    const infoExpanded = expandedInfoId === entry.id;
    const badge = isTarget || entry.state === "loading"
      ? `carico…${entry.elapsed_seconds ? ` ${entry.elapsed_seconds}s` : ""}`
      : entry.state === "failed"
        ? "errore"
        : !selectable
          ? (entry.runtime === "llama_cpp" && !entry.installed ? "non installato" : "avvio host")
          : isActive
            ? "attivo"
            : null;

    return <li key={entry.id} className={`jarvis-model-menu__item${isActive ? " is-active" : ""}`}>
      <div className="jarvis-model-menu__row">
        <button
          type="button"
          className="jarvis-model-menu__select"
          role="menuitemradio"
          aria-checked={isActive}
          disabled={!selectable || Boolean(disabled) || Boolean(switchingModelId)}
          onClick={() => {
            setMenuOpen(false);
            if (!onSelectModel) return;
            if (isActive && entry.state === "ready") return;
            onSelectModel(entry.id);
          }}
        >
          <span className="jarvis-model-menu__check" aria-hidden="true">{isActive ? "✓" : ""}</span>
          <span className="jarvis-model-menu__name">{shortName}</span>
          {badge ? <span className={`jarvis-model-menu__badge${entry.state === "failed" ? " is-error" : isTarget || entry.state === "loading" ? " is-loading" : ""}`}>{badge}</span> : null}
        </button>
        <button
          type="button"
          className={`jarvis-model-menu__info-btn${infoExpanded ? " is-open" : ""}`}
          aria-label={`Dettagli di ${shortName}`}
          aria-expanded={infoExpanded}
          title="Mostra modello ed engine esatti"
          onClick={(event) => {
            event.stopPropagation();
            setExpandedInfoId((current) => (current === entry.id ? null : entry.id));
          }}
        >
          <Info size={13} aria-hidden="true" />
        </button>
      </div>
      {infoExpanded ? (
        <div className="jarvis-model-menu__details">
          <ModelDetailsList entry={entry} fallback={model} />
        </div>
      ) : null}
    </li>;
  };

  return <div className="jarvis-hud" data-testid="jarvis-hud">
    <div className="jarvis-hud__model-group">
      {canSwitch ? (
        <button
          ref={triggerRef}
          type="button"
          className={`jarvis-hud__model-btn${isLoading ? " is-loading" : ""}`}
          data-testid="jarvis-model-switcher"
          aria-haspopup="menu"
          aria-expanded={menuOpen}
          disabled={Boolean(disabled)}
          title={isLoading ? `Caricamento di ${displayName} in corso…` : "Clicca per cambiare modello locale"}
          onClick={() => { setInfoOpen(false); setMenuOpen((open) => !open); }}
        >
          <span className="jarvis-hud__model">
            {isLoading ? `Carico ${displayName}…${elapsed ? ` ${elapsed}s` : ""}` : displayName}
          </span>
          <span className="jarvis-hud__caret" aria-hidden="true">▾</span>
        </button>
      ) : (
        <span className="jarvis-hud__model" title={model.label}>{displayName}</span>
      )}
      <button
        ref={infoBtnRef}
        type="button"
        className={`jarvis-hud__info-btn${infoOpen ? " is-open" : ""}`}
        data-testid="jarvis-model-info-btn"
        aria-label="Dettagli modello ed engine"
        aria-expanded={infoOpen}
        title="Dettagli modello ed engine"
        onClick={() => { setMenuOpen(false); setInfoOpen((open) => !open); }}
      >
        <Info size={13} aria-hidden="true" />
      </button>
    </div>

    {menuOpen ? (
      <AnchoredPopover
        anchor={triggerRef.current}
        label="Seleziona modello locale"
        className="jarvis-model-popover jarvis-model-menu"
        testId="jarvis-model-menu"
        onClose={() => setMenuOpen(false)}
      >
        <div className="jarvis-model-menu__head">Modelli locali</div>
        <ul className="jarvis-model-menu__list" role="menu">
          {primaryModels.map(renderModelRow)}
        </ul>
        {legacyModels.length > 0 ? (
          <>
            <div className="jarvis-model-menu__divider">Precedenti</div>
            <ul className="jarvis-model-menu__list jarvis-model-menu__list--legacy" role="menu">
              {legacyModels.map(renderModelRow)}
            </ul>
          </>
        ) : null}
        {onUnloadModel ? (
          <>
            <div className="jarvis-model-menu__divider">GPU / VRAM</div>
            <ul className="jarvis-model-menu__list" role="menu">
              <li className="jarvis-model-menu__item">
                <div className="jarvis-model-menu__row">
                  <button
                    type="button"
                    className="jarvis-model-menu__select"
                    role="menuitem"
                    data-testid="jarvis-model-unload-btn"
                    disabled={Boolean(disabled) || Boolean(switchingModelId) || Boolean(unloadingModel)}
                    onClick={() => {
                      setMenuOpen(false);
                      onUnloadModel();
                    }}
                  >
                    <span className="jarvis-model-menu__check" aria-hidden="true">○</span>
                    <span className="jarvis-model-menu__name">{unloadingModel ? "Scarico VRAM…" : "Nessuno (libera VRAM)"}</span>
                  </button>
                </div>
              </li>
            </ul>
          </>
        ) : null}
      </AnchoredPopover>
    ) : null}

    {onToggleWorkerPause ? (
      <div className="jarvis-hud__worker-group">
        <button
          type="button"
          className={`jarvis-hud__worker-btn${workerPause?.checkpointing ? " is-checkpointing" : workerPause?.paused ? " is-paused" : ""}`}
          data-testid="jarvis-worker-pause-btn"
          aria-pressed={Boolean(workerPause?.paused)}
          disabled={Boolean(togglingWorkerPause)}
          title={`${light.label}. ${
            workerPause?.checkpointing
              ? `Il worker locale (${workerPause.active_worker?.worker ?? "locale"}) sta finendo il passo corrente per fare checkpoint sicuro; appena finisce scarica automaticamente la VRAM.`
              : workerPause?.paused
                ? (workerPause.model_loaded
                  ? "Worker locali del supervisor in pausa. Clicca per riattivarli (oppure premi Libera VRAM)."
                  : `Worker locali in pausa e VRAM liberata: GPU pronta per trascrizione o altre app.${
                    workerPause.auto_resume_in_s != null
                      ? ` Ripresa automatica tra ~${Math.max(1, Math.ceil(workerPause.auto_resume_in_s / 60))} min se la GPU resta libera.`
                      : " Ripresa automatica dopo 5 min di GPU completamente libera."
                  } Clicca per riattivare subito.`)
                : "1-click: mette in pausa i worker locali del supervisor al primo checkpoint sicuro e libera automaticamente la VRAM (si riattiva da solo dopo 5 min di GPU libera)."
          }`}
          onClick={() => onToggleWorkerPause(!workerPause?.paused, !workerPause?.paused)}
        >
          <span className="jarvis-hud__gpu-light" data-state={light.state} role="img" aria-label={light.label} data-testid="jarvis-gpu-light" />
          {workerPause?.paused ? <Play size={11} weight="fill" aria-hidden="true" /> : <Pause size={11} weight="fill" aria-hidden="true" />}
          <span>
            {workerPause?.checkpointing
              ? `Checkpoint… (${workerPause.active_worker?.step ?? 0}/${workerPause.active_worker?.max_steps ?? "?"})`
              : workerPause?.safe_to_use_gpu
                ? (workerPause.model_loaded ? "Worker in pausa" : "GPU libera · pronto")
                : "Libera GPU"}
          </span>
        </button>
        {workerPause?.safe_to_use_gpu && workerPause.model_loaded && onUnloadModel ? (
          <button
            type="button"
            className="jarvis-hud__vram-btn"
            data-testid="jarvis-hud-free-vram-btn"
            disabled={Boolean(unloadingModel) || Boolean(disabled)}
            title="Scarica il modello locale dalla GPU per liberare tutta la VRAM (es. per trascrizione CUDA)"
            onClick={() => onUnloadModel()}
          >
            {unloadingModel ? "Scarico…" : "Libera VRAM"}
          </button>
        ) : null}
      </div>
    ) : null}

    {infoOpen ? (
      <AnchoredPopover
        anchor={infoBtnRef.current}
        label="Dettagli modello attivo"
        className="jarvis-model-popover jarvis-model-info"
        testId="jarvis-model-info-popover"
        onClose={() => setInfoOpen(false)}
      >
        <div className="jarvis-model-info__title">{displayName}</div>
        <ModelDetailsList entry={displayEntry} fallback={model} />
      </AnchoredPopover>
    ) : null}

    <span className={`jarvis-hud__context jarvis-hud__context--${fill?.tone ?? "ok"}`} title={help}>
      <span>Memoria</span>
      <span className="jarvis-hud__bar" role="meter" aria-label="Memoria del modello occupata" aria-valuemin={0} aria-valuemax={100} aria-valuenow={fill?.percent ?? 0}><i style={{ width: `${fill?.percent ?? 0}%` }} /></span>
      <span>{fill ? `${fill.percent}%` : "vuota"}</span>
    </span>
  </div>;
}
