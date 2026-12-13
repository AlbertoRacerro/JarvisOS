import type { ShearExposureResultRead } from "../../api/processDraft";

const fmt = (val: number | null | undefined, suffix = "") =>
  val == null || !Number.isFinite(val)
    ? "—"
    : `${Math.abs(val) >= 1e5 || (val !== 0 && Math.abs(val) < 1e-3) ? val.toExponential(3) : Number(val.toPrecision(5))}${suffix}`;

export default function ShearExposureResultsPanel({
  units,
  combinedSurvival,
  exposureHours,
  title = "Esposizione al taglio e vitalità per passaggio",
  testId = "shear-exposure-results",
}: Readonly<{
  units: Record<string, ShearExposureResultRead>;
  combinedSurvival?: number | null;
  exposureHours?: number | null;
  title?: string;
  testId?: string;
}>) {
  const entries = Object.entries(units);
  if (!entries.length) return null;

  return (
    <section className="shear-results-panel" aria-label={title} data-testid={testId} style={{ marginTop: "14px" }}>
      <h4>{title}</h4>
      {combinedSurvival !== undefined && (
        <p data-testid={`${testId}-combined`}>
          <strong>Sopravvivenza combinata in coltura:</strong>{" "}
          {combinedSurvival !== null ? (
            <span>{fmt(combinedSurvival)} ({fmt(combinedSurvival * 100)} %)</span>
          ) : (
            <span role="alert" style={{ color: "#991b1b", fontWeight: 600 }}>
              questo dato manca, non posso calcolarlo
            </span>
          )}
          {exposureHours != null && <span> · durata esposizione: {fmt(exposureHours, " h")}</span>}
        </p>
      )}

      {entries.map(([tag, item]) => (
        <article
          key={tag}
          data-testid={`shear-result-unit-${tag}`}
          style={{
            border: "1px solid #cbd5e1",
            borderRadius: "6px",
            padding: "10px 12px",
            marginBottom: "10px",
            background: item.ui_tone === "danger" ? "#fef2f2" : item.ui_tone === "warning" ? "#fffbeb" : "#f8fafc",
          }}
        >
          <div style={{ display: "flex", flexWrap: "wrap", gap: "8px", alignItems: "center", marginBottom: "6px" }}>
            <strong>{tag}</strong>
            <span>· {item.source_kind}</span>
            <span>· {item.geometry_family}</span>
            <span data-testid={`shear-status-${tag}`}>· stato: <strong>{item.status}</strong></span>
            {!item.returns_to_culture && (
              <span
                data-testid={`shear-harvest-badge-${tag}`}
                style={{ background: "#e0f2fe", color: "#075985", padding: "2px 8px", borderRadius: "4px", fontSize: "0.8rem", fontWeight: 600 }}
              >
                Percorso raccolta — nessuna penalità sulla coltura (culture_viability_penalty_applied=false)
              </span>
            )}
          </div>

          {item.status === "refused" && (
            <p role="alert" data-testid={`shear-refusal-${tag}`} style={{ color: "#991b1b", fontWeight: 600 }}>
              {item.refusal_code}: {item.message}
            </p>
          )}

          {item.status === "missing_data" && (
            <p role="alert" data-testid={`shear-missing-${tag}`} style={{ color: "#991b1b", fontWeight: 600 }}>
              questo dato manca, non posso calcolarlo ({item.missing_fields.join(", ") || item.message})
            </p>
          )}

          <dl className="object-results__grid" style={{ marginTop: "6px" }}>
            <div>
              <dt>Sforzo di taglio τ</dt>
              <dd>{fmt(item.shear_stress_pa, " Pa")}</dd>
            </div>
            <div>
              <dt>τ_max / ε_p95</dt>
              <dd>
                {item.shear_stress_max_pa != null ? fmt(item.shear_stress_max_pa, " Pa") : "not_reported"} /{" "}
                {item.dissipation_p95_m2_s3 != null ? fmt(item.dissipation_p95_m2_s3, " m²/s³") : "not_reported"}
              </dd>
            </div>
            <div>
              <dt>Reynolds Re</dt>
              <dd>{fmt(item.reynolds)}</dd>
            </div>
            <div>
              <dt>Portata Q / Volume V / Tempo</dt>
              <dd>
                {fmt(item.flow_m3_h, " m³/h")} / {fmt(item.culture_volume_m3, " m³")} / {fmt(item.exposure_hours, " h")}
              </dd>
            </div>
            <div>
              <dt>Passaggi n</dt>
              <dd>{fmt(item.passages)}</dd>
            </div>
            <div>
              <dt>φ (danno per passaggio)</dt>
              <dd>{item.phi != null ? `${fmt(item.phi)}${item.phi_state ? ` (${item.phi_state})` : ""}` : "questo dato manca, non posso calcolarlo"}</dd>
            </div>
            <div>
              <dt>Frazione vitale (1 − φ)^n</dt>
              <dd>{item.surviving_fraction != null ? fmt(item.surviving_fraction) : "questo dato manca, non posso calcolarlo"}</dd>
            </div>
            <div>
              <dt>Frazione inattivata</dt>
              <dd>{item.inactivated_fraction != null ? fmt(item.inactivated_fraction) : "—"}</dd>
            </div>
            {item.limit_check && (
              <div>
                <dt>Limite wall_shear_stress</dt>
                <dd data-testid={`shear-limit-check-${tag}`}>
                  {item.status === "missing_data" && item.limit_check.verdict === "within"
                    ? `dati incompleti (${item.missing_fields.join(", ") || "dati mancanti"}): verdetto di idoneità sospeso`
                    : `${item.limit_check.verdict} — ${item.limit_check.message}`}
                </dd>
              </div>
            )}
          </dl>

          {item.caveats.length > 0 && (
            <ul className="draft-hint" style={{ marginTop: "6px" }}>
              {item.caveats.map((cav, idx) => (
                <li key={idx}>{cav}</li>
              ))}
            </ul>
          )}

          <details style={{ marginTop: "6px" }}>
            <summary>Provenienza impostazioni e fonte</summary>
            <dl className="object-results__grid">
              {Object.entries(item.settings_snapshot).map(([key, snap]) => (
                <div key={key}>
                  <dt>{key}</dt>
                  <dd>
                    {String(snap.value)}
                    {snap.unit ? ` ${snap.unit}` : ""} ({snap.source})
                  </dd>
                </div>
              ))}
            </dl>
          </details>
        </article>
      ))}
    </section>
  );
}
