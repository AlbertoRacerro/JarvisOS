import { useEffect, useState } from "react";

import {
  readCapabilityOrigin,
  type CapabilityOriginProjection,
} from "../../api/coding";

export function CapabilityOriginView({
  data,
  loading,
  error,
}: Readonly<{
  data: CapabilityOriginProjection | null;
  loading: boolean;
  error: string | null;
}>) {
  const repo = data?.deterministic_repo;
  const host = data?.host_local;
  const search = data?.mutable_search;
  const boundary = data?.selection_boundary;
  const exceptions = data?.exclusive_subscription_exceptions ?? [];

  return (
    <section
      className="coding-control-section coding-capability-origin"
      aria-label="Origine capacità"
      data-capability-origin
    >
      <header>
        <h3>Origine capacità e programmi derivati</h3>
        <span>Tre piani separati · repository deterministico, host locale e ricerca settimanale tier-0</span>
      </header>
      {error ? (
        <div className="final-fusion__source-empty" role="status">
          <strong>Origine capacità non disponibile</strong>
          <span>{error}</span>
        </div>
      ) : null}
      {loading && !data ? <p className="coding-control-note">Lettura origine capacità…</p> : null}
      {data && repo ? (
        <>
          <div className="coding-control-cards" data-origin-plane="deterministic_repo">
            <div className="coding-control-card">
              <small>Piano repository deterministico</small>
              <strong>{repo.radar_slots.filter((s) => s.mapped).length} / {repo.radar_slots.length} slot RADAR mappati</strong>
              <span>
                {repo.entries.length} moduli · {repo.derived_supported_programs.length} programmi derivati
                {repo.unmapped_capabilities.length
                  ? ` · non mappati: ${repo.unmapped_capabilities.join(", ")}`
                  : ""}
              </span>
            </div>
            <div className="coding-control-card" data-origin-plane="host_local">
              <small>Piano host locale</small>
              <strong>{host ? host.items.filter((i) => i.present).length : 0} / {host ? host.items.length : 0} binari presenti</strong>
              <span>Separato dai controlli CI deterministici (checked_in_ci: false)</span>
            </div>
            <div className="coding-control-card" data-origin-plane="mutable_search">
              <small>Piano ricerca settimanale tier-0</small>
              <strong>{search?.state_status === "available" ? "Attivo" : "Nessuna ricerca registrata"}</strong>
              <span>
                {search?.negative_findings.length ?? 0} esiti negativi · {search?.comparison_queue.length ?? 0} in coda deduplicata
              </span>
            </div>
          </div>

          <div className="coding-origin-block" data-origin-slots>
            <h4>Slot di capacità RADAR</h4>
            <ul>
              {repo.radar_slots.map((slot) => (
                <li key={slot.slot}>
                  <code>{slot.slot}</code> · {slot.label} ·{" "}
                  <span>{slot.mapped ? `mappato (${slot.modules.length})` : "non mappato"}</span>
                </li>
              ))}
            </ul>
          </div>

          <div className="coding-origin-block" data-origin-entries>
            <h4>Origine, ammissione e livello effettivo</h4>
            <ul>
              {repo.entries.map((entry) => (
                <li key={entry.path}>
                  <code>{entry.path}</code> · <code>{entry.slot}</code> ·{" "}
                  <code>{entry.implementation}</code> ({entry.version}, {entry.licence}) ·{" "}
                  tier {entry.declared_tier}/{entry.effective_tier}
                  {entry.tier_downgraded ? " (ridimensionato)" : ""} ·{" "}
                  {entry.admitted ? "ammesso" : "non ammesso"}
                  {entry.active_implementation ? ` · attivo: ${entry.active_implementation}` : ""}
                  {entry.evidence_flags.length ? ` · flag: ${entry.evidence_flags.join(", ")}` : ""}
                </li>
              ))}
            </ul>
          </div>

          <div className="coding-origin-block" data-origin-programs>
            <h4>Programmi di esecuzione derivati</h4>
            <ul>
              {repo.derived_supported_programs.map((prog, idx) => (
                <li key={`${prog.slot}:${prog.program}:${idx}`}>
                  <code>{prog.slot}</code> · <code>{prog.program}</code> ({prog.kind}) ·{" "}
                  {prog.via_worker_routing ? "via worker_routing" : "esterno a worker_routing"} ·{" "}
                  {prog.wrapper_chain.join(" → ")}
                </li>
              ))}
            </ul>
          </div>

          {boundary ? (
            <div className="coding-origin-block" data-origin-boundary>
              <h4>Confine di selezione singola e autorità</h4>
              <p>
                Singolo target applicato: {boundary.single_target_enforced.join(", ")}.{" "}
                In attesa di rilascio titolarità: {boundary.gated_pending_ownership_release.join(", ")}.{" "}
                Mutazioni da modello consentite: {boundary.model_can_mutate_active ? "sì" : "no"}.
              </p>
            </div>
          ) : null}

          <div className="coding-origin-block" data-origin-search>
            <h4>Esiti negativi ricerca tier-0 e coda confronti</h4>
            {search?.negative_findings.length ? (
              <ul>
                {search.negative_findings.map((finding, idx) => (
                  <li key={`${finding.slot}:${finding.at}:${idx}`}>
                    <code>{finding.slot}</code> · {finding.at} · {finding.reason}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="coding-control-note">Nessun esito negativo registrato.</p>
            )}
            {search?.comparison_queue.length ? (
              <ul>
                {search.comparison_queue.map((item) => (
                  <li key={`${item.capability_slot}:${item.candidate_id}:${item.version}`}>
                    <code>{item.capability_slot}</code> · <code>{item.candidate_id}</code> ({item.version}) ·{" "}
                    {item.status} · {item.outcome}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="coding-control-note">Coda confronti vuota.</p>
            )}
          </div>

          <div className="coding-origin-block" data-origin-exceptions>
            <h4>Eccezioni CLI per abbonamento esclusivo</h4>
            {exceptions.length ? (
              <ul>
                {exceptions.map((exc, idx) => (
                  <li key={`${exc.cli ?? "cli"}:${idx}`}>
                    <code>{exc.cli ?? "unknown"}</code> ·{" "}
                    {exc.accepted
                      ? `ristretto a: ${exc.restricted_to_subscription ?? "unknown"}`
                      : `rifiutato: ${exc.reasons.join(", ")}`}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="coding-control-note">Nessuna eccezione CLI per abbonamento esclusivo attiva.</p>
            )}
          </div>
        </>
      ) : null}
    </section>
  );
}

export default function CapabilityOriginPanel() {
  const [data, setData] = useState<CapabilityOriginProjection | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    readCapabilityOrigin()
      .then((payload) => {
        if (active) setData(payload);
      })
      .catch((cause) => {
        if (active) setError(cause instanceof Error ? cause.message : String(cause));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  return <CapabilityOriginView data={data} loading={loading} error={error} />;
}
