import type { LimitCheckRead } from "../../api/processDraft";
import type { WarningJump } from "../dynamic/dynamicLogic";

function badgeLabel(check: LimitCheckRead): { text: string; bg: string; color: string; border: string } {
  if (check.verdict === "within") {
    return { text: "Entro i limiti", bg: "#ecfdf5", color: "#065f46", border: "#a7f3d0" };
  }
  if (check.verdict === "exceeded") {
    return { text: "Superato", bg: "#fffbeb", color: "#92400e", border: "#fde68a" };
  }
  if (check.verdict === "missing") {
    return {
      text: "Limite non inserito: tolleranza non verificata",
      bg: "#fef2f2",
      color: "#991b1b",
      border: "#fecaca",
    };
  }
  return { text: "Non valutato", bg: "#f3f4f6", color: "#374151", border: "#d1d5db" };
}

function formatNum(value: number | null): string {
  if (value === null || !Number.isFinite(value)) return "—";
  return Number.isInteger(value) ? String(value) : value.toPrecision(4);
}

export default function QuantityLimitsPanel({
  checks,
  title = "Limiti di grandezza",
  testId = "quantity-limit-checks",
  warningTargetFor,
  onWarningJump,
  selectedWarningKey,
}: {
  checks: LimitCheckRead[];
  title?: string;
  testId?: string;
  warningTargetFor?: (check: LimitCheckRead) => WarningJump;
  onWarningJump?: (target: WarningJump, key: string) => void;
  selectedWarningKey?: string | null;
}) {
  if (!checks.length) return null;
  return (
    <section className="limit-checks-panel" data-testid={testId} style={{ marginTop: 12 }}>
      <h4 style={{ margin: "0 0 8px" }}>{title}</h4>
      <table className="results-table" style={{ width: "100%", borderCollapse: "collapse", fontSize: "0.86rem" }}>
        <thead>
          <tr>
            <th style={{ textAlign: "left" }}>Oggetto</th>
            <th style={{ textAlign: "left" }}>Grandezza</th>
            <th style={{ textAlign: "left" }}>Esito</th>
            <th style={{ textAlign: "left" }}>Osservato</th>
            <th style={{ textAlign: "left" }}>Dettagli</th>
          </tr>
        </thead>
        <tbody>
          {checks.map((check, idx) => {
            const badge = badgeLabel(check);
            const observed =
              check.observed_min === null && check.observed_max === null
                ? "—"
                : check.observed_min === check.observed_max
                  ? `${formatNum(check.observed_min)} ${check.observed_unit ?? ""}`.trim()
                  : `${formatNum(check.observed_min)} – ${formatNum(check.observed_max)} ${check.observed_unit ?? ""}`.trim();
            const details: string[] = [];
            if (check.peak_time_s !== null) details.push(`picco t=${formatNum(check.peak_time_s)} s`);
            if (check.fraction_outside !== null && check.verdict === "exceeded") {
              details.push(`${(check.fraction_outside * 100).toFixed(1)}% fuori limite`);
            }
            if (check.reason) details.push(check.reason);
            if (check.limit?.source) details.push(`fonte: ${check.limit.source}`);
            if (check.limit?.conditions) details.push(check.limit.conditions);
            const detailText = details.join(" · ") || check.message;
            const key = `${check.scope}-${check.object_id}-${check.quantity}-${idx}`;
            const target = warningTargetFor?.(check);
            const actionable = (check.ui_tone === "warning" || check.ui_tone === "danger")
              && target && (target.equipmentId !== null || target.timeS !== null) && onWarningJump;

            return (
              <tr key={key} data-verdict={check.verdict} data-selected={selectedWarningKey === key}>
                <td>{check.object_tag}</td>
                <td>{check.quantity}</td>
                <td>
                  <span
                    style={{
                      display: "inline-block",
                      padding: "2px 8px",
                      borderRadius: 999,
                      fontSize: "0.78rem",
                      fontWeight: 600,
                      background: badge.bg,
                      color: badge.color,
                      border: `1px solid ${badge.border}`,
                    }}
                  >
                    {badge.text}
                  </span>
                </td>
                <td>{observed}</td>
                <td>{actionable ? <button type="button" className="dyn-warning-jump" aria-label={`Go to warning for ${check.object_tag}, ${check.quantity}: ${detailText}`}
                  aria-pressed={selectedWarningKey === key} onClick={() => onWarningJump(target, key)}>{detailText}</button> : detailText}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}
