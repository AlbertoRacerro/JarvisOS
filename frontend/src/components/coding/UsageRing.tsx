import { useEffect, useState } from "react";

import AppLink, { type Navigate } from "../../app/AppLink";
import { readProviderQuotas, type ProviderQuotas, type ProviderQuotaWindow } from "../../api/coding";

const POLL_MS = 180_000;
const FIRST_READING_RETRY_MS = 10_000;
const RADIUS = 15;
const CIRCUMFERENCE = 2 * Math.PI * RADIUS;
const PERIOD: Readonly<Record<string, string>> = { five_hour: "5 ore", weekly: "settimana", frontier: "settimana" };

export type Tightest = Readonly<{ provider: string; window: ProviderQuotaWindow }>;

/** The most used quota that still has something left; used-up ones wait in the page behind the ring. */
export function tightestQuota(data: ProviderQuotas | null): Tightest | null {
  const usable = (data?.providers ?? []).filter((item) => item.status === "ok").flatMap((item) => item.windows
    .filter((window) => window.kind !== "pool" && !window.exhausted && !window.stale && window.used_percent !== null)
    .map((window) => ({ provider: item.label.replace(/ \(.*\)$/, ""), window })));
  return usable.reduce<Tightest | null>((worst, item) => !worst || (item.window.used_percent ?? 0) > (worst.window.used_percent ?? 0) ? item : worst, null);
}

export function UsageRingView({ data, navigate }: Readonly<{ data: ProviderQuotas | null; navigate: Navigate }>) {
  const tight = tightestQuota(data);
  const left = tight ? Math.ceil(Math.max(0, Math.min(100, 100 - (tight.window.used_percent ?? 0)))) : null;
  const period = tight ? PERIOD[tight.window.kind] ?? "" : "";
  const label = tight ? `Quote: ${tight.provider}, ${period}, ${left}% rimasto. Apri tutte le quote` : "Quote non lette. Apri tutte le quote";
  return <AppLink href="/coding/runtime?view=quote" navigate={navigate} className="usage-ring" aria-label={label} title={label}
    data-state={left === null ? "empty" : left <= 15 ? "low" : "ok"}>
    <svg viewBox="0 0 40 40" aria-hidden="true">
      <circle className="usage-ring__track" cx="20" cy="20" r={RADIUS} />
      {left ? <circle className="usage-ring__value" cx="20" cy="20" r={RADIUS} strokeDasharray={`${(left / 100) * CIRCUMFERENCE} ${CIRCUMFERENCE}`} transform="rotate(-90 20 20)" /> : null}
      <text x="20" y="20" dominantBaseline="central" textAnchor="middle">{left ?? "–"}</text>
    </svg>
    <span><strong>{tight?.provider ?? "Quote"}</strong><small>{tight ? period : "empty"}</small></span>
  </AppLink>;
}

export default function UsageRing({ navigate }: Readonly<{ navigate: Navigate }>) {
  const [data, setData] = useState<ProviderQuotas | null>(null);
  useEffect(() => {
    let active = true;
    let read = false;
    let reading = false;
    let retries = 6;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      if (timer) clearTimeout(timer);
      if (document.visibilityState === "visible" && !reading) {
        reading = true;
        try {
          const next = await readProviderQuotas();
          if (active) setData(next);
          read = tightestQuota(next) !== null;
        } catch { /* the last reading stays; the next one comes by itself */ }
        reading = false;
      }
      if (active) timer = setTimeout(() => void poll(), read || retries-- <= 0 ? POLL_MS : FIRST_READING_RETRY_MS);
    };
    // Just after a start the first reading may fail, and a page opened behind another reads nothing.
    const seen = () => { if (!read) void poll(); };
    document.addEventListener("visibilitychange", seen);
    void poll();
    return () => { active = false; document.removeEventListener("visibilitychange", seen); if (timer) clearTimeout(timer); };
  }, []);
  return <UsageRingView data={data} navigate={navigate} />;
}
