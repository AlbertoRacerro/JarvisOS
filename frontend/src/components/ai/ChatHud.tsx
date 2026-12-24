import { useEffect, useState } from "react";

import { getLiveUsage, type ActiveModel, type LiveUsage, type TurnUsage } from "../../api/chatTools";
import { compactTokens, contextFill } from "./chatPresentation";
import { modelDisplayName } from "./modelDisplayName";

/** Tokens of the answer being written, read from the model server every second. */
export function useLiveUsage(running: boolean, interactionId: string | null): LiveUsage | null {
  const [live, setLive] = useState<LiveUsage | null>(null);
  useEffect(() => {
    setLive(null);
    if (!running) return;
    let alive = true;
    const refresh = () => void getLiveUsage(interactionId).then((next) => { if (alive) setLive(next); }).catch(() => {});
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

/** One line that is always there: which model answers, and how much of its memory this conversation fills. */
export function ChatHud({ model, live, last }: Readonly<{ model: ActiveModel | null; live: LiveUsage | null; last: TurnUsage | null | undefined }>) {
  if (!model) return null;
  const running = live?.engine ? live.engine.prompt_tokens + live.engine.generated_tokens : 0;
  const used = Math.max(running, live?.turn?.context_tokens ?? 0) || last?.context_tokens;
  const fill = contextFill(used, model.context_window);
  const help = fill && used && model.context_window
    ? `${compactTokens(used)} of ${compactTokens(model.context_window)} tokens. ${fill.tone === "ok" ? "This is what the model can keep in mind at once." : "Nearly full: start a new conversation for a new subject."}`
    : "How much of the model's memory this conversation fills";
  return <div className="jarvis-hud" data-testid="jarvis-hud">
    <span className="jarvis-hud__model" title={model.label}>{modelDisplayName(model.id)}</span>
    <span className={`jarvis-hud__context jarvis-hud__context--${fill?.tone ?? "ok"}`} title={help}>
      <span>Memory</span>
      <span className="jarvis-hud__bar" role="meter" aria-label="Model memory used" aria-valuemin={0} aria-valuemax={100} aria-valuenow={fill?.percent ?? 0}><i style={{ width: `${fill?.percent ?? 0}%` }} /></span>
      <span>{fill ? `${fill.percent}%` : "empty"}</span>
    </span>
  </div>;
}
