import { useEffect, useRef, useState } from "react";
import { listenForJarvisChange } from "../app/workspaceActionSurface";
import { designTarget } from "../app/designTargets";
import { diffDesignVersions, type DesignComponent, type DesignVersion } from "../api/designProject";
import NumericInput from "../components/ui/NumericInput";
import DesignCostsOverview from "./DesignCostsOverview";
import { DETAIL_LABEL, moneyText as formatMoney, type CostDetail } from "./designCostsLogic";
import {
  evaluateWorkspaceEconomics,
  getWorkspaceEconomics,
  putWorkspaceEconomics,
  undoWorkspaceEconomics,
  type CapexCategory,
  type CapexItem,
  type DepreciationMethod,
  type EconomicsAssumptions,
  type EconomicsEvaluation,
  type EconomicsModelInput,
  type OpexItem,
  type OpexSubcategory,
  type EconomicsDiffSummary,
  type ProfileRole,
  type ProductionDrivers,
  DEFAULT_DRIVERS,
} from "../api/economics";

const CAPEX_CATEGORIES: readonly { value: CapexCategory; label: string }[] = [
  { value: "equipment", label: "Attrezzature" },
  { value: "instrumentation", label: "Strumentazione" },
  { value: "piping", label: "Tubazioni" },
  { value: "civil", label: "Opere civili" },
  { value: "installation", label: "Installazione" },
  { value: "other", label: "Altro" },
];

const OPEX_SUBCATEGORIES: readonly { value: OpexSubcategory; label: string }[] = [
  { value: "utilities_energy", label: "Energia e utenze" },
  { value: "raw_materials", label: "Materie prime" },
  { value: "consumables", label: "Consumabili" },
  { value: "labor", label: "Personale" },
  { value: "maintenance", label: "Manutenzione" },
  { value: "waste_treatment", label: "Trattamento rifiuti" },
  { value: "insurance_overhead", label: "Assicurazioni e generali" },
  { value: "other", label: "Altro" },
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
  production_drivers: DEFAULT_DRIVERS,
};

function makeItemId(prefix: string): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `${prefix}-${crypto.randomUUID().slice(0, 8)}`;
  }
  return `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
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

export default function DesignEconomicsPanel({
  workspaceId,
  components,
  projectId, version, versions, onRoleChange,
}: Readonly<{ workspaceId: string; components: readonly DesignComponent[]; projectId: string;
  version: DesignVersion; versions: readonly DesignVersion[]; onRoleChange: (role: ProfileRole) => Promise<void> }>) {
  const [model, setModel] = useState<EconomicsModelInput>(EMPTY_MODEL);
  const [evaluation, setEvaluation] = useState<EconomicsEvaluation | null>(null);
  const [updatedAt, setUpdatedAt] = useState<string | null>(null);
  const [writtenBy, setWrittenBy] = useState<"user" | "assistant">("user");
  const [undoToken, setUndoToken] = useState<string | null>(null);
  const [isPreview, setIsPreview] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const defaultBase = [...versions].reverse().find((item) => item.profile_role === "prototype")?.id ?? versions[versions.length - 2]?.id ?? version.id;
  const defaultTarget = [...versions].reverse().find((item) => item.profile_role === "target")?.id ?? versions[versions.length - 1]?.id ?? version.id;
  const [baseVersionId, setBaseVersionId] = useState(defaultBase);
  const [targetVersionId, setTargetVersionId] = useState(defaultTarget);
  const [comparison, setComparison] = useState<EconomicsDiffSummary | null>(null);
  // The numbers last saved: a preview shows how far it moved from them. The side pane holds the details, one click deeper.
  const [saved, setSaved] = useState<EconomicsEvaluation | null>(null);
  const [detail, setDetail] = useState<CostDetail | null>(null);
  const [focus, setFocus] = useState<string | null>(null);
  const detailRef = useRef<HTMLElement | null>(null);
  const open = (next: CostDetail, id: string | null = null) => { setDetail(next); setFocus(id); };
  useEffect(() => {
    if (!detail) return undefined;
    const close = (event: KeyboardEvent) => { if (event.key === "Escape" && !event.defaultPrevented) setDetail(null); };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [detail]);
  useEffect(() => {
    if (focus) detailRef.current?.querySelector(`[data-row="${CSS.escape(focus)}"]`)?.scrollIntoView({ block: "center" });
  }, [detail, focus]);

  const [savedModel, setSavedModel] = useState("");
  const [changedMeanwhile, setChangedMeanwhile] = useState(false);
  const show = (res: Awaited<ReturnType<typeof getWorkspaceEconomics>>) => {
    const next = { ...res.model, production_drivers: res.model.production_drivers ?? DEFAULT_DRIVERS };
    setModel(next);
    setSavedModel(JSON.stringify(next));
    setEvaluation(res.evaluation);
    setSaved(res.evaluation);
    setUpdatedAt(res.updated_at);
    setWrittenBy(res.written_by);
    setUndoToken(res.undo_token);
    setChangedMeanwhile(false);
  };

  useEffect(() => {
    let live = true;
    setLoading(true);
    setError(null);
    setIsPreview(false);
    void getWorkspaceEconomics(workspaceId)
      .then((res) => {
        if (!live) return;
        show(res);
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

  // Jarvis changed the costs: read them again, unless something typed here is still to be saved.
  const typed = useRef(false);
  const savedNow = useRef("");
  savedNow.current = savedModel;
  typed.current = Boolean(evaluation) && JSON.stringify(model) !== savedModel;
  const readAgain = async (evenOverTyped: boolean) => {
    try {
      const res = await getWorkspaceEconomics(workspaceId);
      if (typed.current && !evenOverTyped) {
        const theirs = JSON.stringify({ ...res.model, production_drivers: res.model.production_drivers ?? DEFAULT_DRIVERS });
        if (theirs !== savedNow.current) setChangedMeanwhile(true);
        return;
      }
      show(res);
      setIsPreview(false);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Impossibile caricare il modello economico.");
    }
  };
  useEffect(() => listenForJarvisChange(() => void readAgain(false)), [workspaceId]); // eslint-disable-line react-hooks/exhaustive-deps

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
      show(res);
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
      show(res);
      setIsPreview(false);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Annullamento modifica assistente non riuscito.");
    } finally {
      setBusy(false);
    }
  };

  const currency = evaluation?.currency ?? model.assumptions.currency ?? "EUR";
  const componentMap = new Map(components.map((item) => [item.id, item.name]));
  const drivers = model.production_drivers ?? DEFAULT_DRIVERS;
  const setDriver = (name: keyof Pick<ProductionDrivers, "service_life_years" | "maintenance_hours_per_month" | "areal_productivity_g_m2_day" | "specific_energy_kwh_per_kg">,
    patch: Partial<ProductionDrivers[typeof name]>) => setModel((current) => ({ ...current, production_drivers: {
      ...(current.production_drivers ?? DEFAULT_DRIVERS), [name]: { ...(current.production_drivers ?? DEFAULT_DRIVERS)[name], ...patch },
    } }));
  const setScale = (name: keyof Pick<ProductionDrivers, "maintenance_hourly_rate" | "culture_area_m2" | "operating_days_per_year" | "electricity_price_per_kwh">,
    value: number | null) => setModel((current) => ({ ...current, production_drivers: { ...(current.production_drivers ?? DEFAULT_DRIVERS), [name]: value } }));

  return (
    <section
      className="design-project__panel design-project__main design-costs"
      aria-label="Costi"
      data-detail={detail ?? undefined}
      {...designTarget("design.panel.costs")}
    >
      <div className="design-costs__front">
        <div className="design-costs__header">
          <div>
            <h2>Costi</h2>
            <p className="design-costs__meta">{updatedAt ? `Salvato ${new Date(updatedAt).toLocaleString("it-IT", { dateStyle: "short", timeStyle: "short" })}` : "Non ancora salvato"}</p>
          </div>
          <div className="design-costs__profile">
            <label htmlFor="econ-profile-role">Profilo · {version.label}</label>
            <select id="econ-profile-role" value={version.profile_role ?? ""} disabled={busy}
              onChange={(event) => void onRoleChange((event.target.value || null) as ProfileRole)}>
              <option value="">Senza profilo</option><option value="prototype">V0 · prototype</option><option value="target">V1 · target</option>
            </select>
          </div>
          <div className="design-costs__actions">
            <button type="button" disabled={loading || busy} onClick={() => void handleSimulate()}>
              Simula senza salvare
            </button>
            <button type="button" className="design-costs__save" disabled={loading || busy} onClick={() => void handleSave()}>
              Salva
            </button>
          </div>
        </div>

        {changedMeanwhile && <p className="design-costs__note" role="status">
          Jarvis ha cambiato i costi mentre qui c'è qualcosa di scritto e non salvato. <button type="button" onClick={() => void readAgain(true)}>Mostra i suoi</button>
        </p>}
        {writtenBy === "assistant" ? (
          <div className="design-costs__assistant-banner" role="status">
            <span className="design-costs__assistant-badge">scritto dall&apos;assistente</span>
            {undoToken ? (
              <button type="button" disabled={busy} onClick={() => void handleUndo()}>
                Annulla
              </button>
            ) : null}
          </div>
        ) : null}
        {isPreview ? (
          <div className="design-costs__preview-banner" role="status">
            <strong>Anteprima non salvata</strong>
          </div>
        ) : null}
        {error ? (
          <p role="alert" className="design-project__error">
            {error}
          </p>
        ) : null}
        {loading ? <p role="status" className="design-costs__note">Caricamento…</p> : null}

        <DesignCostsOverview evaluation={evaluation} model={model} saved={saved} preview={isPreview} onOpen={open} />

        <div className="design-costs__tabs" role="group" aria-label="Dettagli">
          {(Object.keys(DETAIL_LABEL) as CostDetail[]).map((id) => <button key={id} type="button" aria-pressed={detail === id}
            onClick={() => (detail === id ? setDetail(null) : open(id))}>
            {DETAIL_LABEL[id]}{id === "capex" ? ` · ${model.capex_items.length}` : id === "opex" ? ` · ${model.opex_items.length}` : ""}
          </button>)}
        </div>
      </div>

      {detail ? (
        <aside className="design-costs__detail" aria-label={DETAIL_LABEL[detail]} ref={detailRef}>
          <header className="design-costs__detail-head">
            <h3>{DETAIL_LABEL[detail]}</h3>
            <button type="button" className="design-costs__close" aria-label="Chiudi il dettaglio (Esc)" onClick={() => setDetail(null)}>Chiudi</button>
          </header>
          {detail === "ipotesi" ? (
            <section aria-label="Ipotesi economiche" className="design-costs__section">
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
          ) : null}
          {detail === "capex" ? (
            <section aria-label="Tabella CAPEX" className="design-costs__section">
              <div className="design-costs__section-head">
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
                        <th>Should-cost e materia prima</th>
                        <th aria-label="Azioni CAPEX" />
                      </tr>
                    </thead>
                    <tbody>
                      {model.capex_items.map((item, idx) => {
                        const capexBreakdown = evaluation?.capex_breakdown.find((entry) => entry.id === item.id);
                        return (
                        <tr key={item.id} data-row={item.id} className={focus === item.id ? "design-costs__row--focus" : undefined}>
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
                          <td><details><summary>Quotazioni e materia prima</summary>
                            <label>Approvvigionamento <select aria-label={`CAPEX approvvigionamento ${idx + 1}`} value={item.sourcing_kind ?? ""}
                              onChange={(event) => updateCapexRow(idx, { sourcing_kind: (event.target.value || null) as CapexItem["sourcing_kind"] })}>
                              <option value="">—</option>{["off_the_shelf", "3d_printed", "custom_fabricated", "other"].map((kind) => <option key={kind} value={kind}>{kind}</option>)}
                            </select></label>
                            {(["1", "1k", "10k"] as const).map((tier) => {
                              const key = `quote_${tier}` as "quote_1" | "quote_1k" | "quote_10k";
                              const quote = item[key];
                              const change = (patch: Partial<NonNullable<typeof quote>>) => updateCapexRow(idx, { [key]: { unit_cost: 0, source: "", quote_date: null, ...quote, ...patch } });
                              return <fieldset key={tier}><legend>Quotazione {tier}</legend>
                                <NumberField ariaLabel={`CAPEX quotazione ${tier} costo ${idx + 1}`} nullable min={0} value={quote?.unit_cost ?? null}
                                  onChangeNumber={(next) => updateCapexRow(idx, { [key]: next === null ? null : { unit_cost: next, source: quote?.source ?? "", quote_date: quote?.quote_date ?? null } })} />
                                <input aria-label={`CAPEX quotazione ${tier} fonte ${idx + 1}`} placeholder="Fonte" maxLength={200} value={quote?.source ?? ""} onChange={(event) => change({ source: event.target.value })} />
                                <input aria-label={`CAPEX quotazione ${tier} data ${idx + 1}`} type="date" value={quote?.quote_date ?? ""} onChange={(event) => change({ quote_date: event.target.value || null })} />
                              </fieldset>;
                            })}
                            <label>Livello attivo <select aria-label={`CAPEX livello volume ${idx + 1}`} value={item.active_volume_tier ?? ""}
                              onChange={(event) => updateCapexRow(idx, { active_volume_tier: (event.target.value || null) as CapexItem["active_volume_tier"] })}>
                              <option value="">Costo unitario</option><option value="1">1</option><option value="1k">1k</option><option value="10k">10k</option>
                            </select></label>
                            <label>Densità kg/m³ <NumberField ariaLabel={`CAPEX densità ${idx + 1}`} nullable min={0} minExclusive value={item.material_density_kg_m3 ?? null}
                              onChangeNumber={(value) => updateCapexRow(idx, { material_density_kg_m3: value })} /></label>
                            <label>Materia prima €/kg <NumberField ariaLabel={`CAPEX prezzo materia prima ${idx + 1}`} nullable min={0} value={item.material_price_per_kg ?? null}
                              onChangeNumber={(value) => updateCapexRow(idx, { material_price_per_kg: value })} /></label>
                            <label>Volume manuale mm³ <NumberField ariaLabel={`CAPEX volume manuale ${idx + 1}`} nullable min={0} minExclusive value={item.cad_volume_mm3_override ?? null}
                              onChangeNumber={(value) => updateCapexRow(idx, { cad_volume_mm3_override: value })} /></label>
                            <p>{capexBreakdown?.volume_mm3 != null ? `Volume ${capexBreakdown.volume_mm3} mm³ (${capexBreakdown.volume_source})` : "Volume CAD mancante"}</p>
                            <p>Raw-material floor: {capexBreakdown?.raw_material_floor_total != null ? formatMoney(capexBreakdown.raw_material_floor_total, currency) : "—"}</p>
                          </details></td>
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
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p className="design-empty">Nessuna voce CAPEX configurata.</p>
              )}
            </section>
          ) : null}
          {detail === "opex" ? (
            <section aria-label="Tabella OPEX" className="design-costs__section">
              <div className="design-costs__section-head">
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
                        <tr key={item.id} data-row={item.id} className={focus === item.id ? "design-costs__row--focus" : undefined}>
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
          ) : null}
          {detail === "driver" ? (
            <section aria-label="Driver di produzione e €/kg" className="design-costs__section">
              {([[
                "service_life_years", "Vita utile (anni)"], ["maintenance_hours_per_month", "Ore manutenzione/mese"],
                ["areal_productivity_g_m2_day", "Produttività areale g/(m²·giorno)"], ["specific_energy_kwh_per_kg", "Energia specifica kWh/kg"],
              ] as const).map(([name, label]) => <fieldset key={name}><legend>{label}</legend>
                <NumberField ariaLabel={label} nullable min={0} minExclusive={name === "service_life_years" || name === "areal_productivity_g_m2_day"}
                  value={drivers[name].value} onChangeNumber={(value) => setDriver(name, { value })} />
                <label>Provenienza <select aria-label={`${label} provenienza`} value={drivers[name].provenance}
                  onChange={(event) => setDriver(name, { provenance: event.target.value as ProductionDrivers[typeof name]["provenance"] })}>
                  <option value="assumed">assumed</option><option value="literature">literature</option><option value="measured">measured</option>
                </select></label>
                <label>Fonte <input aria-label={`${label} fonte`} maxLength={300} value={drivers[name].source_note}
                  onChange={(event) => setDriver(name, { source_note: event.target.value })} /></label>
                <label>Sensibilità ±% <NumberField ariaLabel={`${label} sensibilità`} min={0} minExclusive max={90}
                  value={drivers[name].sensitivity_pct} onChangeNumber={(value) => { if (value !== null) setDriver(name, { sensitivity_pct: value }); }} /></label>
              </fieldset>)}
              {([[
                "maintenance_hourly_rate", "Tariffa manutenzione €/h"], ["culture_area_m2", "Area coltura m²"],
                ["operating_days_per_year", "Giorni operativi/anno"], ["electricity_price_per_kwh", "Prezzo elettricità €/kWh"],
              ] as const).map(([name, label]) => <label key={name}>{label}<NumberField ariaLabel={label} nullable={name !== "operating_days_per_year"}
                min={0} minExclusive={name === "culture_area_m2" || name === "operating_days_per_year"}
                max={name === "operating_days_per_year" ? 366 : undefined}
                value={drivers[name]} onChangeNumber={(value) => setScale(name, value)} /></label>)}
              {model.assumptions.periodic_maintenance_pct > 0 && (drivers.maintenance_hours_per_month.value ?? 0) > 0 ?
                <p>La manutenzione periodica (%) e le ore di manutenzione sono entrambe attive.</p> : null}
              <p>€/kg dry weight: {evaluation?.cost_per_kg_dry_weight != null ? formatMoney(evaluation.cost_per_kg_dry_weight, currency) : "Driver mancanti"}</p>
              {evaluation?.driver_sensitivities?.length ? <table className="design-costs__table"><caption>Sensibilità (ordine tornado)</caption>
                <thead><tr><th>Driver</th><th>Provenienza</th><th>−%</th><th>+%</th><th>Delta €/kg</th></tr></thead>
                <tbody>{evaluation.driver_sensitivities.map((row) => <tr key={row.driver}><td>{row.driver}</td><td>{row.provenance}</td>
                  <td>{row.cost_per_kg_at_minus_pct.toFixed(4)}</td><td>{row.cost_per_kg_at_plus_pct.toFixed(4)}</td><td>{row.delta_cost_per_kg_spread.toFixed(4)}</td></tr>)}</tbody>
              </table> : null}
            </section>
          ) : null}
          {detail === "versioni" ? (
            <section aria-label="Confronta versioni (V0 / V1)" className="design-costs__section">
              <label>Versione base <select aria-label="Versione base" value={baseVersionId} onChange={(event) => setBaseVersionId(event.target.value)}>
                {versions.map((item) => <option key={item.id} value={item.id}>{item.label} {item.profile_role ?? ""}</option>)}
              </select></label>
              <label>Versione target <select aria-label="Versione target" value={targetVersionId} onChange={(event) => setTargetVersionId(event.target.value)}>
                {versions.map((item) => <option key={item.id} value={item.id}>{item.label} {item.profile_role ?? ""}</option>)}
              </select></label>
              <button type="button" disabled={busy || versions.length < 2} onClick={() => void diffDesignVersions(projectId, baseVersionId, targetVersionId)
                .then((result) => { setComparison(result.economics); setError(null); }).catch((cause: unknown) => setError(cause instanceof Error ? cause.message : "Confronto non riuscito."))}>Confronta</button>
              {comparison ? <table className="design-costs__table"><thead><tr><th>Voce</th><th>Base</th><th>Target</th><th>Delta</th><th>Delta %</th></tr></thead><tbody>
                {([ ["CAPEX", "total_capex_with_contingency", "capex_delta", "capex_delta_pct"], ["OPEX annuo", "total_annual_opex", "opex_delta", "opex_delta_pct"],
                  ["Costo annualizzato", "total_annualized_cost", "annualized_delta", "annualized_delta_pct"], ["Costo annuo effettivo", "effective_annual_cost", "effective_annual_delta", "effective_annual_delta_pct"],
                  ["Raw-material floor", "raw_material_floor", null, null], ["€/kg", "cost_per_kg", "cost_per_kg_delta", "cost_per_kg_delta_pct"] ] as const).map(([label, key, deltaKey, pctKey]) => {
                    const base = comparison[`base_${key}` as keyof EconomicsDiffSummary] as number | null;
                    const target = comparison[`target_${key}` as keyof EconomicsDiffSummary] as number | null;
                    const delta = deltaKey ? comparison[deltaKey as keyof EconomicsDiffSummary] as number | null : base != null && target != null ? target - base : null;
                    const pct = pctKey ? comparison[pctKey as keyof EconomicsDiffSummary] as number | null : (base != null && target != null && base !== 0 ? ((target - base) / base) * 100 : null);
                    return <tr key={label}><td>{label}</td><td>{base == null ? "—" : formatMoney(base, currency)}</td><td>{target == null ? "—" : formatMoney(target, currency)}</td><td>{delta == null ? "—" : formatMoney(delta, currency)}</td><td>{pct == null ? "—" : `${pct >= 0 ? "+" : ""}${pct.toFixed(1)}%`}</td></tr>;
                  })}</tbody></table> : null}
            </section>
          ) : null}
          {detail === "scomposizione" ? (
            <section aria-label="Da dove vengono i numeri" className="design-costs__section design-costs__results">
              {evaluation ? (
                <>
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
                </>
              ) : <p className="design-costs__empty">empty</p>}
            </section>
          ) : null}
        </aside>
      ) : null}
    </section>
  );
}
