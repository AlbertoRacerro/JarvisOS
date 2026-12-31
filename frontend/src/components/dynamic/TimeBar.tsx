import { useEffect, useMemo, useRef, useState } from "react";
import type { DraftProjection } from "../../api/processDraft";
import { failureText, getDynamicManifest, getDynamicSeries } from "./dynamicApi";
import { contentOf, type DynRun, type Manifest } from "./dynamicLogic";
import { instantText, quantitiesOf, sampleAt, shownText, shownValue } from "./timeBarLogic";
import "./TimeBar.css";

const W = 1000, H = 60;
type Loaded = Readonly<{ key: string; times: number[]; channels: Record<string, number[]> }>;

/** The time line under the flowsheet: weather behind, the chosen quantity of every unit in front, one cursor for both. */
export default function TimeBar({ workspaceId, draft, runs, onValues, selectedRunId, cursorTimeS, onCursorChange, onRunChange }: Readonly<{
  workspaceId: string; draft: DraftProjection; runs: readonly DynRun[];
  /** What each unit of the flowsheet shows at the cursor (by tag); null when there is nothing to show. */
  onValues(values: ReadonlyMap<string, string> | null): void;
  selectedRunId: string | null; cursorTimeS: number | null;
  onCursorChange(runId: string, timeS: number): void; onRunChange(runId: string): void;
}>) {
  const finished = useMemo(() => runs.filter((run) => run.status === "succeeded"), [runs]);
  const [runId, setRunId] = useState<string | null>(null);
  const run = finished.find((item) => item.job_id === selectedRunId) ?? finished.find((item) => item.job_id === runId) ?? finished[0];
  const [manifest, setManifest] = useState<{ id: string; value: Manifest } | null>(null);
  const [wanted, setWanted] = useState<string | null>(null);
  const [data, setData] = useState<Loaded | null>(null);
  const [cursor, setCursor] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const id = run?.job_id;
  const units = useMemo(() => draft.objects.filter((item) => item.kind === "unit").map((item) => item.tag), [draft.objects]);
  const unitsKey = units.join("|");

  useEffect(() => {
    let live = true;
    setProblem(null); setPlaying(false); setCursor(0);
    if (id) void getDynamicManifest(workspaceId, draft.draft_id, id).then((value) => { if (live) setManifest({ id, value }); })
      .catch((cause) => { if (live) setProblem(failureText(cause).message); });
    return () => { live = false; };
  }, [workspaceId, draft.draft_id, id]);
  const channels = manifest?.id === id ? manifest?.value.channels : undefined;
  const quantities = useMemo(() => channels ? quantitiesOf(channels, units) : [], [channels, unitsKey]); // eslint-disable-line react-hooks/exhaustive-deps
  const quantity = quantities.find((item) => item.id === wanted) ?? quantities[0];
  const tags = units.filter((tag) => quantity && channels && `${tag}_${quantity.id}` in channels);
  const key = id && quantity ? `${id}:${quantity.id}:${tags.join(",")}` : null;
  useEffect(() => {
    let live = true;
    if (!key || !id || !quantity || !channels) return;
    const names = ["t_s", ...("par" in channels ? ["par"] : []), ...tags.map((tag) => `${tag}_${quantity.id}`)];
    void getDynamicSeries(workspaceId, draft.draft_id, id, { channels: names, max_points: 1200 })
      .then((series) => { if (live && series.channels.t_s?.length) setData({ key, times: series.channels.t_s, channels: series.channels }); })
      .catch((cause) => { if (live) setProblem(failureText(cause).message); });
    return () => { live = false; };
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps

  const shown = data?.key === key ? data : null;
  const last = shown ? shown.times.length - 1 : 0;
  const at = Math.min(cursor, last);
  const atRef = useRef(at);
  atRef.current = at;
  useEffect(() => {
    if (shown && cursorTimeS !== null) setCursor(sampleAt(shown.times, cursorTimeS));
  }, [shown, cursorTimeS]);
  const moveCursor = (index: number) => {
    const next = Math.min(last, Math.max(0, index));
    setPlaying(false);
    setCursor(next);
    if (shown && run) onCursorChange(run.job_id, shown.times[next]!);
  };
  useEffect(() => {
    if (!playing || !last) return;
    const step = Math.max(1, Math.round(last / 240));
    const timer = window.setInterval(() => {
      const next = Math.min(last, atRef.current + step);
      atRef.current = next;
      setCursor(next);
      if (shown && run) onCursorChange(run.job_id, shown.times[next]!);
      if (next === last) setPlaying(false);
    }, 50);
    return () => window.clearInterval(timer);
  }, [playing, last, shown, run?.job_id, onCursorChange]);
  useEffect(() => {
    onValues(shown && quantity ? new Map(tags.map((tag) => [tag, shownText(shown.channels[`${tag}_${quantity.id}`]![at]!, quantity)])) : null);
  }, [shown, at]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => onValues(null), []); // eslint-disable-line react-hooks/exhaustive-deps

  if (!run) return null;
  const start = contentOf(draft.dynamic as Parameters<typeof contentOf>[0]).scenarios[run.scenario_id]?.start_utc;
  const total = shown ? shown.times[last]! - shown.times[0]! || 1 : 1;
  const cursorSeconds = shown ? cursorTimeS ?? shown.times[at]! : null;
  const x = (index: number) => ((shown!.times[index]! - shown!.times[0]!) / total) * W;
  const cursorX = shown && cursorSeconds !== null ? Math.min(W, Math.max(0, ((cursorSeconds - shown.times[0]!) / total) * W)) : 0;
  const lines = shown && quantity ? tags.map((tag) => shown.channels[`${tag}_${quantity.id}`]!.map((value) => shownValue(value, quantity))) : [];
  const flat = lines.flat().filter(Number.isFinite), low = Math.min(...flat), high = Math.max(...flat), span = high - low || 1;
  const path = (values: readonly number[]) => values.map((value, index) => `${index ? "L" : "M"}${x(index).toFixed(1)} ${(H - 6 - ((value - low) / span) * (H - 12)).toFixed(1)}`).join("");
  const light = shown?.channels.par, brightest = light ? Math.max(...light, 1) : 1;
  return <section className="time-bar" aria-label="Linea del tempo">
    <div className="time-bar__controls">
      <button type="button" className="time-bar__play" disabled={!shown} aria-label={playing ? "Ferma" : "Scorri nel tempo"} onClick={() => { if (at >= last) moveCursor(0); setPlaying((value) => !value); }}>{playing ? "❚❚" : "▶"}</button>
      <output aria-label="Istante mostrato">{cursorSeconds !== null ? instantText(cursorSeconds, start) : "Apro la prova…"}</output>
      <label>Sul flowsheet<select value={quantity?.id ?? ""} onChange={(event) => setWanted(event.target.value)}>
        {quantities.map((item) => <option key={item.id} value={item.id}>{item.unit ? `${item.label} [${item.unit}]` : item.label}</option>)}</select></label>
      {finished.length > 1 ? <label>Prova<select value={run.job_id} onChange={(event) => { setRunId(event.target.value); onRunChange(event.target.value); }}>{finished.map((item) =>
        <option key={item.job_id} value={item.job_id}>{item.scenario_id} · {item.finished_at ? new Date(item.finished_at).toLocaleString("it-IT", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : ""}</option>)}</select></label> : null}
      {run.current === false ? <span className="time-bar__stale">Il flowsheet è cambiato dopo questa prova</span> : null}
      {problem ? <span role="alert" className="time-bar__stale">{problem}</span> : null}
    </div>
    <div className="time-bar__track">
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" aria-hidden="true">
        {light ? <path className="time-bar__light" d={`M0 ${H}${light.map((value, index) => `L${x(index).toFixed(1)} ${(H - (value / brightest) * H).toFixed(1)}`).join("")}L${W} ${H}Z`} /> : null}
        {lines.map((values, index) => <path key={tags[index]} className={`time-bar__line time-bar__line--${index % 4}`} d={path(values)} />)}
        {shown ? <line className="time-bar__cursor" x1={cursorX} x2={cursorX} y1={0} y2={H} /> : null}
      </svg>
      <input type="range" aria-label="Istante della prova" min={0} max={Math.round(total)} step="any" disabled={!shown} value={shown && cursorSeconds !== null ? Math.min(total, Math.max(0, cursorSeconds - shown.times[0]!)) : 0}
        aria-valuetext={cursorSeconds !== null ? instantText(cursorSeconds, start) : undefined}
        onKeyDown={(event) => {
          const step = { ArrowRight: 1, ArrowUp: 1, ArrowLeft: -1, ArrowDown: -1, PageUp: Math.ceil(last / 10), PageDown: -Math.ceil(last / 10) }[event.key];
          if (!step) return;
          event.preventDefault(); moveCursor(at + step);
        }}
        onChange={(event) => moveCursor(sampleAt(shown!.times, Number(event.target.value) + shown!.times[0]!))} />
    </div>
    <ul className="time-bar__names">{tags.map((tag, index) => <li key={tag} className={`time-bar__name--${index % 4}`}>{tag}</li>)}{light ? <li className="time-bar__name--light">luce</li> : null}</ul>
  </section>;
}
