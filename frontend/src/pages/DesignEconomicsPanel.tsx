import { useEffect, useState } from "react";
import { designTarget } from "../app/designTargets";
import type { DesignComponent } from "../api/designProject";
import NumericInput from "../components/ui/NumericInput";
import {
  evaluateWorkspaceEconomics,
  getWorkspaceEconomics,
  putWorkspaceEconomics,
  undoWorkspaceEconomics,
  type CapexCategory,
  type CapexItem,
  type CostHotspot,
  type DepreciationMethod,
  type EconomicsAssumptions,
  type EconomicsEvaluation,
  type EconomicsModelInput,
  type OpexItem,
  type OpexSubcategory,
} from "../api/economics";

const CAPEX_CATEGORIES: readonly { value: CapexCategory; label: string }[] = [
  { value: "equipment", label: "Attrezzature (equipment)" },
  { value: "instrumentation", label: "Strumentazione (instrumentation)" },
  { value: "piping", label: "Tubazioni (piping)" },
  { value: "civil", label: "Opere civili (civil)" },
  { value: "installation", label: "Installazione (installation)" },
  { value: "other", label: "Altro (other)" },
];

const OPEX_SUBCATEGORIES: readonly { value: OpexSubcategory; label: string }[] = [
  { value: "utilities_energy", label: "Energia e utenze (utilities_energy)" },
  { value: "raw_materials", label: "Materie prime (raw_materials)" },
  { value: "consumables", label: "Consumabili (consumables)" },
  { value: "labor", label: "Personale (labor)" },
  { value: "maintenance", label: "Manutenzione (maintenance)" },
  { value: "waste_treatment", label: "Trattamento rifiuti (waste_treatment)" },
  { value: "insurance_overhead", label: "Assicurazioni e generali (insurance_overhead)" },
  { value: "other", label: "Altro (other)" },
];

const DEFAULT_ASSUMPTIONS: EconomicsAssumptions = {
  currency: "EUR",
  default_lifetime_years: 10,
  depreciation_method: "straight_line",
  discount_rate: 0,
  contingency_pct: 15,
  periodic_maintenance_pct: 3,
  operating_hours_per_year: 8000,
};

const EMPTY_MODEL: EconomicsModelInput = {
  assumptions: DEFAULT_ASSUMPTIONS,
  capex_items: [],
  opex_items: [],
};

function makeItemId(prefix: string): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `${prefix}-${crypto.randomUUID().slice(0, 8)}`;
  }
  return `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
}

function formatMoney(value: number, currency: string): string {
  const formatted = Number.isInteger(value)
    ? value.toLocaleString("en-US")
    : value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return `${formatted} ${currency}`;
}

function NumberField({
  id,
  ariaLabel,
  value,
  nullable = false,
  min,
  minExclusive,
  max,
  placeholder,
  disabled,
  onChangeNumber,
}: Readonly<{
  id?: string;
  ariaLabel?: string;
  value: number | null;
  nullable?: boolean;
  min?: number;
  minExclusive?: boolean;
  max?: number;
  placeholder?: string;
  disabled?: boolean;
  onChangeNumber: (next: number | null) => void;
}>) {
  return (
    <NumericInput
      id={id}
      aria-label={ariaLabel}
      min={min}
      minExclusive={minExclusive}
      max={max}
      placeholder={placeholder}
      disabled={disabled}
      value={value}
      onValueChange={(raw) => {
        if (raw.trim() === "") {
          if (nullable) onChangeNumber(null);
          return;
        }
        const parsed = Number(raw);
        if (Number.isFinite(parsed)) {
          onChangeNumber(parsed);
        }
      }}
    />
  );
}

function HotspotList({
  title,
  items,
  currency,
}: Readonly<{ title: string; items: readonly CostHotspot[]; currency: string }>) {
  return (
    <div className="design-costs__hotspot-card">
      <h4>{title}</h4>
      {items.length ? (
        <ol className="design-costs__hotspot-list">
          {items.map((spot) => (
            <li key={spot.item_id}>
              <span>{spot.name}</span>
              <span className="design-costs__num">
                {formatMoney(spot.amount, currency)} ({spot.share_pct.toFixed(1)}%)
              </span>
            </li>
          ))}
        </ol>
      ) : (
        <p className="design-empty">Nessun driver di costo disponibile.</p>
      )}
    </div>
  );
}

export default function DesignEconomicsPanel({
  workspaceId,
  components,
}: Readonly<{ workspaceId: string; components: readonly DesignComponent[] }>) {
  const [model, setModel] = useState<EconomicsModelInput>(EMPTY_MODEL);
  const [evaluation, setEvaluation] = useState<EconomicsEvaluation | null>(null);
  const [updatedAt, setUpdatedAt] = useState<string | null>(null);
  const [writtenBy, setWrittenBy] = useState<"user" | "assistant">("user");
  const [undoToken, setUndoToken] = useState<string | null>(null);
  const [isPreview, setIsPreview] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    setLoading(true);
    setError(null);
    setIsPreview(false);
    void getWorkspaceEconomics(workspaceId)
      .then((res) => {
        if (!live) return;
        setModel(res.model);
        setEvaluation(res.evaluation);
        setUpdatedAt(res.updated_at);
        setWrittenBy(res.written_by);
        setUndoToken(res.undo_token);
      })
      .catch((cause: unknown) => {
        if (live) {
          setError(cause instanceof Error ? cause.message : "Impossibile caricare il modello economico.");
        }
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [workspaceId]);

  const updateAssumptions = <K extends keyof EconomicsAssumptions>(key: K, value: EconomicsAssumptions[K]) => {
    setModel((current) => ({
      ...current,
      assumptions: { ...current.assumptions, [key]: value },
    }));
  };

  const addCapexRow = () => {
    setModel((current) => ({
      ...current,
      capex_items: [
        ...current.capex_items,
        {
          id: makeItemId("capex"),
          name: `Voce CAPEX ${current.capex_items.length + 1}`,
          category: "equipment",
          quantity: 1,
          unit_cost: null,
          installation_factor: 1,
          lifetime_years: null,
          component_id: null,
          notes: "",
        },
      ],
    }));
  };

  const updateCapexRow = (index: number, patch: Partial<CapexItem>) => {
    setModel((current) => ({
      ...current,
      capex_items: current.capex_items.map((item, idx) => (idx === index ? { ...item, ...patch } : item)),
    }));
  };

  const removeCapexRow = (index: number) => {
    setModel((current) => ({
      ...current,
      capex_items: current.capex_items.filter((_, idx) => idx !== index),
    }));
  };

  const addOpexRow = () => {
    setModel((current) => ({
      ...current,
      opex_items: [
        ...current.opex_items,
        {
          id: makeItemId("opex"),
          name: `Voce OPEX ${current.opex_items.length + 1}`,
          subcategory: "utilities_energy",
          annual_cost: null,
          unit_rate: null,
          annual_usage: null,
          unit_label: "",
          notes: "",
        },
      ],
    }));
  };

  const updateOpexRow = (index: number, patch: Partial<OpexItem>) => {
    setModel((current) => ({
      ...current,
      opex_items: current.opex_items.map((item, idx) => (idx === index ? { ...item, ...patch } : item)),
    }));
  };

  const removeOpexRow = (index: number) => {
    setModel((current) => ({
      ...current,
      opex_items: current.opex_items.filter((_, idx) => idx !== index),
    }));
  };

  const handleSimulate = async () => {
    setBusy(true);
    setError(null);
    try {
      const nextEval = await evaluateWorkspaceEconomics(workspaceId, model);
      setEvaluation(nextEval);
      setIsPreview(true);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Simulazione economica non riuscita.");
    } finally {
      setBusy(false);
    }
  };

  const handleSave = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await putWorkspaceEconomics(workspaceId, model);
      setModel(res.model);
      setEvaluation(res.evaluation);
      setUpdatedAt(res.updated_at);
      setWrittenBy(res.written_by);
      setUndoToken(res.undo_token);
      setIsPreview(false);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Salvataggio modello economico non riuscito.");
    } finally {
      setBusy(false);
    }
  };

  const handleUndo = async () => {
    if (!undoToken) return;
    setBusy(true);
    setError(null);
    try {
      const res = await undoWorkspaceEconomics(workspaceId, undoToken);
      setModel(res.model);
      setEvaluation(res.evaluation);
      setUpdatedAt(res.updated_at);
      setWrittenBy(res.written_by);
      setUndoToken(res.undo_token);
      setIsPreview(false);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Annullamento modifica assistente non riuscito.");
    } finally {
      setBusy(false);
    }
  };

  const currency = evaluation?.currency ?? model.assumptions.currency ?? "EUR";
  const componentMap = new Map(components.map((item) => [item.id, item.name]));

  return (
    <section
      className="design-project__panel design-project__main design-costs"
      aria-label="Costi"
      {...designTarget("design.panel.costs")}
    >
      <div className="design-costs__header">
        <div>
          <h2>Costi · Analisi tecnico-economica (TEA)</h2>
          <p className="design-costs__meta">
            {updatedAt ? `Ultimo salvataggio: ${updatedAt}` : "Modello non ancora salvato su questa versione."}
          </p>
        </div>
        <div className="design-costs__actions">
          <button type="button" disabled={loading || busy} onClick={() => void handleSimulate()}>
            Simula senza salvare
          </button>
          <button type="button" disabled={loading || busy} onClick={() => void handleSave()}>
            Salva
          </button>
        </div>
      </div>

      {writtenBy === "assistant" ? (
        <div className="design-costs__assistant-banner" role="status">
          <span className="design-costs__assistant-badge">scritto dall&apos;assistente</span>
          <span>L&apos;ultima modifica salvata proviene dall&apos;assistente AI.</span>
          {undoToken ? (
            <button type="button" disabled={busy} onClick={() => void handleUndo()}>
              Annulla
            </button>
          ) : null}
        </div>
      ) : null}

      {isPreview ? (
        <div className="design-costs__preview-banner" role="status">
          <strong>Anteprima non salvata</strong> — i risultati sotto riflettono la simulazione corrente e non sono stati salvati.
        </div>
      ) : null}

      {error ? (
        <p role="alert" className="design-project__error">
          {error}
        </p>
      ) : null}

      {loading ? <p role="status">Caricamento modello economico…</p> : null}

      <section aria-label="Ipotesi economiche" className="design-costs__section">
        <h3>Ipotesi economiche</h3>
        <div className="design-costs__assumptions">
          <div>
            <label htmlFor="econ-currency">Valuta</label>
            <input
              id="econ-currency"
              type="text"
              maxLength={16}
              disabled={busy}
              value={model.assumptions.currency}
              onChange={(event) => updateAssumptions("currency", event.target.value)}
            />
          </div>
          <div>
            <label htmlFor="econ-lifetime">Vita utile predefinita (anni)</label>
            <NumberField
              id="econ-lifetime"
              min={0.1}
              max={200}
              disabled={busy}
              value={model.assumptions.default_lifetime_years}
              onChangeNumber={(next) => {
                if (next !== null && next > 0) updateAssumptions("default_lifetime_years", next);
              }}
            />
          </div>
          <div>
            <label htmlFor="econ-method">Metodo di ammortamento</label>
            <select
              id="econ-method"
              disabled={busy}
              value={model.assumptions.depreciation_method}
              onChange={(event) =>
                updateAssumptions("depreciation_method", event.target.value as DepreciationMethod)
              }
            >
              <option value="straight_line">Lineare (straight_line)</option>
              <option value="crf">CRF (crf)</option>
            </select>
          </div>
          <div>
            <label htmlFor="econ-discount">Tasso di sconto (0–1)</label>
            <NumberField
              id="econ-discount"
              min={0}
              max={1}
              disabled={busy}
              value={model.assumptions.discount_rate}
              onChangeNumber={(next) => {
                if (next !== null && next >= 0) updateAssumptions("discount_rate", next);
              }}
            />
          </div>
          <div>
            <label htmlFor="econ-contingency">Contingenza (%)</label>
            <NumberField
              id="econ-contingency"
              min={0}
              max={200}
              disabled={busy}
              value={model.assumptions.contingency_pct}
              onChangeNumber={(next) => {
                if (next !== null && next >= 0) updateAssumptions("contingency_pct", next);
              }}
            />
          </div>
          <div>
            <label htmlFor="econ-maint">Manutenzione periodica (%)</label>
            <NumberField
              id="econ-maint"
              min={0}
              max={100}
              disabled={busy}
              value={model.assumptions.periodic_maintenance_pct}
              onChangeNumber={(next) => {
                if (next !== null && next >= 0) updateAssumptions("periodic_maintenance_pct", next);
              }}
            />
          </div>
          <div>
            <label htmlFor="econ-hours">Ore operative / anno</label>
            <NumberField
              id="econ-hours"
              min={1}
              max={8784}
              disabled={busy}
              value={model.assumptions.operating_hours_per_year}
              onChangeNumber={(next) => {
                if (next !== null && next > 0) updateAssumptions("operating_hours_per_year", next);
              }}
            />
          </div>
        </div>
      </section>

      <section aria-label="Tabella CAPEX" className="design-costs__section">
        <div className="design-costs__section-head">
          <h3>CAPEX (Investimenti)</h3>
          <button type="button" disabled={busy} onClick={addCapexRow}>
            + Aggiungi CAPEX
          </button>
        </div>
        {model.capex_items.length ? (
          <div className="design-costs__table-wrap">
            <table className="design-costs__table">
              <thead>
                <tr>
                  <th>Nome</th>
                  <th>Categoria</th>
                  <th>Quantità</th>
                  <th>Costo unitario</th>
                  <th>Fattore inst.</th>
                  <th>Vita utile (anni)</th>
                  <th>Componente Design</th>
                  <th>Note</th>
                  <th aria-label="Azioni CAPEX" />
                </tr>
              </thead>
              <tbody>
                {model.capex_items.map((item, idx) => (
                  <tr key={item.id}>
                    <td>
                      <input
                        aria-label={`CAPEX nome ${idx + 1}`}
                        type="text"
                        maxLength={200}
                        disabled={busy}
                        value={item.name}
                        onChange={(event) => updateCapexRow(idx, { name: event.target.value })}
                      />
                    </td>
                    <td>
                      <select
                        aria-label={`CAPEX categoria ${idx + 1}`}
                        disabled={busy}
                        value={item.category}
                        onChange={(event) =>
                          updateCapexRow(idx, { category: event.target.value as CapexCategory })
                        }
                      >
                        {CAPEX_CATEGORIES.map((opt) => (
                          <option key={opt.value} value={opt.value}>
                            {opt.label}
                          </option>
                        ))}
                      </select>
                    </td>
                    <td>
                      <NumberField
                        ariaLabel={`CAPEX quantità ${idx + 1}`}
                        min={0}
                        minExclusive
                        disabled={busy}
                        value={item.quantity}
                        onChangeNumber={(next) => {
                          if (next !== null && next > 0) updateCapexRow(idx, { quantity: next });
                        }}
                      />
                    </td>
                    <td>
                      <NumberField
                        ariaLabel={`CAPEX costo unitario ${idx + 1}`}
                        nullable
                        min={0}
                        placeholder="mancante"
                        disabled={busy}
                        value={item.unit_cost}
                        onChangeNumber={(next) => updateCapexRow(idx, { unit_cost: next })}
                      />
                    </td>
                    <td>
                      <NumberField
                        ariaLabel={`CAPEX fattore installazione ${idx + 1}`}
                        min={0}
                        disabled={busy}
                        value={item.installation_factor}
                        onChangeNumber={(next) => {
                          if (next !== null && next >= 0) updateCapexRow(idx, { installation_factor: next });
                        }}
                      />
                    </td>
                    <td>
                      <NumberField
                        ariaLabel={`CAPEX vita utile ${idx + 1}`}
                        nullable
                        min={0.1}
                        max={200}
                        placeholder={String(model.assumptions.default_lifetime_years)}
                        disabled={busy}
                        value={item.lifetime_years}
                        onChangeNumber={(next) => updateCapexRow(idx, { lifetime_years: next })}
                      />
                    </td>
                    <td>
                      <select
                        aria-label={`CAPEX componente ${idx + 1}`}
                        disabled={busy}
                        value={item.component_id ?? ""}
                        onChange={(event) =>
                          updateCapexRow(idx, { component_id: event.target.value || null })
                        }
                      >
                        <option value="">— Nessuno —</option>
                        {components.map((comp) => (
                          <option key={comp.id} value={comp.id}>
                            {comp.name}
                          </option>
                        ))}
                        {item.component_id && !componentMap.has(item.component_id) ? (
                          <option value={item.component_id}>{item.component_id}</option>
                        ) : null}
                      </select>
                    </td>
                    <td>
                      <input
                        aria-label={`CAPEX note ${idx + 1}`}
                        type="text"
                        maxLength={500}
                        disabled={busy}
                        value={item.notes}
                        onChange={(event) => updateCapexRow(idx, { notes: event.target.value })}
                      />
                    </td>
                    <td>
                      <button
                        type="button"
                        aria-label={`Rimuovi CAPEX ${item.name || idx + 1}`}
                        disabled={busy}
                        onClick={() => removeCapexRow(idx)}
                      >
                        Rimuovi
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="design-empty">Nessuna voce CAPEX configurata.</p>
        )}
      </section>

      <section aria-label="Tabella OPEX" className="design-costs__section">
        <div className="design-costs__section-head">
          <h3>OPEX (Costi operativi annui)</h3>
          <button type="button" disabled={busy} onClick={addOpexRow}>
            + Aggiungi OPEX
          </button>
        </div>
        {model.opex_items.length ? (
          <div className="design-costs__table-wrap">
            <table className="design-costs__table">
              <thead>
                <tr>
                  <th>Nome</th>
                  <th>Sottocategoria</th>
                  <th>Costo annuo diretto</th>
                  <th>Tariffa unitaria</th>
                  <th>Consumo annuo</th>
                  <th>Unità</th>
                  <th>Note</th>
                  <th aria-label="Azioni OPEX" />
                </tr>
              </thead>
              <tbody>
                {model.opex_items.map((item, idx) => (
                  <tr key={item.id}>
                    <td>
                      <input
                        aria-label={`OPEX nome ${idx + 1}`}
                        type="text"
                        maxLength={200}
                        disabled={busy}
                        value={item.name}
                        onChange={(event) => updateOpexRow(idx, { name: event.target.value })}
                      />
                    </td>
                    <td>
                      <select
                        aria-label={`OPEX sottocategoria ${idx + 1}`}
                        disabled={busy}
                        value={item.subcategory}
                        onChange={(event) =>
                          updateOpexRow(idx, { subcategory: event.target.value as OpexSubcategory })
                        }
                      >
                        {OPEX_SUBCATEGORIES.map((opt) => (
                          <option key={opt.value} value={opt.value}>
                            {opt.label}
                          </option>
                        ))}
                      </select>
                    </td>
                    <td>
                      <NumberField
                        ariaLabel={`OPEX costo annuo ${idx + 1}`}
                        nullable
                        min={0}
                        placeholder="oppure tariffa × consumo"
                        disabled={busy}
                        value={item.annual_cost}
                        onChangeNumber={(next) => updateOpexRow(idx, { annual_cost: next })}
                      />
                    </td>
                    <td>
                      <NumberField
                        ariaLabel={`OPEX tariffa unitaria ${idx + 1}`}
                        nullable
                        min={0}
                        placeholder="tariffa"
                        disabled={busy}
                        value={item.unit_rate}
                        onChangeNumber={(next) => updateOpexRow(idx, { unit_rate: next })}
                      />
                    </td>
                    <td>
                      <NumberField
                        ariaLabel={`OPEX consumo annuo ${idx + 1}`}
                        nullable
                        min={0}
                        placeholder="consumo"
                        disabled={busy}
                        value={item.annual_usage}
                        onChangeNumber={(next) => updateOpexRow(idx, { annual_usage: next })}
                      />
                    </td>
                    <td>
                      <input
                        aria-label={`OPEX unità ${idx + 1}`}
                        type="text"
                        maxLength={64}
                        placeholder="es. kWh"
                        disabled={busy}
                        value={item.unit_label}
                        onChange={(event) => updateOpexRow(idx, { unit_label: event.target.value })}
                      />
                    </td>
                    <td>
                      <input
                        aria-label={`OPEX note ${idx + 1}`}
                        type="text"
                        maxLength={500}
                        disabled={busy}
                        value={item.notes}
                        onChange={(event) => updateOpexRow(idx, { notes: event.target.value })}
                      />
                    </td>
                    <td>
                      <button
                        type="button"
                        aria-label={`Rimuovi OPEX ${item.name || idx + 1}`}
                        disabled={busy}
                        onClick={() => removeOpexRow(idx)}
                      >
                        Rimuovi
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="design-empty">Nessuna voce OPEX configurata.</p>
        )}
      </section>

      {evaluation ? (
        <section aria-label="Riepilogo deterministico TEA" className="design-costs__section design-costs__results">
          <div className="design-costs__headline">
            <div>
              <h3>Riepilogo deterministico</h3>
              <p className="design-costs__headline-text">{evaluation.headline}</p>
            </div>
            <span
              className={`design-costs__status ${
                evaluation.is_complete ? "design-costs__status--complete" : "design-costs__status--incomplete"
              }`}
            >
              {evaluation.is_complete
                ? "Completo"
                : `Incompleto — ${evaluation.missing_items.length} ${
                    evaluation.missing_items.length === 1 ? "voce mancante" : "voci mancanti"
                  }`}
            </span>
          </div>

          {evaluation.missing_items.length > 0 ? (
            <div className="design-costs__missing" role="region" aria-label="Avvisi voci di costo mancanti">
              <h4>Costi mancanti o incompleti</h4>
              <ul>
                {evaluation.missing_items.map((item, idx) => (
                  <li key={`${item.kind}-${item.item_id ?? item.name}-${idx}`}>
                    <strong>{item.name}</strong>: {item.message}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          <dl className="design-costs__kpis">
            <div>
              <dt>CAPEX acquistato</dt>
              <dd>{formatMoney(evaluation.total_capex_purchased, currency)}</dd>
            </div>
            <div>
              <dt>CAPEX installato</dt>
              <dd>{formatMoney(evaluation.total_capex_installed, currency)}</dd>
            </div>
            <div>
              <dt>Contingenza</dt>
              <dd>{formatMoney(evaluation.contingency_amount, currency)}</dd>
            </div>
            <div>
              <dt>CAPEX con contingenza</dt>
              <dd>{formatMoney(evaluation.total_capex_with_contingency, currency)}</dd>
            </div>
            <div>
              <dt>CAPEX annualizzato</dt>
              <dd>{formatMoney(evaluation.annualized_capex, currency)}</dd>
            </div>
            <div>
              <dt>Manutenzione periodica annua</dt>
              <dd>{formatMoney(evaluation.periodic_maintenance_annual, currency)}</dd>
            </div>
            <div>
              <dt>OPEX annuo totale</dt>
              <dd>{formatMoney(evaluation.total_annual_opex, currency)}</dd>
            </div>
            <div>
              <dt>Costo annuo totale</dt>
              <dd>{formatMoney(evaluation.total_annualized_cost, currency)}</dd>
            </div>
          </dl>

          <div className="design-costs__subcat">
            <h4>OPEX per sottocategoria</h4>
            {Object.keys(evaluation.opex_by_subcategory).length ? (
              <table className="design-costs__table">
                <thead>
                  <tr>
                    <th>Sottocategoria</th>
                    <th>Importo annuo</th>
                    <th>Quota</th>
                  </tr>
                </thead>
                <tbody>
                  {evaluation.opex_subcategory_hotspots.length
                    ? evaluation.opex_subcategory_hotspots.map((row) => (
                        <tr key={row.item_id}>
                          <td>{row.name}</td>
                          <td className="design-costs__num">{formatMoney(row.amount, currency)}</td>
                          <td className="design-costs__num">{row.share_pct.toFixed(1)}%</td>
                        </tr>
                      ))
                    : Object.entries(evaluation.opex_by_subcategory).map(([subcat, amount]) => (
                        <tr key={subcat}>
                          <td>{subcat}</td>
                          <td className="design-costs__num">{formatMoney(amount, currency)}</td>
                          <td className="design-costs__num">0.0%</td>
                        </tr>
                      ))}
                </tbody>
              </table>
            ) : (
              <p className="design-empty">Nessun OPEX registrato.</p>
            )}
          </div>

          <div className="design-costs__hotspots-head">
            <h4>Hotspot di costo</h4>
            <p>{evaluation.hotspot_summary}</p>
          </div>
          <div className="design-costs__hotspots-grid">
            <HotspotList title="Hotspot annualizzati" items={evaluation.annualized_hotspots} currency={currency} />
            <HotspotList title="Hotspot CAPEX" items={evaluation.capex_hotspots} currency={currency} />
            <HotspotList title="Hotspot OPEX" items={evaluation.opex_hotspots} currency={currency} />
          </div>
        </section>
      ) : null}
    </section>
  );
}
