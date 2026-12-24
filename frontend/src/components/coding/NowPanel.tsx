import { useEffect, useState } from "react";
import { readActivity, type ActivityRead } from "../../api/coding";
import { ActivityRowView, NO_DOWNLOADS, WaitView } from "../ActivityPanel";

const POLL_MS = 4_000;

/** Everything moving or waiting on this computer: work, downloads, clocks. */
export function NowView({ data, now }: Readonly<{ data: ActivityRead; now: number }>) {
  const running = data.rows.filter((row) => row.state === "running");
  const moving = data.downloads.filter((row) => row.state === "running").length;
  return <div className="now-columns">
    <section aria-label="In corso">
      <h4>In corso <span>{running.length}</span></h4>
      {running.length ? <ul className="activity-list">{running.map((row) => <ActivityRowView key={row.key} row={row} now={now} />)}</ul> : <p>niente</p>}
    </section>
    <section aria-label="Download">
      <h4>Download <span>{moving}</span></h4>
      {data.downloads.length ? <ul className="activity-list">{data.downloads.map((row) => <ActivityRowView key={row.key} row={row} now={now} />)}</ul> : <p>{NO_DOWNLOADS}</p>}
    </section>
    <section aria-label="In attesa">
      <h4>In attesa <span>{data.waits.length}</span></h4>
      {data.waits.length ? <ul className="activity-list">{data.waits.map((wait) => <WaitView key={wait.key} wait={wait} now={now} />)}</ul> : <p>niente</p>}
    </section>
  </div>;
}

export default function NowPanel() {
  const [data, setData] = useState<ActivityRead | null>(null);
  const [failed, setFailed] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      if (document.visibilityState === "visible") {
        try { const next = await readActivity(); if (active) { setData(next); setFailed(false); } }
        catch { if (active) setFailed(true); }
      }
      if (active) timer = setTimeout(() => void poll(), POLL_MS);
    };
    void poll();
    const clock = setInterval(() => setNow(Date.now()), 1_000);
    return () => { active = false; clearTimeout(timer); clearInterval(clock); };
  }, []);
  return <section className="coding-control-section now-panel" aria-label="Adesso">
    <header><h3>Adesso</h3>{failed ? <span role="status">non aggiornato</span> : null}</header>
    {data ? <NowView data={data} now={now} /> : <p className="coding-control-note">{failed ? "non disponibile" : "Lettura…"}</p>}
  </section>;
}
