import { useEffect, useState } from "react";
import { patchDraft, announceDraftChanged, type DraftOp, type DraftProjection } from "../../api/processDraft";
import { duration } from "../space3d/fluidRunLogic";
import { number } from "../space3d/space3dLogic";
import NumericInput from "../ui/NumericInput";
import { cancelDynamicRun, failureText, listEnvProfiles, startDynamicRun, type EnvProfile } from "./dynamicApi";
import { blankScenario, contentOf, isTerminal, scenarioDurationS, setOp, type DynRun } from "./dynamicLogic";
import { forcingOf, planScenario, runLeft } from "./newTimeRunLogic";
import { cultureUnits } from "./ScenarioEditor";
import "../../pages/fluidSetup.css";

type Props = Readonly<{ workspaceId: string; draft: DraftProjection; runs: readonly DynRun[]; onUpdated(next: DraftProjection): void; refresh(): Promise<void>; onStarted(): void }>;
const DAY = 86400;

/** A new run over time from the last one: weather, start and length are here, everything else is taken as it was. */
export default function NewTimeRun({ workspaceId, draft, runs, onUpdated, refresh, onStarted }: Props) {
  const scenarios = contentOf(draft.dynamic as Parameters<typeof contentOf>[0]).scenarios, ids = Object.keys(scenarios);
  const [from, setFrom] = useState<string | null>(null);
  const baseId = from && scenarios[from] ? from : runs.map((run) => run.scenario_id).find((id) => scenarios[id]) ?? ids[0] ?? null;
  const [profiles, setProfiles] = useState<EnvProfile[] | null>(null);
  const [edits, setEdits] = useState<{ profile?: string; start?: string; days?: string }>({});
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    void listEnvProfiles(workspaceId).then((rows) => { if (live) setProfiles(rows.filter((row) => !row.integrity_error)); }).catch(() => { if (live) setProfiles([]); });
    return () => { live = false; };
  }, [workspaceId]);
  const units = cultureUnits(draft), firstProfile = profiles?.[0] ?? null;
  const base = baseId ? scenarios[baseId]! : firstProfile && units.length ? blankScenario("prova-1", units, firstProfile) : null;
  const running = runs.some((run) => !isTerminal(run.status));
  if (profiles === null) return <p role="status">Leggo il meteo disponibile…</p>;
  if (!base) return <p>{units.length ? "Per una prova nel tempo serve il meteo: aggiungilo da «Meteo e mare…» in alto." : "Nel flowsheet non c'è ancora un'unità che si possa simulare nel tempo."}</p>;

  const profile = profiles.find((row) => row.profile_id === (edits.profile ?? forcingOf(base)?.profile_id));
  const baseDays = String(Number(((scenarioDurationS(base) ?? 7 * DAY) / DAY).toPrecision(4)));
  const start = edits.start ?? base.start_utc.slice(0, 10), days = edits.days ?? baseDays;
  const plan = planScenario(base, { profile: profile ?? null, start, days: Number(days) }, ids);
  const go = async () => {
    if (!plan.scenario) return;
    setBusy(true); setProblem(null);
    try {
      if (plan.save) {
        const next = await patchDraft(workspaceId, draft.draft_id, draft.revision, [setOp("scenario", plan.scenario)] as unknown as DraftOp[]);
        onUpdated(next); announceDraftChanged(draft.draft_id);
        // Saved: if the start is refused, trying again runs this one instead of saving another.
        setFrom(plan.scenario.id); setEdits({});
      }
      await startDynamicRun(workspaceId, draft.draft_id, plan.scenario.id);
      setFrom(plan.scenario.id); setEdits({});
      await refresh(); onStarted();
    } catch (cause) { setProblem(failureText(cause).message); } finally { setBusy(false); }
  };
  const choose = (profileId: string) => {
    const next = profiles.find((row) => row.profile_id === profileId);
    // A weather that does not cover the chosen days starts from its own first day.
    const covers = next && start >= next.start.slice(0, 10) && start < next.end.slice(0, 10);
    setEdits({ ...edits, profile: profileId, ...(next && !covers ? { start: next.start.slice(0, 10) } : {}) });
  };
  const was = (shown: boolean, text: string) => shown ? <p>prima {text}</p> : null;
  return <form className="fluid-setup time-new" aria-label="Nuova prova nel tempo" onSubmit={(event) => { event.preventDefault(); void go(); }}>
    {ids.length > 1 ? <div className="fluid-setup__field"><label htmlFor="time-from">Parti da</label>
      <select id="time-from" value={baseId ?? ""} onChange={(event) => { setFrom(event.target.value); setEdits({}); }}>{ids.map((id) => <option key={id} value={id}>{id}</option>)}</select></div> : null}
    <div className="fluid-setup__field" data-changed={(edits.profile && edits.profile !== forcingOf(base)?.profile_id) || undefined}><label htmlFor="time-weather">Meteo</label>
      <select id="time-weather" value={profile?.profile_id ?? ""} onChange={(event) => choose(event.target.value)}>
        {profile ? null : <option value="">Scegli…</option>}{profiles.map((row) => <option key={row.profile_id} value={row.profile_id}>{row.name}</option>)}</select></div>
    <div className="fluid-setup__field" data-changed={start !== base.start_utc.slice(0, 10) || undefined}><label htmlFor="time-start">Da</label>
      <input id="time-start" type="date" value={start} min={profile?.start.slice(0, 10)} max={profile?.end.slice(0, 10)} onChange={(event) => setEdits({ ...edits, start: event.target.value })} />
      {was(Boolean(baseId) && start !== base.start_utc.slice(0, 10), new Date(base.start_utc).toLocaleDateString("it-IT", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }))}</div>
    <div className="fluid-setup__field" data-changed={Number(days) !== Number(baseDays) || undefined}><label htmlFor="time-days">Durata</label>
      <span className="fluid-setup__number"><NumericInput id="time-days" min={0} minExclusive max={120} value={days} onValueChange={(value) => setEdits({ ...edits, days: value })} /><small>giorni</small></span>
      {was(Boolean(baseId) && Number(days) !== Number(baseDays), number(Number(baseDays)))}</div>
    <div className="time-new__go">
      <button type="submit" className="primary-button" disabled={busy || running || !plan.scenario}>{busy ? "Parte…" : plan.save || !baseId ? "Avvia la simulazione" : "Rifai uguale"}</button>
      {problem ? <p role="alert">{problem}</p> : running ? <p role="status">Una prova alla volta: aspetta che finisca o fermala.</p> : plan.why ? <p role="status">{plan.why}</p> : null}
    </div>
  </form>;
}

/** The run being computed, or the last one when it gave nothing: how far it is, how long is left, and the way out. */
export function TimeRunLive({ workspaceId, draftId, runs, refresh }: Readonly<{ workspaceId: string; draftId: string; runs: readonly DynRun[]; refresh(): Promise<void> }>) {
  const latest = runs[0], live = latest && !isTerminal(latest.status);
  const [now, setNow] = useState(() => Date.now()), [asked, setAsked] = useState(false), [problem, setProblem] = useState<string | null>(null);
  useEffect(() => { if (!live) return; const timer = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(timer); }, [live]);
  useEffect(() => { setAsked(false); setProblem(null); }, [latest?.job_id]);
  if (!latest || latest.status === "succeeded") return null;
  if (!live) return <p className="time-live" role={latest.status === "failed" ? "alert" : "status"}>
    {latest.status === "cancelled" ? "Ultima prova fermata da te: nessun risultato." : latest.status === "interrupted" ? "Ultima prova interrotta: Jarvis si è fermato durante il calcolo." : "Ultima prova non riuscita."}
    {latest.status === "failed" && latest.error?.message ? ` ${latest.error.message}` : ""}</p>;
  const passed = latest.created_at ? Math.max(0, (now - Date.parse(latest.created_at)) / 1000) : null;
  const share = Math.min(1, Math.max(0, latest.progress ?? 0)), left = passed === null ? null : runLeft(share, passed);
  const stop = async () => {
    setAsked(true);
    try { await cancelDynamicRun(workspaceId, draftId, latest.job_id); await refresh(); } catch (cause) { setAsked(false); setProblem(failureText(cause).message); }
  };
  return <div className="time-live" role="group" aria-label="Prova in corso">
    <strong role="status">In attesa del risultato</strong>
    <div className="time-live__bar" role="progressbar" aria-label="Tempo simulato" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(share * 100)}><i style={{ width: `${Math.max(2, share * 100)}%` }} /></div>
    <span>{Math.round(share * 100)}%{left === null ? "" : ` · mancano circa ${duration(left)}`}</span>
    <button type="button" disabled={asked} onClick={() => void stop()}>{asked ? "Si ferma…" : "Ferma"}</button>
    {problem ? <span role="alert">{problem}</span> : null}
  </div>;
}
