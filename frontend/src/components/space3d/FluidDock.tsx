import { useEffect, useState } from "react";
import type { CfdRun } from "../../api/designProject";
import type { Follow } from "./fluidRunLogic";
import { stopKeptText } from "./fluidRunLogic";
import { ResidualChart } from "./LiveRun";
import { axialProfile, checkWord, fieldBounds, fieldUnit, number, valueOnProfile, type AvailableField, type FieldName, type Motion, type ProfilePoint } from "./space3dLogic";

type Shown = Readonly<{ run: CfdRun; field: AvailableField; density: number | null }>;
const W = 420, H = 92;

function Profile({ title, name, shown, before, station, onStation }: Readonly<{
  title: string; name: FieldName; shown: Shown; before: Shown | null; station: number | null; onStation(x: number): void;
}>) {
  const line = axialProfile(shown.field, name, shown.density);
  const ghost = before ? axialProfile(before.field, name, before.density) : [];
  if (line.length < 2) return null;
  const { length } = fieldBounds(shown.field), all = [...line, ...ghost].map((point) => point.value);
  const top = Math.max(...all), bottom = Math.min(0, ...all), span = top - bottom || 1;
  const x = (value: number) => (value / length) * W, y = (value: number) => H - ((value - bottom) / span) * (H - 8) - 2;
  const path = (points: readonly ProfilePoint[]) => points.map((point, index) => `${index ? "L" : "M"}${x(point.x).toFixed(1)} ${y(point.value).toFixed(1)}`).join("");
  const at = station === null ? null : valueOnProfile(line, station);
  const unit = fieldUnit(name, shown.density);
  return <figure className="space3d-profile">
    <figcaption>{title}<strong>{at === null ? `${number(line[0]!.value)} → ${number(line[line.length - 1]!.value)}` : number(at)} <small>{unit}</small></strong></figcaption>
    <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label={`${title}: da ${number(line[0]!.value)} a ${number(line[line.length - 1]!.value)} ${unit}`}
      onClick={(event) => { const rect = event.currentTarget.getBoundingClientRect(); onStation(((event.clientX - rect.left) / rect.width) * length); }}>
      <line x1={0} x2={W} y1={y(bottom)} y2={y(bottom)} className="space3d-profile__base" />
      {ghost.length > 1 ? <path d={path(ghost)} className="space3d-profile__before" /> : null}
      <path d={path(line)} className="space3d-profile__line" />
      {station !== null ? <line x1={x(station)} x2={x(station)} y1={0} y2={H} className="space3d-profile__station" /> : null}
    </svg>
    <div className="space3d-profile__axis"><span>ingresso</span><span>{station === null ? "" : `${number(station)} m`}</span><span>{number(length)} m</span></div>
  </figure>;
}

/** The motion result under the part: six numbers that size the float and its mooring. */
export function MotionDock({ motion }: Readonly<{ motion: Motion | null }>) {
  return motion ? <section className="space3d-dock" aria-label="Moto e ormeggio"><dl className="space3d-dock__figures">
    {motion.figures.map((figure) => <Figure key={figure.label} {...figure} />)}</dl>
    {motion.conditions ? <p className="space3d-dock__note">{motion.conditions}</p> : null}</section> : null;
}

function Figure({ label, value, unit, note, alert }: Readonly<{ label: string; value: string; unit?: string; note?: string; alert?: boolean }>) {
  return <div className="space3d-figure" data-alert={alert || undefined}><dt>{label}</dt><dd>{value}{unit ? <small> {unit}</small> : null}</dd>{note ? <p>{note}</p> : null}</div>;
}

/** Below the part: the few numbers that decide, the run's checks, and the values along the tube tied to the 3D view. */
export default function FluidDock({ run, previous, shown, before, station, onStation, follow = null, failed = false, target = null, onLook }: Readonly<{
  /** The chosen run and the one it is compared with; their numbers do not depend on a 3D field being there. */
  run: CfdRun | undefined; previous: CfdRun | undefined;
  shown: Shown | null; before: Shown | null; station: number | null; onStation(x: number): void;
  /** The residuals read so far, when they belong to this run; `onLook` asks for them. */
  follow?: Follow | null; failed?: boolean; target?: number | null; onLook?(runId: string): void;
}>) {
  const [charts, setCharts] = useState<"tube" | "residuals" | null>("tube");
  const runId = run?.run_id, known = follow?.runId === runId;
  useEffect(() => { if (charts === "residuals" && runId && !known) onLook?.(runId); }, [charts, runId, known, onLook]);
  if (!run) return null;
  const measured = run.measurement?.status === "measured" ? run.measurement : null;
  const old = previous?.measurement?.status === "measured" ? previous.measurement : null;
  const drop = measured?.pressure_gradient_pa_m, laminar = measured?.comparison?.hagen_poiseuille_pa_m;
  const error = measured?.comparison?.signed_error_vs_colebrook ?? (typeof drop === "number" && laminar ? drop / laminar - 1 : undefined);
  const reference = measured?.comparison?.signed_error_vs_colebrook !== undefined ? "Colebrook" : "Hagen-Poiseuille";
  const change = typeof drop === "number" && typeof old?.pressure_gradient_pa_m === "number" && old.pressure_gradient_pa_m
    ? (drop / old.pressure_gradient_pa_m - 1) * 100 : null;
  const signed = (value: number) => `${value > 0 ? "+" : ""}${number(value, 2)}%`;
  const curves = follow?.runId === run.run_id && follow.points.length ? follow.points : null;
  const keptNotice = stopKeptText(run);
  return <section className="space3d-dock" aria-label="Risultati lungo il tubo">
    {keptNotice ? <p className="space3d-dock__note" role="status">{keptNotice}</p> : null}
    <dl className="space3d-dock__figures">
      {typeof drop === "number" ? <Figure label="Caduta di pressione" value={number(drop)} unit="Pa/m" alert={typeof error === "number" && Math.abs(error) > 0.1}
        note={change !== null ? `${signed(change)} rispetto alla prova prima` : typeof error === "number" ? `${signed(error * 100)} rispetto a ${reference}` : undefined} /> : null}
      {typeof measured?.wall_shear_pa === "number" ? <Figure label="Sforzo alla parete" value={number(measured.wall_shear_pa)} unit="Pa" /> : null}
      {typeof measured?.reynolds === "number" ? <Figure label="Reynolds" value={number(measured.reynolds)} /> : null}
      {typeof measured?.cells === "number" ? <Figure label="Celle" value={number(measured.cells)} /> : null}
    </dl>
    <ul className="space3d-dock__checks" aria-label="Controlli della simulazione">{run.quality?.checks.map((check) =>
      <li key={check.id} data-status={check.status} title={check.detail}>{checkWord(check.id)}<span className="visually-hidden">: {check.status === "pass" ? "a posto" : check.status === "fail" ? "non a posto" : "non provata"}</span></li>)}</ul>
    <div className="space3d__switch space3d-dock__switch" role="group" aria-label="Grafici">
      {shown ? <button type="button" aria-pressed={charts === "tube"} onClick={() => setCharts(charts === "tube" ? null : "tube")}>Lungo il tubo</button> : null}
      {curves || onLook ? <button type="button" aria-pressed={charts === "residuals"} onClick={() => setCharts(charts === "residuals" ? null : "residuals")}>Residui</button> : null}
    </div>
    {shown && charts === "tube" ? <div className="space3d-dock__charts">
      <Profile title="Pressione alla parete" name="p" {...{ shown, before, station, onStation }} />
      <Profile title="Velocità sull'asse" name="U" {...{ shown, before, station, onStation }} />
    </div> : null}
    {charts === "residuals" ? curves ? <div className="space3d-dock__charts" data-one><ResidualChart points={curves} target={target} /></div>
      : <p className="space3d-dock__note" role="status">{known && failed ? "I residui di questa prova non si sono letti." : known ? "Di questa prova non ci sono residui registrati." : "Leggo i residui…"}</p> : null}
  </section>;
}
export type { Shown };
