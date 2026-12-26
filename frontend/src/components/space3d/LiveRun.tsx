import { useEffect, useState } from "react";
import type { CfdRun } from "../../api/designProject";
import { duration, failureText, progress, residualSeries, stageText, timeLeft, type Follow, type ResidualPoint } from "./fluidRunLogic";
import { number } from "./space3dLogic";

const W = 460, H = 120, TOP = 6, BOTTOM = 6;
const power = (exponent: number) => `10${String(exponent).replace(/[-\d]/g, (sign) => "⁻⁰¹²³⁴⁵⁶⁷⁸⁹"["-0123456789".indexOf(sign)]!)}`;

/** How the residuals fall towards the target, on a scale of powers of ten: the run is done when every line is under it. */
export function ResidualChart({ points, target, title = "Residui" }: Readonly<{ points: readonly ResidualPoint[]; target: number | null; title?: string }>) {
  const [at, setAt] = useState<number | null>(null);
  const series = residualSeries(points);
  if (!series.length) return null;
  const values = series.flatMap((line) => line.points.map((point) => point.value)), end = Math.max(points[points.length - 1]!.iteration, 1);
  const high = Math.ceil(Math.log10(Math.max(...values))), low = Math.floor(Math.log10(Math.min(target ?? Infinity, Math.max(Math.min(...values), (target ?? 1e-12) / 100))));
  const x = (iteration: number) => (iteration / end) * W;
  const y = (value: number) => TOP + ((high - Math.max(Math.log10(value), low)) / Math.max(high - low, 1)) * (H - TOP - BOTTOM);
  const near = at === null ? null : points.reduce((a, b) => Math.abs(a.iteration - at) <= Math.abs(b.iteration - at) ? a : b).iteration;
  const value = (line: (typeof series)[number]) => (near === null ? line.points[line.points.length - 1]! : line.points.reduce((a, b) => Math.abs(a.iteration - near) <= Math.abs(b.iteration - near) ? a : b)).value;
  return <figure className="space3d-residuals">
    <figcaption><span>{title}{near === null ? "" : ` all'iterazione ${number(near)}`}</span>
      <ul>{series.map((line) => <li key={line.id} data-series={line.id}>{line.label} <strong>{value(line).toExponential(1).replace(".", ",")}</strong></li>)}</ul></figcaption>
    <div className="space3d-residuals__plot">
      <div className="space3d-residuals__scale" aria-hidden="true"><span style={{ top: `${(TOP / H) * 100}%` }}>{power(high)}</span>
        {target ? <span data-target style={{ top: `${(y(target) / H) * 100}%` }}>{power(Math.round(Math.log10(target)))}</span> : null}</div>
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img"
        aria-label={`${title}: ${series.map((line) => `${line.label} ${value(line).toExponential(1)}`).join(", ")}${target ? `; traguardo ${target.toExponential(0)}` : ""}`}
        onPointerMove={(event) => { const rect = event.currentTarget.getBoundingClientRect(); setAt(((event.clientX - rect.left) / rect.width) * end); }} onPointerLeave={() => setAt(null)}>
        {target ? <line x1={0} x2={W} y1={y(target)} y2={y(target)} className="space3d-residuals__target" /> : null}
        {series.map((line) => <path key={line.id} data-series={line.id} d={line.points.map((point, index) => `${index ? "L" : "M"}${x(point.iteration).toFixed(1)} ${y(point.value).toFixed(1)}`).join("")} />)}
        {near !== null ? <line x1={x(near)} x2={x(near)} y1={0} y2={H} className="space3d-residuals__cursor" /> : null}
      </svg>
    </div>
    <div className="space3d-profile__axis"><span>inizio</span><span>{target ? "tratteggio: traguardo" : ""}</span><span>{number(end)} iterazioni</span></div>
  </figure>;
}

/** A run being computed, or one that just ended without a result: what it is doing, how long is left, and the way out. */
export default function LiveRun({ run, follow, target, maxIterations, problem, onStop }: Readonly<{
  run: CfdRun; follow: Follow; target: number | null; maxIterations: number | null; problem: string | null; onStop(keepLastState?: boolean): Promise<void>;
}>) {
  const live = run.state === "queued" || run.state === "running" || run.state === "stopping";
  const [now, setNow] = useState(() => Date.now()), [asked, setAsked] = useState(false);
  useEffect(() => { if (!live) return; const timer = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(timer); }, [live]);
  useEffect(() => { setAsked(false); }, [run.run_id]);
  const points = follow.runId === run.run_id ? follow.points : [], last = points[points.length - 1];
  const left = live && target && maxIterations ? timeLeft(points, target, maxIterations) : null;
  // Before the server says it started, the clock runs from when it was asked for.
  const since = Date.parse(run.started_at ?? run.queued_at), passed = Math.max(0, (now - since) / 1000);
  const share = target && maxIterations ? progress(points, target, maxIterations) : 0;
  const failed = live ? null : failureText(run);
  return <section className="space3d-dock space3d-live" aria-label={live ? "Calcolo in corso" : "Calcolo non riuscito"} data-state={run.state}>
    <div className="space3d-live__head">
      <strong role="status">{live ? "In attesa del risultato" : stageText(run.state, points.length, run.user_stopped_kept)}</strong>
      {live ? <span>{stageText(run.state, points.length, run.user_stopped_kept)}</span> : null}
      {live ? <>
        <button type="button" className="space3d-live__stop" disabled={asked || (run.state === "stopping" && run.stop_mode !== "keep_last_state")} onClick={() => { setAsked(true); void onStop(false).finally(() => setAsked(false)); }}>{asked || (run.state === "stopping" && run.stop_mode !== "keep_last_state") ? "Si ferma…" : "Ferma"}</button>
        <button type="button" className="space3d-live__stop space3d-live__stop--keep" disabled={asked || run.state === "stopping" || run.state === "queued"} onClick={() => { setAsked(true); void onStop(true).finally(() => setAsked(false)); }}>{asked || run.state === "stopping" ? "Si ferma…" : "Ferma e tieni l'ultimo stato"}</button>
      </> : null}
    </div>
    {live ? <div className="space3d-live__bar" data-waiting={!points.length || undefined} role="progressbar" aria-label="Quanto manca alla convergenza" aria-valuemin={0} aria-valuemax={100}
      {...(points.length ? { "aria-valuenow": Math.round(share * 100) } : {})}><i style={{ width: `${points.length ? Math.max(2, share * 100) : 100}%` }} /></div> : null}
    {failed ? <p className="space3d-live__why" role="alert">{failed.text}{failed.detail ? <small title={failed.detail}> {failed.detail}</small> : null}</p> : null}
    {problem ? <p className="space3d-dock__note" role="status">{problem}</p> : null}
    <dl className="space3d-dock__figures">
      {live ? <div className="space3d-figure"><dt>Mancano circa</dt><dd>{left ? duration(left.seconds) : "…"}</dd>
        <p>{!points.length ? "lo dico dopo le prime iterazioni" : !left ? "sto misurando il ritmo" : left.reaches === null ? "alle iterazioni massime" : "alla tolleranza"}</p></div> : null}
      {live ? <div className="space3d-figure"><dt>Passati</dt><dd>{duration(passed)}</dd></div> : null}
      {last ? <div className="space3d-figure"><dt>Iterazione</dt><dd>{number(last.iteration)}</dd>{maxIterations ? <p>al massimo {number(maxIterations)}</p> : null}</div> : null}
      {left && last ? <div className="space3d-figure" data-alert={left.reaches === null || undefined}><dt>Tolleranza</dt><dd>{left.reaches === null ? "lontana" : left.reaches <= last.iteration ? "raggiunta" : `iterazione ${number(left.reaches)}`}</dd>
        {left.reaches === null ? <p>con questo ritmo non ci arriva: servono più iterazioni</p> : null}</div> : null}
    </dl>
    <ResidualChart points={points} target={target} />
  </section>;
}
