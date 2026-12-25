import { useEffect, useState } from "react";
import {
  getDraftLimitingScan,
  unitLabel,
  type DraftOp,
  type LimitingScan,
  type ScanCheck,
  type ScanInputSource,
  type ScanSettingKey,
  type ScanStoredSetting,
  type ScanVerdict,
  type SetScanSettingsOp,
} from "../../api/processDraft";
import NumericInput from "../ui/NumericInput";
import "./LimitingScanPanel.css";

export interface LimitingScanPanelProps {
  workspaceId: string;
  draftId: string;
  revision: string;
  onApply: (ops: DraftOp[]) => Promise<unknown>;
}

const SOURCE_LABEL: Record<ScanInputSource, string> = {
  draft: "bozza",
  model_card: "scheda modello",
  assumption: "ipotesi",
};

// Where a missing input is set, by the source the backend reports for it.
const WHERE_SET: Record<ScanInputSource, string> = {
  draft: "parametro dell'unità",
  model_card: "scheda Biology fissata",
  assumption: "impostazione del vincolo",
};

// Units exactly as the backend SCAN_SETTINGS lists them.
const SETTINGS: { key: ScanSettingKey; label: string; units: string[] }[] = [
  { key: "inlet_oxygen_fraction", label: "Ossigeno in ingresso, frazione di saturazione", units: ["dimensionless"] },
  { key: "oxygen_limit_fraction", label: "Limite ossigeno, frazione di saturazione", units: ["dimensionless"] },
  { key: "peak_volumetric_productivity", label: "Produttività volumetrica di picco diurna",
    units: ["kg/(m3*d)", "kg/(m**3*h)", "g/(L*d)", "g/(L*h)"] },
  { key: "available_head", label: "Prevalenza pompa disponibile", units: ["Pa", "kPa", "bar", "psi"] },
];

const num = (value: number) => Number(value.toPrecision(4)).toString();
const percent = (fraction: number) => `${Number((fraction * 100).toFixed(1))}%`;

function verdictLabel(check: ScanCheck): string {
  const labels: Record<ScanVerdict, string> = { ok: "rispettato", exceeded: "superato", missing: "manca" };
  if (check.verdict !== "missing") return labels[check.verdict];
  const missing = check.reason?.missing ?? [];
  return missing.length ? `manca: ${missing.join(", ")}` : `manca: ${check.reason?.message ?? "dato"}`;
}

function SettingsEditor({ title, unitId, stored, onApply }: Readonly<{
  title: string;
  unitId?: string;
  stored: Partial<Record<ScanSettingKey, ScanStoredSetting>>;
  onApply: (ops: DraftOp[]) => Promise<unknown>;
}>) {
  const [text, setText] = useState<Record<string, string>>({});
  const [units, setUnits] = useState<Record<string, string>>({});
  const storedKey = JSON.stringify(stored);
  useEffect(() => {
    setText(Object.fromEntries(SETTINGS.map((s) => [s.key, stored[s.key] ? String(stored[s.key]?.value) : ""])));
    setUnits(Object.fromEntries(SETTINGS.map((s) => [s.key, stored[s.key]?.unit ?? s.units[0]])));
  }, [storedKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const send = (values: SetScanSettingsOp["values"]) => {
    if (Object.keys(values).length === 0) return;
    const op: SetScanSettingsOp = { op: "set_scan_settings", ...(unitId ? { unit: unitId } : {}), values };
    void onApply([op]);
  };
  const save = () => {
    const values: SetScanSettingsOp["values"] = {};
    for (const s of SETTINGS) {
      const raw = (text[s.key] ?? "").trim();
      if (raw === "" || !Number.isFinite(Number(raw))) continue;
      values[s.key] = { value: Number(raw), unit: units[s.key] ?? s.units[0] };
    }
    send(values);
  };
  const clear = () => {
    const values: SetScanSettingsOp["values"] = {};
    for (const s of SETTINGS) if (stored[s.key]) values[s.key] = null;
    send(values);
  };

  return (
    <fieldset className="scan-settings" aria-label={`Impostazioni vincoli: ${title}`}>
      <h4>{title}</h4>
      {SETTINGS.map((s) => (
        <div className="scan-setting" key={s.key}>
          <label htmlFor={`scan-${unitId ?? "draft"}-${s.key}`}>{s.label}</label>
          <NumericInput
            id={`scan-${unitId ?? "draft"}-${s.key}`}
            value={text[s.key] ?? ""}
            onValueChange={(next) => setText({ ...text, [s.key]: next })}
          />
          <select
            aria-label={`${s.label} unit`}
            value={units[s.key] ?? s.units[0]}
            onChange={(event) => setUnits({ ...units, [s.key]: event.target.value })}
          >
            {s.units.map((unit) => <option key={unit} value={unit}>{unitLabel(unit)}</option>)}
          </select>
        </div>
      ))}
      <div className="scan-setting">
        <button type="button" onClick={save}>Salva</button>
        <button type="button" onClick={clear}>Azzera</button>
      </div>
    </fieldset>
  );
}

/**
 * Spec 473: "Vincoli" panel. Lists the limiting-factor checks of the draft revision, binding first, and edits the
 * scan settings (assumptions) through the editor's patch path.
 */
export function LimitingScanPanel({ workspaceId, draftId, revision, onApply }: Readonly<LimitingScanPanelProps>) {
  const [scan, setScan] = useState<LimitingScan | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    getDraftLimitingScan(workspaceId, draftId)
      .then((data) => {
        if (!active) return;
        setScan(data);
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : "Impossibile caricare la scansione dei vincoli");
        setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [workspaceId, draftId, revision]);

  const header = <header><h3>Vincoli</h3></header>;
  if (loading) {
    return <section className="scan-panel" aria-label="Vincoli">{header}<p className="draft-hint" role="status">Caricamento…</p></section>;
  }
  if (error) {
    return <section className="scan-panel" aria-label="Vincoli">{header}<p className="draft-field-error" role="alert">{error}</p></section>;
  }
  if (!scan) return null;

  const unitIds = [...new Map(scan.checks.map((c) => [c.unit_id, c.unit_tag]))];
  return (
    <section className="scan-panel" aria-label="Vincoli">
      {header}
      {scan.checks.length === 0 ? (
        <p className="draft-hint">Nessuna unità di coltura a tubi da verificare.</p>
      ) : (
        <ul className="scan-checks" aria-label="Vincoli verificati">
          {scan.checks.map((check) => {
            const missingNames = new Set(check.reason?.missing ?? []);
            const allowed = check.derived.allowed_length;
            return (
              <li key={`${check.check}-${check.unit_id}`} className={`scan-check${check.binding ? " scan-check--binding" : ""}`}>
                <div className="scan-check__header">
                  <span className="scan-chip">{check.unit_tag}</span>
                  <strong>{check.quantity}</strong>
                  {check.binding && <span className="scan-chip scan-chip--binding">vincolante</span>}
                  <span className={`scan-verdict scan-verdict--${check.verdict}`}>{verdictLabel(check)}</span>
                </div>
                {check.verdict !== "missing" && check.value !== null && check.limit !== null && check.utilisation !== null && check.margin !== null && (
                  <>
                    <div>
                      {num(check.value)} {unitLabel(check.unit)} / limite {num(check.limit)} {unitLabel(check.unit)} · margine {percent(check.margin)}
                    </div>
                    <div
                      className="scan-bar"
                      role="meter"
                      aria-label="Utilizzo"
                      aria-valuemin={0}
                      aria-valuemax={100}
                      aria-valuenow={Math.min(100, Math.round(check.utilisation * 100))}
                      aria-valuetext={`${Math.round(check.utilisation * 100)}%`}
                    >
                      <div
                        className={`scan-bar__fill${check.verdict === "exceeded" ? " scan-bar__fill--exceeded" : ""}`}
                        style={{ width: `${Math.min(100, Math.max(0, check.utilisation * 100))}%` }}
                      />
                    </div>
                  </>
                )}
                {check.check === "loop_head" && typeof allowed === "number" && (
                  <div>
                    lunghezza consentita dalla prevalenza: {num(allowed)} {unitLabel(check.derived.allowed_length_unit ?? "m")}
                  </div>
                )}
                <ul className="scan-inputs" aria-label="Dati usati">
                  {check.inputs.map((input) => (
                    <li key={input.name}>
                      {input.label}: {input.value === null ? "manca" : `${num(input.value)} ${unitLabel(input.unit)}`}{" "}
                      <span className="scan-chip">{SOURCE_LABEL[input.source]}</span>
                      {missingNames.has(input.name) && <> — da impostare: {WHERE_SET[input.source]}</>}
                    </li>
                  ))}
                </ul>
              </li>
            );
          })}
        </ul>
      )}
      <SettingsEditor title="Tutta la bozza" stored={scan.settings.draft ?? {}} onApply={onApply} />
      {unitIds.map(([id, tag]) => (
        <SettingsEditor key={id} title={tag} unitId={id} stored={scan.settings.units?.[id] ?? {}} onApply={onApply} />
      ))}
    </section>
  );
}

export default LimitingScanPanel;
