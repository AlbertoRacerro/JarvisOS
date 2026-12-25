import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { listBioCards, type BioCard } from "../../api/bioModels";
import {
  listCfdPipeRuns,
  type CfdPipeRunSummary,
  type DraftObject,
  type DraftOp,
  type DraftRegistry,
  type RegistryUnit,
  type ShearExposureResultRead,
} from "../../api/processDraft";
import QuantityInput from "./QuantityInput";
import { ownerLabel } from "./processOwners";

const SOURCE_LABELS: Record<string, string> = {
  screening_smooth_pipe: "Screening · tubo liscio (Blasius)",
  screening_bare_impeller: "Screening · girante nuda (Wichterle–Chisti)",
  cfd_pipe_run: "CFD · simulazione bluecad/cfd_pipe",
  cfd_summary: "CFD · riepilogo generico (CfdShearSummaryV1)",
};

const GEOMETRY_LABELS: Record<string, string> = {
  smooth_circular_pipe: "Tubo circolare liscio",
  bare_centrifugal_impeller: "Girante centrifuga nuda",
  pipe_with_inserts: "Tubo con inserti / deflettori",
  bend_or_valve: "Curva o valvola",
  sparger_or_nozzle: "Sparger o ugello",
  membrane_module: "Modulo a membrana",
  other_complex: "Altra geometria complessa",
};

const OPTIONAL_UNSET_KEYS = new Set([
  "pipe_diameter",
  "impeller_diameter",
  "impeller_rpm",
  "fluid_density",
  "fluid_viscosity",
  "culture_volume",
  "exposure_hours",
]);

function SourceBadge({ source }: Readonly<{ source?: string }>) {
  const label = source || "default";
  return (
    <span
      className={`shear-source-badge shear-source-badge--${label}`}
      data-testid={`shear-source-${label}`}
      style={{
        display: "inline-block",
        fontSize: "0.72rem",
        padding: "1px 6px",
        borderRadius: "4px",
        border: "1px solid #cbd5e1",
        background: label === "chat" ? "#eff6ff" : label === "local_model" ? "#f5f3ff" : label === "user" ? "#ecfdf5" : "#f8fafc",
        color: "#334155",
        marginLeft: "6px",
      }}
    >
      {label}
    </span>
  );
}

export default function ShearExposureInspector({
  workspaceId,
  unit,
  spec,
  registry,
  steadyResult,
  apply,
  libraryOpen,
  openLibrary,
  showError,
}: Readonly<{
  workspaceId: string;
  unit: DraftObject;
  spec: RegistryUnit;
  registry: DraftRegistry;
  steadyResult?: ShearExposureResultRead;
  apply(ops: DraftOp[]): Promise<unknown>;
  libraryOpen: boolean;
  openLibrary(): void;
  showError(message: string): void;
}>) {
  const [form, setForm] = useState<Record<string, { text: string; unit: string }>>({});
  const [optimisticOpts, setOptimisticOpts] = useState<Record<string, string | boolean | null>>({});
  const [cfdRuns, setCfdRuns] = useState<CfdPipeRunSummary[]>([]);
  const [cards, setCards] = useState<BioCard[]>([]);
  const [cfdIdDraft, setCfdIdDraft] = useState({
    cfd_component_id: String(unit.options?.cfd_component_id ?? ""),
    cfd_run_id: String(unit.options?.cfd_run_id ?? ""),
    cfd_summary_id: String(unit.options?.cfd_summary_id ?? ""),
  });

  useEffect(() => {
    setForm({});
  }, [unit.id, unit.params]);

  useEffect(() => {
    setOptimisticOpts({});
  }, [unit.id, unit.options]);

  useEffect(() => {
    setCfdIdDraft({
      cfd_component_id: String(unit.options?.cfd_component_id ?? ""),
      cfd_run_id: String(unit.options?.cfd_run_id ?? ""),
      cfd_summary_id: String(unit.options?.cfd_summary_id ?? ""),
    });
  }, [unit.id, unit.options?.cfd_component_id, unit.options?.cfd_run_id, unit.options?.cfd_summary_id]);

  const reloadMeta = useCallback(() => {
    void Promise.all([
      listCfdPipeRuns(workspaceId).catch(() => [] as CfdPipeRunSummary[]),
      listBioCards(workspaceId).catch(() => [] as BioCard[]),
    ]).then(([runs, bioCards]) => {
      setCfdRuns(runs);
      setCards(bioCards);
    });
  }, [workspaceId]);

  useEffect(() => {
    reloadMeta();
  }, [reloadMeta]);

  const libraryWasOpen = useRef(libraryOpen);
  useEffect(() => {
    if (libraryWasOpen.current && !libraryOpen) reloadMeta();
    libraryWasOpen.current = libraryOpen;
  }, [libraryOpen, reloadMeta]);

  const opts = useMemo(() => ({ ...(unit.options ?? {}), ...optimisticOpts }), [unit.options, optimisticOpts]);
  const settingSources = unit.setting_sources ?? {};
  const sourceKind = String(opts.source_kind ?? "screening_smooth_pipe");
  const geometryFamily = String(opts.geometry_family ?? "smooth_circular_pipe");
  const hasInserts = Boolean(opts.has_inserts ?? false);
  const returnsToCulture = opts.returns_to_culture !== false;
  const pumpCatalogRpm = String(opts.pump_catalog_rpm ?? "none");

  const screeningRefusalReason = useMemo(() => {
    if (sourceKind !== "screening_smooth_pipe" && sourceKind !== "screening_bare_impeller") return null;
    if (hasInserts) {
      return "Le correlazioni di screening (Blasius / Wichterle–Chisti) non sono valide con inserti interni o deflettori: usare OpenFOAM CFD (cfd_pipe_run o cfd_summary).";
    }
    if (sourceKind === "screening_smooth_pipe" && geometryFamily !== "smooth_circular_pipe") {
      return `La correlazione smooth-pipe si applica solo a smooth_circular_pipe (non ${geometryFamily}): usare OpenFOAM CFD.`;
    }
    if (sourceKind === "screening_bare_impeller" && geometryFamily !== "bare_centrifugal_impeller") {
      return `La correlazione bare-impeller si applica solo a bare_centrifugal_impeller (non ${geometryFamily}): usare OpenFOAM CFD.`;
    }
    return null;
  }, [sourceKind, geometryFamily, hasInserts]);

  const cfdPipeMismatchReason = useMemo(() => {
    if (sourceKind !== "cfd_pipe_run") return null;
    if (hasInserts || geometryFamily !== "smooth_circular_pipe") {
      return `cfd_pipe_run (bluecad/cfd_pipe) modella solo tubi circolari lisci senza inserti (selezionato geometry_family=${geometryFamily}, has_inserts=${String(hasInserts)}); per geometrie complesse o con inserti usare cfd_summary (Spec 477).`;
    }
    return null;
  }, [sourceKind, geometryFamily, hasInserts]);

  const setOption = (patch: Record<string, string | boolean | null>) => {
    setOptimisticOpts((old) => ({ ...old, ...patch }));
    void Promise.resolve(apply([{ op: "set_unit_params", unit: unit.id, options: patch }])).catch(() => {
      setOptimisticOpts({});
    });
  };

  const applyParams = () => {
    const values: Record<string, { value: number; unit: string }> = {};
    for (const param of spec.params) {
      const entry = form[param.key];
      if (!entry || !entry.text.trim()) continue;
      const numeric = Number(entry.text);
      if (!Number.isFinite(numeric)) {
        showError(`Inserisci un numero finito per ${param.label}.`);
        return;
      }
      values[param.key] = { value: numeric, unit: entry.unit };
    }
    if (!Object.keys(values).length) return;
    void apply([{ op: "set_unit_params", unit: unit.id, values }]);
  };

  const clearParam = (key: string) => {
    void apply([{ op: "set_unit_params", unit: unit.id, unset: [key] }]);
  };

  const pinCard = (cardId: string) => {
    if (!cardId) {
      void apply([{ op: "set_unit_model", unit: unit.id, model: null }]);
      return;
    }
    const card = cards.find((c) => c.id === cardId);
    if (!card) return;
    void apply([
      {
        op: "set_unit_model",
        unit: unit.id,
        model: { card_id: card.id, card_revision: card.revision, card_digest: card.digest },
      },
    ]);
  };

  const optionChoice = (key: string): string[] =>
    spec.options?.find((o) => o.key === key)?.choices ?? [];

  const selectedCfdValue =
    opts.cfd_component_id && opts.cfd_run_id ? `${String(opts.cfd_component_id)}::${String(opts.cfd_run_id)}` : "";

  return (
    <section className="shear-inspector" aria-label="Ispettore esposizione al taglio" data-testid="shear-exposure-inspector">
      <p className="draft-owner-line">
        <span className="draft-owner-badge-label">{ownerLabel(spec.owner)}</span> · Regola coltura: {spec.culture_rule}
      </p>

      {screeningRefusalReason && (
        <div
          role="alert"
          data-testid="shear-insert-refusal-banner"
          style={{
            background: "#fef2f2",
            border: "1px solid #fecaca",
            color: "#991b1b",
            padding: "8px 10px",
            borderRadius: "6px",
            marginBottom: "10px",
            fontSize: "0.85rem",
          }}
        >
          <strong>SHEAR_CORRELATION_OUTSIDE_VALIDITY:</strong> {screeningRefusalReason}{" "}
          <button
            type="button"
            onClick={() => setOption({ source_kind: hasInserts || geometryFamily !== "smooth_circular_pipe" ? "cfd_summary" : "cfd_pipe_run" })}
            style={{ marginLeft: "6px" }}
          >
            {hasInserts || geometryFamily !== "smooth_circular_pipe" ? "Passa a OpenFOAM CFD (cfd_summary)" : "Passa a OpenFOAM CFD (cfd_pipe_run)"}
          </button>
        </div>
      )}

      {cfdPipeMismatchReason && (
        <div
          role="alert"
          data-testid="shear-cfd-geometry-mismatch-banner"
          style={{
            background: "#fffbeb",
            border: "1px solid #fde68a",
            color: "#92400e",
            padding: "8px 10px",
            borderRadius: "6px",
            marginBottom: "10px",
            fontSize: "0.85rem",
          }}
        >
          <strong>SHEAR_CFD_GEOMETRY_MISMATCH:</strong> {cfdPipeMismatchReason}{" "}
          <button
            type="button"
            onClick={() => setOption({ source_kind: "cfd_summary" })}
            style={{ marginLeft: "6px" }}
          >
            Passa a cfd_summary (Spec 477)
          </button>
        </div>
      )}

      <fieldset className="draft-fieldset" aria-label="Shear source and geometry options">
        <legend>Sorgente di taglio e geometria</legend>

        <label>
          <span>
            Sorgente (`source_kind`) <SourceBadge source={settingSources.source_kind} />
          </span>
          <select
            aria-label="Shear source"
            data-testid="shear-source-kind"
            value={sourceKind}
            onChange={(e) => setOption({ source_kind: e.target.value })}
          >
            {optionChoice("source_kind").map((choice) => (
              <option key={choice} value={choice}>
                {SOURCE_LABELS[choice] ?? choice}
              </option>
            ))}
          </select>
        </label>

        <label>
          <span>
            Famiglia geometrica (`geometry_family`) <SourceBadge source={settingSources.geometry_family} />
          </span>
          <select
            aria-label="Geometry family"
            data-testid="shear-geometry-family"
            value={geometryFamily}
            onChange={(e) => setOption({ geometry_family: e.target.value })}
          >
            {optionChoice("geometry_family").map((choice) => (
              <option key={choice} value={choice}>
                {GEOMETRY_LABELS[choice] ?? choice}
              </option>
            ))}
          </select>
        </label>

        <label style={{ display: "flex", alignItems: "center", gap: "6px" }}>
          <input
            type="checkbox"
            aria-label="Has internal inserts or baffles"
            data-testid="shear-has-inserts"
            checked={hasInserts}
            onChange={(e) => setOption({ has_inserts: e.target.checked })}
          />
          <span>
            Ha inserti o deflettori interni (`has_inserts`) <SourceBadge source={settingSources.has_inserts} />
          </span>
        </label>

        <label style={{ display: "flex", alignItems: "center", gap: "6px" }}>
          <input
            type="checkbox"
            aria-label="Returns to culture"
            data-testid="shear-returns-to-culture"
            checked={returnsToCulture}
            onChange={(e) => setOption({ returns_to_culture: e.target.checked })}
          />
          <span>
            Ritorna in coltura (`returns_to_culture`) <SourceBadge source={settingSources.returns_to_culture} />
          </span>
        </label>
        {!returnsToCulture && (
          <p className="draft-hint" data-testid="shear-harvest-hint">
            Percorso raccolta / scarico: lo sforzo di taglio viene calcolato e mostrato, senza penalizzare la vitalità della coltura.
          </p>
        )}

        <label>
          <span>
            Curva pompa a catalogo (`pump_catalog_rpm`) <SourceBadge source={settingSources.pump_catalog_rpm} />
          </span>
          <select
            aria-label="Pump catalog curve"
            data-testid="shear-pump-catalog-rpm"
            value={pumpCatalogRpm}
            onChange={(e) => setOption({ pump_catalog_rpm: e.target.value })}
          >
            {optionChoice("pump_catalog_rpm").map((choice) => (
              <option key={choice} value={choice}>
                {choice === "none" ? "Nessuna (usa velocità esplicita)" : `ARBO SealPro KR-32-95 (${choice} rpm)`}
              </option>
            ))}
          </select>
        </label>
      </fieldset>

      <fieldset className="draft-fieldset" aria-label="CFD source selection">
        <legend>Sorgente CFD (OpenFOAM)</legend>

        <label>
          <span>Seleziona run CFD pipe nel workspace</span>
          <select
            aria-label="Select CFD pipe run"
            data-testid="shear-cfd-run-picker"
            value={selectedCfdValue}
            onChange={(e) => {
              const raw = e.target.value;
              if (!raw) {
                setOption({ cfd_component_id: null, cfd_run_id: null });
                return;
              }
              const [cid, rid] = raw.split("::");
              setOption({ cfd_component_id: cid, cfd_run_id: rid });
            }}
          >
            <option value="">Nessun run CFD selezionato</option>
            {cfdRuns.map((run) => (
              <option key={`${run.component_id}::${run.run_id}`} value={`${run.component_id}::${run.run_id}`}>
                {run.component_id} · {run.run_id.slice(0, 8)} ({run.state ?? "?"}
                {run.wall_shear_pa != null ? `, τw=${run.wall_shear_pa.toPrecision(4)} Pa` : ""}
                {run.quality_label ? `, ${run.quality_label}` : ""})
              </option>
            ))}
          </select>
        </label>

        <label>
          <span>
            CFD component ID <SourceBadge source={settingSources.cfd_component_id} />
          </span>
          <input
            aria-label="CFD component ID"
            value={cfdIdDraft.cfd_component_id}
            onChange={(e) => setCfdIdDraft((old) => ({ ...old, cfd_component_id: e.target.value }))}
          />
        </label>

        <label>
          <span>
            CFD run ID <SourceBadge source={settingSources.cfd_run_id} />
          </span>
          <input
            aria-label="CFD run ID"
            value={cfdIdDraft.cfd_run_id}
            onChange={(e) => setCfdIdDraft((old) => ({ ...old, cfd_run_id: e.target.value }))}
          />
        </label>

        <label>
          <span>
            CFD summary ID <SourceBadge source={settingSources.cfd_summary_id} />
          </span>
          <input
            aria-label="CFD summary ID"
            value={cfdIdDraft.cfd_summary_id}
            onChange={(e) => setCfdIdDraft((old) => ({ ...old, cfd_summary_id: e.target.value }))}
          />
        </label>

        <button
          type="button"
          onClick={() =>
            setOption({
              cfd_component_id: cfdIdDraft.cfd_component_id.trim() || null,
              cfd_run_id: cfdIdDraft.cfd_run_id.trim() || null,
              cfd_summary_id: cfdIdDraft.cfd_summary_id.trim() || null,
            })
          }
        >
          Applica riferimenti CFD
        </button>
      </fieldset>

      <fieldset className="draft-fieldset" aria-label="Organism biology card pin">
        <legend>Organismo (φ e limite sforzo di taglio)</legend>
        <label>
          <span>
            Scheda modello biologico <SourceBadge source={settingSources.model} />
          </span>
          <select
            aria-label="Organism model card"
            data-testid="shear-model-card-select"
            value={unit.model?.card_id ?? ""}
            onChange={(e) => pinCard(e.target.value)}
          >
            <option value="">Automatica dal loop connesso (nessun pin esplicito)</option>
            {cards.map((card) => (
              <option key={card.id} value={card.id}>
                {card.name} ({card.revision})
              </option>
            ))}
          </select>
        </label>
        <button type="button" onClick={openLibrary}>
          Apri libreria Biologia (φ e limiti)
        </button>
      </fieldset>

      <fieldset className="draft-fieldset draft-inputs" aria-label="Shear parameters">
        <legend>Parametri geometrici e operativi</legend>
        {spec.params.map((param) => {
          const stored = unit.params?.[param.key];
          const units = registry.quantity_units[param.kind]?.display ?? [];
          return (
            <div key={param.key} style={{ marginBottom: "8px" }}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                <SourceBadge source={settingSources[param.key]} />
                {stored && OPTIONAL_UNSET_KEYS.has(param.key) && (
                  <button type="button" onClick={() => clearParam(param.key)} style={{ fontSize: "0.75rem" }}>
                    Ripristina fallback
                  </button>
                )}
              </div>
              <QuantityInput
                label={param.label}
                kind={param.kind}
                stored={stored}
                units={units}
                value={form[param.key]}
                onChange={(next) => setForm((old) => ({ ...old, [param.key]: next }))}
              />
            </div>
          );
        })}
        <button
          type="button"
          data-testid="shear-apply-params"
          disabled={!Object.values(form).some((entry) => entry.text.trim().length > 0)}
          onClick={applyParams}
        >
          Applica parametri
        </button>
      </fieldset>

      {steadyResult && (
        <div className="draft-hint" data-testid="shear-inspector-steady-summary">
          <strong>Ultimo risultato stazionario:</strong> {steadyResult.status} ·{" "}
          {steadyResult.shear_stress_pa != null ? `τ = ${steadyResult.shear_stress_pa.toPrecision(4)} Pa` : steadyResult.message}
        </div>
      )}
    </section>
  );
}
