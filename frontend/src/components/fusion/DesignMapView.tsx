import { useEffect, useMemo, useState } from "react";

import {
  getDesignMap,
  getDesignMapPropagation,
  type CouplingEffect,
  type CouplingSource,
  type CouplingTargetKind,
  type DesignMapPropagationRead,
  type DesignMapRead,
  type DesignVariableRead,
  type DesignVariableState,
  type HorizonKind,
  type ProjectKnowledgeOperation,
} from "../../api/projectKnowledge";
import BlockerCoveragePanel from "./BlockerCoveragePanel";

type Props = Readonly<{
  workspaceId: string;
  readOnly?: boolean;
  busy?: boolean;
  reloadNonce?: number;
  draftOperations: ProjectKnowledgeOperation[];
  onStageOperations: (operations: ProjectKnowledgeOperation[]) => Promise<boolean>;
}>;

const HORIZON_OPTIONS: readonly HorizonKind[] = ["prototype", "pilot", "plant", "long_term"];
const VARIABLE_STATES: readonly DesignVariableState[] = ["open", "bounded", "decided"];
const COUPLING_EFFECTS: readonly CouplingEffect[] = ["increases", "decreases", "changes", "unknown"];
const COUPLING_SOURCES: readonly CouplingSource[] = [
  "user",
  "literature",
  "named_tool",
  "assistant_estimate",
];

function formatHorizon(horizon: HorizonKind | null | undefined): string {
  return horizon ?? "Orizzonte non impostato";
}

function formatVariableDomain(variable: DesignVariableRead): string {
  if (variable.options && variable.options.length > 0) {
    return `Opzioni: ${variable.options.join(", ")}`;
  }
  if (variable.value_min !== null || variable.value_max !== null) {
    const minLabel = variable.value_min !== null ? String(variable.value_min) : "-∞";
    const maxLabel = variable.value_max !== null ? String(variable.value_max) : "+∞";
    const unit = variable.unit ? ` ${variable.unit}` : "";
    return `Intervallo: [${minLabel}, ${maxLabel}]${unit}`;
  }
  return variable.unit ? `Unità: ${variable.unit}` : "Nessun intervallo imposto";
}

export default function DesignMapView({
  workspaceId,
  readOnly = false,
  busy = false,
  reloadNonce = 0,
  draftOperations,
  onStageOperations,
}: Props) {
  const [subView, setSubView] = useState<"variables" | "blockers">("variables");
  const [mapData, setMapData] = useState<DesignMapRead | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [selectedVariableId, setSelectedVariableId] = useState<string | null>(null);
  const [propagation, setPropagation] = useState<DesignMapPropagationRead | null>(null);
  const [propagationLoading, setPropagationLoading] = useState(false);

  // Nuova variabile form state
  const [varName, setVarName] = useState("");
  const [varUnit, setVarUnit] = useState("");
  const [varState, setVarState] = useState<DesignVariableState>("open");
  const [varMin, setVarMin] = useState("");
  const [varMax, setVarMax] = useState("");
  const [varOptions, setVarOptions] = useState("");
  const [varHorizon, setVarHorizon] = useState<"" | HorizonKind>("");
  const [varDecisionId, setVarDecisionId] = useState("");
  const [varNotes, setVarNotes] = useState("");

  // Nuovo legame form state
  const [couplingFromId, setCouplingFromId] = useState("");
  const [couplingToKind, setCouplingToKind] = useState<CouplingTargetKind>("requirement");
  const [couplingToId, setCouplingToId] = useState("");
  const [couplingEffect, setCouplingEffect] = useState<CouplingEffect>("increases");
  const [couplingExplanation, setCouplingExplanation] = useState("");
  const [couplingSource, setCouplingSource] = useState<CouplingSource>("user");
  const [couplingSourceRef, setCouplingSourceRef] = useState("");

  // Inline horizon edits for requirements and decisions
  const [reqHorizonDraft, setReqHorizonDraft] = useState<Record<string, "" | HorizonKind>>({});
  const [reqScopeDraft, setReqScopeDraft] = useState<Record<string, string>>({});
  const [decHorizonDraft, setDecHorizonDraft] = useState<Record<string, "" | HorizonKind>>({});
  const [decScopeDraft, setDecScopeDraft] = useState<Record<string, string>>({});

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    void getDesignMap(workspaceId)
      .then((data) => {
        if (!alive) return;
        setMapData(data);
        setSelectedVariableId((current) =>
          current && data.variables.some((v) => v.id === current) ? current : null
        );
      })
      .catch((cause: unknown) => {
        if (!alive) return;
        setError(cause instanceof Error ? cause.message : "Design map read failed");
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [workspaceId, reloadNonce]);

  useEffect(() => {
    if (!selectedVariableId) {
      setPropagation(null);
      return;
    }
    let alive = true;
    setPropagationLoading(true);
    void getDesignMapPropagation(workspaceId, selectedVariableId)
      .then((data) => {
        if (alive) setPropagation(data);
      })
      .catch((cause: unknown) => {
        if (alive) {
          setError(cause instanceof Error ? cause.message : "Propagation read failed");
          setPropagation(null);
        }
      })
      .finally(() => {
        if (alive) setPropagationLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [workspaceId, selectedVariableId, reloadNonce]);

  const draftVariables = useMemo(
    () =>
      draftOperations
        .filter(
          (op) =>
            op.owner_kind === "design_variable" &&
            op.operation_kind === "create" &&
            Boolean(op.provisional_ref)
        )
        .map((op) => ({
          id: String(op.provisional_ref),
          label: `${String(op.fields.name ?? op.provisional_ref)} (bozza)`,
        })),
    [draftOperations]
  );

  const draftRequirements = useMemo(
    () =>
      draftOperations
        .filter(
          (op) =>
            op.owner_kind === "requirement" &&
            op.operation_kind === "create" &&
            Boolean(op.provisional_ref)
        )
        .map((op) => ({
          id: String(op.provisional_ref),
          label: `${String(op.fields.statement ?? op.provisional_ref)} (bozza)`,
        })),
    [draftOperations]
  );

  const fromVariableChoices = useMemo(() => {
    const live = (mapData?.variables ?? []).map((v) => ({ id: v.id, label: v.name }));
    return [...live, ...draftVariables];
  }, [mapData?.variables, draftVariables]);

  const targetChoices = useMemo(() => {
    if (couplingToKind === "design_variable") {
      return fromVariableChoices;
    }
    if (couplingToKind === "requirement") {
      const live = (mapData?.requirements ?? []).map((r) => ({ id: r.id, label: r.statement }));
      return [...live, ...draftRequirements];
    }
    return [];
  }, [couplingToKind, fromVariableChoices, mapData?.requirements, draftRequirements]);

  useEffect(() => {
    if (!fromVariableChoices.some((c) => c.id === couplingFromId)) {
      setCouplingFromId(fromVariableChoices[0]?.id ?? "");
    }
  }, [fromVariableChoices, couplingFromId]);

  useEffect(() => {
    if (couplingToKind === "kpi") return;
    if (!targetChoices.some((c) => c.id === couplingToId)) {
      setCouplingToId(targetChoices[0]?.id ?? "");
    }
  }, [couplingToKind, targetChoices, couplingToId]);

  const variableNameById = useMemo(() => {
    const map = new Map<string, string>();
    for (const v of mapData?.variables ?? []) map.set(v.id, v.name);
    for (const v of draftVariables) map.set(v.id, v.label);
    return map;
  }, [mapData?.variables, draftVariables]);

  const requirementStatementById = useMemo(() => {
    const map = new Map<string, string>();
    for (const r of mapData?.requirements ?? []) map.set(r.id, r.statement);
    for (const r of draftRequirements) map.set(r.id, r.label);
    return map;
  }, [mapData?.requirements, draftRequirements]);

  const handleCreateVariable = async () => {
    if (!varName.trim()) return;
    const fields: Record<string, unknown> = {
      name: varName.trim(),
      state: varState,
    };
    if (varUnit.trim()) fields.unit = varUnit.trim();
    if (varMin.trim() !== "") fields.value_min = Number(varMin);
    if (varMax.trim() !== "") fields.value_max = Number(varMax);
    if (varOptions.trim()) {
      fields.options = varOptions
        .split(",")
        .map((item) => item.trim())
        .filter(Boolean);
    }
    if (varHorizon) fields.horizon = varHorizon;
    if (varState === "decided" && varDecisionId) fields.decision_id = varDecisionId;
    if (varNotes.trim()) fields.notes = varNotes.trim();

    const ok = await onStageOperations([
      {
        owner_kind: "design_variable",
        operation_kind: "create",
        fields,
      },
    ]);
    if (!ok) return;
    setVarName("");
    setVarUnit("");
    setVarMin("");
    setVarMax("");
    setVarOptions("");
    setVarNotes("");
  };

  const handleCreateCoupling = async () => {
    if (!couplingFromId || !couplingToId.trim() || !couplingExplanation.trim()) return;
    const fields: Record<string, unknown> = {
      from_id: couplingFromId,
      to_kind: couplingToKind,
      to_id: couplingToId.trim(),
      effect: couplingEffect,
      explanation: couplingExplanation.trim(),
      source: couplingSource,
    };
    if (couplingSourceRef.trim()) fields.source_ref = couplingSourceRef.trim();

    const ok = await onStageOperations([
      {
        owner_kind: "design_coupling",
        operation_kind: "create",
        fields,
      },
    ]);
    if (!ok) return;
    setCouplingExplanation("");
    setCouplingSourceRef("");
  };

  const handleUpdateRequirementHorizon = async (
    reqId: string,
    updatedAt: string,
    currentHorizon: HorizonKind | null,
    currentScopeNote: string | null
  ) => {
    const nextHorizon = reqHorizonDraft[reqId] !== undefined ? reqHorizonDraft[reqId] || null : currentHorizon;
    const nextScope =
      reqScopeDraft[reqId] !== undefined ? reqScopeDraft[reqId].trim() || null : currentScopeNote;
    await onStageOperations([
      {
        owner_kind: "requirement",
        operation_kind: "update",
        owner_id: reqId,
        expected_updated_at: updatedAt,
        fields: {
          horizon: nextHorizon,
          scope_note: nextScope,
        },
      },
    ]);
  };

  const handleUpdateDecisionHorizon = async (
    decId: string,
    updatedAt: string,
    currentHorizon: HorizonKind | null,
    currentScopeNote: string | null
  ) => {
    const nextHorizon = decHorizonDraft[decId] !== undefined ? decHorizonDraft[decId] || null : currentHorizon;
    const nextScope =
      decScopeDraft[decId] !== undefined ? decScopeDraft[decId].trim() || null : currentScopeNote;
    await onStageOperations([
      {
        owner_kind: "decision",
        operation_kind: "update",
        owner_id: decId,
        expected_updated_at: updatedAt,
        fields: {
          horizon: nextHorizon,
          scope_note: nextScope,
        },
      },
    ]);
  };

  if (loading && !mapData) {
    return <p role="status">Loading design map…</p>;
  }

  return (
    <section className="design-map-view" aria-label="Mappa di progetto">
      <div className="final-fusion__toolbar-line" role="tablist" aria-label="Vista mappa">
        <button
          type="button"
          role="tab"
          aria-selected={subView === "variables"}
          onClick={() => setSubView("variables")}
        >
          Mappa variabili
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={subView === "blockers"}
          onClick={() => setSubView("blockers")}
        >
          Copertura blocchi
        </button>
      </div>

      {subView === "blockers" ? (
        <BlockerCoveragePanel
          workspaceId={workspaceId}
          readOnly={readOnly}
          reloadNonce={reloadNonce}
        />
      ) : (
        <>
          {error && (
            <div className="final-fusion__source-empty" role="alert">
              <strong>Design map error</strong>
              <span>{error}</span>
            </div>
          )}

      <section className="final-fusion__source-list" aria-label="Variabili di progetto">
        <div className="final-fusion__toolbar-line">
          <strong>Variabili di progetto</strong>
          <em>{mapData?.variables.length ?? 0} attive</em>
        </div>
        {!mapData?.variables.length ? (
          <p>Nessuna variabile di progetto ancora registrata.</p>
        ) : (
          <ul className="basis-change-list">
            {mapData.variables.map((variable) => {
              const selected = selectedVariableId === variable.id;
              return (
                <li
                  key={variable.id}
                  data-variable-id={variable.id}
                  data-selected={selected ? "true" : undefined}
                >
                  <div className="final-fusion__toolbar-line">
                    <button
                      type="button"
                      className="secondary-button"
                      aria-pressed={selected}
                      onClick={() => setSelectedVariableId(selected ? null : variable.id)}
                    >
                      {variable.name} ({variable.state})
                    </button>
                    {!readOnly && (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() =>
                          void onStageOperations([
                            {
                              owner_kind: "design_variable",
                              operation_kind: "retire",
                              owner_id: variable.id,
                              expected_updated_at: variable.updated_at,
                              fields: {},
                            },
                          ])
                        }
                      >
                        Ritira variabile
                      </button>
                    )}
                  </div>
                  <div className="final-fusion__facts">
                    <span>{formatVariableDomain(variable)}</span>
                    <span> · Orizzonte: {formatHorizon(variable.horizon)}</span>
                    {variable.notes && <span> · {variable.notes}</span>}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      {selectedVariableId && (
        <section className="final-fusion__source-list" aria-label="Propagazione variabile">
          <div className="final-fusion__toolbar-line">
            <strong>
              Propagazione da {variableNameById.get(selectedVariableId) ?? selectedVariableId}
            </strong>
            <em>{propagationLoading ? "Calcolo…" : `${propagation?.reached.length ?? 0} raggiunti`}</em>
          </div>
          {propagation && !propagationLoading && (
            <>
              {propagation.reached.length === 0 ? (
                <p>Nessun vincolo, KPI o variabile raggiunto da questa variabile.</p>
              ) : (
                <ul className="basis-change-list">
                  {propagation.reached.map((node) => (
                    <li
                      key={`${node.kind}:${node.id}`}
                      data-reached-kind={node.kind}
                      data-reached-id={node.id}
                    >
                      <div>
                        <strong>{node.label}</strong> ({node.kind}) · Profondità {node.depth}
                        {node.kpi_not_in_preferences && (
                          <span className="unvalidated-value-marker"> · kpi_not_in_preferences</span>
                        )}
                      </div>
                      <div className="final-fusion__facts">
                        Percorso:{" "}
                        {node.path
                          .map((hop) => `${hop.from_name} --[${hop.effect}]--> ${hop.to_label}`)
                          .join(" | ")}
                      </div>
                      {node.reaching_couplings.length > 0 && (
                        <div className="final-fusion__facts">
                          Legami entranti:{" "}
                          {node.reaching_couplings
                            .map((hop) => `${hop.from_name} --[${hop.effect}]--> ${hop.to_label} (${hop.explanation})`)
                            .join("; ")}
                        </div>
                      )}
                      {node.requirement && (
                        <div className="final-fusion__facts">
                          <span>Tipo: {node.requirement.basis_kind}</span>
                          <span> · Orizzonte: {formatHorizon(node.requirement.horizon)}</span>
                          {node.requirement.rationale && <span> · Motivo: {node.requirement.rationale}</span>}
                          {node.requirement.scope_note && <span> · Ambito: {node.requirement.scope_note}</span>}
                        </div>
                      )}
                    </li>
                  ))}
                </ul>
              )}
              {propagation.linked_decisions.length > 0 && (
                <div className="final-fusion__facts" aria-label="Decisioni collegate">
                  <strong>Decisioni collegate:</strong>{" "}
                  {propagation.linked_decisions
                    .map((d) => `${d.title} (${formatHorizon(d.horizon)})`)
                    .join("; ")}
                </div>
              )}
            </>
          )}
        </section>
      )}

      <section className="final-fusion__source-list" aria-label="Vincoli e decisioni con orizzonte">
        <div className="final-fusion__toolbar-line">
          <strong>Vincoli &amp; requisiti</strong>
          <em>{mapData?.requirements.length ?? 0}</em>
        </div>
        <ul className="basis-change-list">
          {(mapData?.requirements ?? []).map((req) => {
            const horizonVal = reqHorizonDraft[req.id] ?? req.horizon ?? "";
            const scopeVal = reqScopeDraft[req.id] ?? req.scope_note ?? "";
            return (
              <li key={req.id} data-map-requirement-id={req.id}>
                <div>
                  <strong>{req.statement}</strong> <em>({req.basis_kind})</em>
                </div>
                <div className="final-fusion__facts">
                  <span>Orizzonte: {formatHorizon(req.horizon)}</span>
                  {req.rationale && <span> · Motivo: {req.rationale}</span>}
                  {req.scope_note && <span> · Ambito: {req.scope_note}</span>}
                </div>
                {!readOnly && (
                  <div className="final-fusion__toolbar-line">
                    <select
                      aria-label={`Orizzonte requisito ${req.statement}`}
                      value={horizonVal}
                      onChange={(e) =>
                        setReqHorizonDraft((curr) => ({
                          ...curr,
                          [req.id]: e.target.value as "" | HorizonKind,
                        }))
                      }
                    >
                      <option value="">Orizzonte non impostato</option>
                      {HORIZON_OPTIONS.map((h) => (
                        <option key={h} value={h}>
                          {h}
                        </option>
                      ))}
                    </select>
                    <input
                      aria-label={`Nota ambito requisito ${req.statement}`}
                      value={scopeVal}
                      placeholder="Nota ambito (max 500 caratteri)"
                      onChange={(e) =>
                        setReqScopeDraft((curr) => ({ ...curr, [req.id]: e.target.value }))
                      }
                    />
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() =>
                        void handleUpdateRequirementHorizon(
                          req.id,
                          req.updated_at,
                          req.horizon,
                          req.scope_note
                        )
                      }
                    >
                      Aggiorna orizzonte
                    </button>
                  </div>
                )}
              </li>
            );
          })}
        </ul>

        {(mapData?.decisions.length ?? 0) > 0 && (
          <>
            <div className="final-fusion__toolbar-line">
              <strong>Decisioni</strong>
              <em>{mapData?.decisions.length ?? 0}</em>
            </div>
            <ul className="basis-change-list">
              {(mapData?.decisions ?? []).map((dec) => {
                const horizonVal = decHorizonDraft[dec.id] ?? dec.horizon ?? "";
                const scopeVal = decScopeDraft[dec.id] ?? dec.scope_note ?? "";
                return (
                  <li key={dec.id} data-map-decision-id={dec.id}>
                    <div>
                      <strong>{dec.title}</strong>: {dec.decision_text}
                    </div>
                    <div className="final-fusion__facts">
                      <span>Orizzonte: {formatHorizon(dec.horizon)}</span>
                      {dec.rationale && <span> · Motivo: {dec.rationale}</span>}
                      {dec.scope_note && <span> · Ambito: {dec.scope_note}</span>}
                    </div>
                    {!readOnly && (
                      <div className="final-fusion__toolbar-line">
                        <select
                          aria-label={`Orizzonte decisione ${dec.title}`}
                          value={horizonVal}
                          onChange={(e) =>
                            setDecHorizonDraft((curr) => ({
                              ...curr,
                              [dec.id]: e.target.value as "" | HorizonKind,
                            }))
                          }
                        >
                          <option value="">Orizzonte non impostato</option>
                          {HORIZON_OPTIONS.map((h) => (
                            <option key={h} value={h}>
                              {h}
                            </option>
                          ))}
                        </select>
                        <input
                          aria-label={`Nota ambito decisione ${dec.title}`}
                          value={scopeVal}
                          placeholder="Nota ambito"
                          onChange={(e) =>
                            setDecScopeDraft((curr) => ({ ...curr, [dec.id]: e.target.value }))
                          }
                        />
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() =>
                            void handleUpdateDecisionHorizon(
                              dec.id,
                              dec.updated_at,
                              dec.horizon,
                              dec.scope_note
                            )
                          }
                        >
                          Aggiorna orizzonte
                        </button>
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          </>
        )}
      </section>

      <section className="final-fusion__source-list" aria-label="Legami attivi">
        <div className="final-fusion__toolbar-line">
          <strong>Legami attivi</strong>
          <em>{mapData?.couplings.length ?? 0}</em>
        </div>
        {(mapData?.couplings.length ?? 0) > 0 && (
          <ul className="basis-change-list">
            {(mapData?.couplings ?? []).map((c) => {
              const fromLabel = variableNameById.get(c.from_id) ?? c.from_id;
              const toLabel =
                c.to_kind === "design_variable"
                  ? variableNameById.get(c.to_id) ?? c.to_id
                  : c.to_kind === "requirement"
                    ? requirementStatementById.get(c.to_id) ?? c.to_id
                    : c.to_id;
              return (
                <li key={c.id} data-coupling-id={c.id}>
                  <div>
                    <strong>{fromLabel}</strong> --[{c.effect}]--&gt; <strong>{toLabel}</strong> ({c.to_kind})
                  </div>
                  <div className="final-fusion__facts">
                    {c.explanation} · fonte: {c.source}
                    {c.source_ref ? ` (${c.source_ref})` : ""}
                  </div>
                  {!readOnly && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() =>
                        void onStageOperations([
                          {
                            owner_kind: "design_coupling",
                            operation_kind: "retire",
                            owner_id: c.id,
                            expected_updated_at: c.updated_at,
                            fields: {},
                          },
                        ])
                      }
                    >
                      Ritira legame
                    </button>
                  )}
                </li>
              );
            })}
          </ul>
        )}
        {(mapData?.dangling_couplings.length ?? 0) > 0 && (
          <div className="final-fusion__facts" aria-label="Legami pendenti">
            <strong>Legami pendenti (dangling):</strong>{" "}
            {(mapData?.dangling_couplings ?? [])
              .map((c) => `${c.id} (${c.dangling_reasons.join(", ")})`)
              .join("; ")}
          </div>
        )}
      </section>

      {!readOnly && (
        <>
          <section className="final-fusion__source-list" aria-label="Nuova variabile">
            <div className="final-fusion__toolbar-line">
              <strong>Nuova variabile</strong>
            </div>
            <div className="final-fusion__toolbar-line" style={{ flexWrap: "wrap", gap: "8px", justifyContent: "flex-start" }}>
              <label>
                Nome variabile
                <input
                  aria-label="Nome variabile"
                  value={varName}
                  onChange={(e) => setVarName(e.target.value)}
                  placeholder="es. Diametro tubo"
                />
              </label>
              <label>
                Unità
                <input
                  aria-label="Unità variabile"
                  value={varUnit}
                  onChange={(e) => setVarUnit(e.target.value)}
                  placeholder="mm"
                />
              </label>
              <label>
                Stato
                <select
                  aria-label="Stato variabile"
                  value={varState}
                  onChange={(e) => setVarState(e.target.value as DesignVariableState)}
                >
                  {VARIABLE_STATES.map((s) => (
                    <option key={s} value={s}>
                      {s}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Orizzonte
                <select
                  aria-label="Orizzonte variabile"
                  value={varHorizon}
                  onChange={(e) => setVarHorizon(e.target.value as "" | HorizonKind)}
                >
                  <option value="">Orizzonte non impostato</option>
                  {HORIZON_OPTIONS.map((h) => (
                    <option key={h} value={h}>
                      {h}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <div className="final-fusion__toolbar-line" style={{ flexWrap: "wrap", gap: "8px", justifyContent: "flex-start" }}>
              <label>
                Min
                <input
                  aria-label="Valore minimo"
                  value={varMin}
                  onChange={(e) => setVarMin(e.target.value)}
                  placeholder="min"
                />
              </label>
              <label>
                Max
                <input
                  aria-label="Valore massimo"
                  value={varMax}
                  onChange={(e) => setVarMax(e.target.value)}
                  placeholder="max"
                />
              </label>
              <label>
                Opzioni
                <input
                  aria-label="Opzioni variabile"
                  value={varOptions}
                  onChange={(e) => setVarOptions(e.target.value)}
                  placeholder="a, b, c"
                />
              </label>
              {varState === "decided" && (
                <label>
                  Decisione
                  <select
                    aria-label="Decisione collegata"
                    value={varDecisionId}
                    onChange={(e) => setVarDecisionId(e.target.value)}
                  >
                    <option value="">Seleziona decisione</option>
                    {(mapData?.decisions ?? []).map((d) => (
                      <option key={d.id} value={d.id}>
                        {d.title}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              <label>
                Note
                <input
                  aria-label="Note variabile"
                  value={varNotes}
                  onChange={(e) => setVarNotes(e.target.value)}
                  placeholder="Note opzionali"
                />
              </label>
              <button
                type="button"
                disabled={busy || !varName.trim()}
                onClick={() => void handleCreateVariable()}
              >
                Aggiungi variabile
              </button>
            </div>
          </section>

          <section className="final-fusion__source-list" aria-label="Nuovo legame">
            <div className="final-fusion__toolbar-line">
              <strong>Nuovo legame</strong>
            </div>
            <div className="final-fusion__toolbar-line" style={{ flexWrap: "wrap", gap: "8px", justifyContent: "flex-start" }}>
              <label>
                Da variabile
                <select
                  aria-label="Da variabile"
                  value={couplingFromId}
                  onChange={(e) => setCouplingFromId(e.target.value)}
                >
                  <option value="">Seleziona variabile</option>
                  {fromVariableChoices.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.label}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Tipo destinazione
                <select
                  aria-label="Tipo destinazione"
                  value={couplingToKind}
                  onChange={(e) => {
                    const next = e.target.value as CouplingTargetKind;
                    setCouplingToKind(next);
                    if (next === "kpi") setCouplingToId("");
                  }}
                >
                  <option value="requirement">requirement</option>
                  <option value="design_variable">design_variable</option>
                  <option value="kpi">kpi</option>
                </select>
              </label>
              <label>
                Destinazione
                {couplingToKind === "kpi" ? (
                  <input
                    aria-label="Destinazione legame"
                    value={couplingToId}
                    onChange={(e) => setCouplingToId(e.target.value)}
                    placeholder="Nome KPI"
                  />
                ) : (
                  <select
                    aria-label="Destinazione legame"
                    value={couplingToId}
                    onChange={(e) => setCouplingToId(e.target.value)}
                  >
                    <option value="">Seleziona destinazione</option>
                    {targetChoices.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.label}
                      </option>
                    ))}
                  </select>
                )}
              </label>
              <label>
                Effetto
                <select
                  aria-label="Effetto legame"
                  value={couplingEffect}
                  onChange={(e) => setCouplingEffect(e.target.value as CouplingEffect)}
                >
                  {COUPLING_EFFECTS.map((ef) => (
                    <option key={ef} value={ef}>
                      {ef}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <div className="final-fusion__toolbar-line" style={{ flexWrap: "wrap", gap: "8px", justifyContent: "flex-start" }}>
              <label>
                Spiegazione
                <input
                  aria-label="Spiegazione legame"
                  value={couplingExplanation}
                  onChange={(e) => setCouplingExplanation(e.target.value)}
                  placeholder="Perché questo legame esiste"
                />
              </label>
              <label>
                Fonte
                <select
                  aria-label="Fonte legame"
                  value={couplingSource}
                  onChange={(e) => setCouplingSource(e.target.value as CouplingSource)}
                >
                  {COUPLING_SOURCES.map((src) => (
                    <option key={src} value={src}>
                      {src}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Riferimento fonte
                <input
                  aria-label="Riferimento fonte"
                  value={couplingSourceRef}
                  onChange={(e) => setCouplingSourceRef(e.target.value)}
                  placeholder="opzionale"
                />
              </label>
              <button
                type="button"
                disabled={busy || !couplingFromId || !couplingToId.trim() || !couplingExplanation.trim()}
                onClick={() => void handleCreateCoupling()}
              >
                Aggiungi legame
              </button>
            </div>
          </section>
        </>
      )}
        </>
      )}
    </section>
  );
}
