import { useEffect, useRef, type ReactNode } from "react";

import type { Effort, LiveUsage, Thinking } from "../../api/chatTools";
import type { LiveStep } from "../../api/threads";
import { LiveTokens } from "./ChatHud";
import { runningTime, stepLine } from "./chatPresentation";

/** A box that stays on its last line while it grows, until the reader scrolls up. */
function useLastLine<T extends HTMLElement>(grows: unknown) {
  const box = useRef<T | null>(null);
  const following = useRef(true);
  useEffect(() => { if (following.current && box.current) box.current.scrollTop = box.current.scrollHeight; }, [grows]);
  const onScroll = () => { const now = box.current; if (now) following.current = now.scrollHeight - now.scrollTop - now.clientHeight < 24; };
  return { ref: box, onScroll };
}

/**
 * The answer being prepared, in a frame that never changes size: what it is doing, its reasoning, the latest steps
 * (older ones by scrolling), then speed and "Rispondi ora", always in the same place.
 */
export function RunningAnswer({ activity, seconds, thinking, effort, live, steps, onAnswerNow }: Readonly<{
  activity: string; seconds: number; thinking?: Thinking | null; effort?: Effort | null; live: LiveUsage | null;
  steps?: LiveStep[]; onAnswerNow?: () => void;
}>): ReactNode {
  const reasoning = useLastLine<HTMLDivElement>(thinking?.text);
  const last = steps?.[steps.length - 1];
  const done = useLastLine<HTMLOListElement>(`${steps?.length ?? 0}${last?.call_id ?? ""}`);
  // Between one step and the next the engine is silent: the last count stays readable instead of disappearing.
  const known = useRef<LiveUsage | null>(null);
  if (live?.engine || (live?.turn && !known.current)) known.current = live;
  return <div className="jarvis-running" data-testid="jarvis-running">
    <p className="jarvis-running__now"><span className="jarvis-working__dots" aria-hidden="true"><i /><i /><i /></span>
      <span className="jarvis-running__activity">{activity}</span>
      {thinking?.repeating ? <span className="jarvis-running__warning" role="status">Forse si sta ripetendo</span> : null}
      <span className="jarvis-running__time">{runningTime(seconds)}</span></p>
    <div {...reasoning} className="jarvis-running__thinking" tabIndex={0} aria-live="off" aria-label={`Ragionamento${effort ? ` ${effort}` : ""}`}>{thinking?.text}</div>
    <ol {...done} className="jarvis-running__steps" tabIndex={0} aria-label="Ultimi passi">
      {(steps ?? []).map((step) => <li key={step.call_id} className={`is-${step.status}`} title={stepLine(step)}>{stepLine(step)}</li>)}
    </ol>
    <p className="jarvis-running__bar">{live?.engine ? <LiveTokens live={live} /> : <span className="is-still">{known.current ? <LiveTokens live={known.current} /> : "0 token scritti"}</span>}
      <button type="button" className="jarvis-link-button" disabled={!onAnswerNow} title="Smetti di ragionare e rispondi con quello che hai" onClick={onAnswerNow}>Rispondi ora</button></p>
  </div>;
}
