import { useEffect, useRef, useState } from "react";

import { getLiveUsage, type ActiveModel, type Effort, type LiveUsage, type Thinking, type TurnUsage } from "../../api/chatTools";
import { compactTokens, contextFill } from "./chatPresentation";
import { modelDisplayName } from "./modelDisplayName";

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
  if (!engine) return live?.turn ? <span>{compactTokens(live.turn.output_tokens)} tokens written</span> : null;
  if (!engine.generated_tokens && engine.prompt_tokens) {
    return <span className="jarvis-live-tokens"><span>Reading {compactTokens(engine.reading_tokens)} of {compactTokens(engine.prompt_tokens)} tokens</span>
      <progress max={engine.prompt_tokens} value={engine.reading_tokens} aria-label="Reading the conversation" /></span>;
  }
  const written = (live?.turn?.output_tokens ?? 0) + engine.generated_tokens;
  return <span className="jarvis-live-tokens">{compactTokens(written)} tokens written{engine.tokens_per_second ? ` · ${Math.round(engine.tokens_per_second)}/s` : ""}</span>;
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

/** One line that is always there: which model answers, and how much of its memory this conversation fills. */
export function ChatHud({ model, live, last }: Readonly<{ model: ActiveModel | null; live: LiveUsage | null; last: TurnUsage | null | undefined }>) {
  if (!model) return null;
  const running = live?.engine ? live.engine.prompt_tokens + live.engine.generated_tokens : 0;
  const used = Math.max(running, live?.turn?.context_tokens ?? 0) || last?.context_tokens;
  const fill = contextFill(used, model.context_window);
  const help = fill && used && model.context_window
    ? `${compactTokens(used)} di ${compactTokens(model.context_window)} token. ${fill.tone === "ok" ? "È quanto il modello può tenere a mente insieme." : "Quasi piena: per un altro argomento apri una nuova conversazione."}`
    : "Quanta memoria del modello occupa questa conversazione";
  return <div className="jarvis-hud" data-testid="jarvis-hud">
    <span className="jarvis-hud__model" title={model.label}>{modelDisplayName(model.id)}</span>
    <span className={`jarvis-hud__context jarvis-hud__context--${fill?.tone ?? "ok"}`} title={help}>
      <span>Memoria</span>
      <span className="jarvis-hud__bar" role="meter" aria-label="Memoria del modello occupata" aria-valuemin={0} aria-valuemax={100} aria-valuenow={fill?.percent ?? 0}><i style={{ width: `${fill?.percent ?? 0}%` }} /></span>
      <span>{fill ? `${fill.percent}%` : "vuota"}</span>
    </span>
  </div>;
}
