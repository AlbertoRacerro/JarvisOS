import { useEffect, useMemo, useRef, useState } from "react";
import { listenForJarvisChange } from "../app/workspaceActionSurface";
import { designTarget } from "../app/designTargets";
import {
  createWorkspaceMaterial,
  deleteWorkspaceMaterial,
  getWorkspaceMaterials,
  seedWorkspaceMaterials,
  undoWorkspaceMaterials,
  updateWorkspaceMaterial,
  type CanonicalPropertyDef,
  type MaterialCard,
  type MaterialCategory,
  type MaterialFamily,
  type MaterialPropertyEntry,
  type WorkspaceMaterialsResponse,
} from "../api/materials";

const CATEGORY_ORDER: readonly MaterialCategory[] = ["mechanical", "optical", "permeability", "cost", "custom"];
const CATEGORY_LABEL: Record<MaterialCategory, string> = {
  mechanical: "Mechanical",
  optical: "Optical",
  permeability: "Permeability",
  cost: "Cost",
  custom: "Custom",
};
const FAMILY_OPTIONS: readonly MaterialFamily[] = ["polymer", "glass", "metal", "composite", "other"];

type PropertyFormState = {
  key: string;
  category: MaterialCategory;
  label: string;
  value: string;
  unit: string;
  source: string;
  conditions: string;
};

const EMPTY_PROP_FORM: PropertyFormState = {
  key: "",
  category: "custom",
  label: "",
  value: "",
  unit: "",
  source: "",
  conditions: "",
};

/** Three thousand million pascal is read as 3 GPa; what is stored stays as it is. */
function readable(value: number | string | null, unit: string | null | undefined): { value: string; unit: string } {
  if (typeof value === "number" && unit === "Pa") for (const [size, name] of [[1e9, "GPa"], [1e6, "MPa"], [1e3, "kPa"]] as const)
    if (Math.abs(value) >= size) return { value: String(Number((value / size).toPrecision(6))), unit: name };
  return { value: String(value), unit: unit === "1" ? "—" : unit ?? "—" };
}

export default function DesignMaterialsPanel({ workspaceId }: { workspaceId: string }) {
  const [data, setData] = useState<WorkspaceMaterialsResponse | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const [newName, setNewName] = useState("");
  const [newFamily, setNewFamily] = useState<MaterialFamily>("polymer");
  const [newNotes, setNewNotes] = useState("");

  const [propForm, setPropForm] = useState<PropertyFormState>(EMPTY_PROP_FORM);

  const load = async (preferId?: string | null) => {
    setLoading(true);
    setError(null);
    try {
      const res = await getWorkspaceMaterials(workspaceId);
      setData(res);
      setSelectedId((prev) => {
        const candidate = preferId ?? prev;
        if (candidate && res.materials.some((m) => m.material_id === candidate)) return candidate;
        return res.materials[0]?.material_id ?? null;
      });
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load materials library.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load(null);
  }, [workspaceId]);
  // Jarvis changed a card: read them again and open the one it wrote.
  const readAgain = useRef<() => Promise<void>>(async () => {});
  readAgain.current = async () => {
    try {
      const res = await getWorkspaceMaterials(workspaceId);
      const old = new Map((data?.materials ?? []).map((card) => [card.material_id, JSON.stringify(card)]));
      const written = res.materials.find((card) => old.get(card.material_id) !== JSON.stringify(card));
      setData(res);
      // A value being typed belongs to the card it was started on.
      const typing = JSON.stringify(propForm) !== JSON.stringify(EMPTY_PROP_FORM) || newName !== "" || newNotes !== "";
      if (written && !typing) setSelectedId(written.material_id);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load materials library.");
    }
  };
  useEffect(() => listenForJarvisChange(() => void readAgain.current()), []);

  const selectedCard: MaterialCard | null = useMemo(
    () => data?.materials.find((m) => m.material_id === selectedId) ?? null,
    [data, selectedId],
  );

  const missingLabel = data?.missing_label ?? "manca il dato";
  const activeUndoToken = data?.undo_token ?? null;

  const handleCreateMaterial = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!newName.trim()) {
      setError("Material name is required.");
      return;
    }
    setBusy(true);
    setError(null);
    setStatusMessage(null);
    try {
      const created = await createWorkspaceMaterial(workspaceId, {
        name: newName.trim(),
        family: newFamily,
        notes: newNotes.trim(),
        properties: [],
      });
      setNewName("");
      setNewNotes("");
      await load(created.material_id);
      setStatusMessage(`Material '${created.name}' added.`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not create material.");
    } finally {
      setBusy(false);
    }
  };

  const handleSaveProperty = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!selectedCard) return;
    const key = propForm.key.trim();
    const rawValue = propForm.value.trim();
    if (!key || !rawValue) {
      setError("Property key and value are required.");
      return;
    }
    const numeric = Number(rawValue);
    const parsedValue: number | string = Number.isFinite(numeric) && rawValue !== "" ? numeric : rawValue;
    setBusy(true);
    setError(null);
    setStatusMessage(null);
    try {
      const updated = await updateWorkspaceMaterial(workspaceId, selectedCard.material_id, {
        upsert_properties: [
          {
            key,
            category: propForm.category,
            label: propForm.label.trim() || key,
            value: parsedValue,
            unit: propForm.unit.trim() || null,
            source: propForm.source.trim(),
            conditions: propForm.conditions.trim(),
          },
        ],
      });
      setPropForm(EMPTY_PROP_FORM);
      await load(updated.material_id);
      setStatusMessage(`Saved property '${key}' on ${updated.name}.`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not save property.");
    } finally {
      setBusy(false);
    }
  };

  const handleUndo = async () => {
    if (!activeUndoToken) return;
    setBusy(true);
    setError(null);
    setStatusMessage(null);
    try {
      const restored = await undoWorkspaceMaterials(workspaceId, activeUndoToken);
      setData(restored);
      setSelectedId((prev) =>
        prev && restored.materials.some((m) => m.material_id === prev)
          ? prev
          : (restored.materials[0]?.material_id ?? null),
      );
      setStatusMessage("Reverted last assistant materials edit.");
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : "Could not undo materials edit.";
      await load(selectedId);
      setError(message);
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteMaterial = async (materialId: string) => {
    setBusy(true);
    setError(null);
    setStatusMessage(null);
    try {
      const res = await deleteWorkspaceMaterial(workspaceId, materialId);
      setData(res);
      setSelectedId(res.materials[0]?.material_id ?? null);
      setStatusMessage("Material deleted.");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not delete material.");
    } finally {
      setBusy(false);
    }
  };

  const handleSeedDefaults = async () => {
    setBusy(true);
    setError(null);
    setStatusMessage(null);
    try {
      const res = await seedWorkspaceMaterials(workspaceId);
      setData(res);
      setStatusMessage("Default materials synced.");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not seed default materials.");
    } finally {
      setBusy(false);
    }
  };

  const startEditCanonical = (def: CanonicalPropertyDef, existing?: MaterialPropertyEntry) => {
    setPropForm({
      key: def.key,
      category: def.category,
      label: existing?.label ?? def.label,
      value: existing?.value !== undefined && existing?.value !== null ? String(existing.value) : "",
      unit: existing?.unit ?? def.default_unit ?? "",
      source: existing?.source ?? "",
      conditions: existing?.conditions ?? "",
    });
  };

  const startEditEntry = (entry: MaterialPropertyEntry) => {
    setPropForm({
      key: entry.key,
      category: entry.category,
      label: entry.label,
      value: entry.value !== undefined && entry.value !== null ? String(entry.value) : "",
      unit: entry.unit ?? "",
      source: entry.source,
      conditions: entry.conditions,
    });
  };

  const canonicalByCategory = useMemo(() => {
    const map = new Map<MaterialCategory, CanonicalPropertyDef[]>();
    for (const cat of CATEGORY_ORDER) map.set(cat, []);
    for (const def of data?.canonical_properties ?? []) {
      map.get(def.category)?.push(def);
    }
    return map;
  }, [data]);

  const customPropsForSelected = useMemo(() => {
    if (!selectedCard || !data) return [];
    const canonicalKeys = new Set(data.canonical_properties.map((d) => d.key));
    return Object.values(selectedCard.properties).filter((entry) => !canonicalKeys.has(entry.key));
  }, [selectedCard, data]);

  return (
    <section
      className="design-project__panel design-project__main"
      aria-label="Materials"
      {...designTarget("design.panel.materials")}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.75rem", flexWrap: "wrap" }}>
        <h2>Materials</h2>
        <div style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
          {activeUndoToken ? (
            <button type="button" onClick={() => void handleUndo()} disabled={busy}>
              Undo assistant edit
            </button>
          ) : null}
          <button type="button" onClick={() => void handleSeedDefaults()} disabled={busy}>
            Sync defaults
          </button>
        </div>
      </div>

      {error ? <p role="alert">{error}</p> : null}
      {statusMessage ? <p role="status">{statusMessage}</p> : null}
      {loading ? <p>Loading materials library…</p> : null}

      {!loading && data ? (
        <div style={{ display: "grid", gridTemplateColumns: "minmax(220px, 280px) 1fr", gap: "1rem", alignItems: "start" }}>
          <div>
            <h3>Material cards ({data.materials.length})</h3>
            <ul style={{ listStyle: "none", padding: 0, margin: "0 0 1rem 0", display: "grid", gap: "0.35rem" }}>
              {data.materials.map((card) => {
                const active = card.material_id === selectedCard?.material_id;
                return (
                  <li key={card.material_id}>
                    <button
                      type="button"
                      aria-pressed={active}
                      onClick={() => setSelectedId(card.material_id)}
                      style={{
                        width: "100%",
                        textAlign: "left",
                        padding: "0.45rem 0.6rem",
                        fontWeight: active ? 700 : 400,
                      }}
                    >
                      <span>{card.name}</span>
                      <small style={{ display: "block", opacity: 0.75 }}>
                        {card.family}
                        {card.provenance_badge ? ` · ${card.provenance_badge}` : ""}
                      </small>
                    </button>
                  </li>
                );
              })}
            </ul>

            <form onSubmit={(e) => void handleCreateMaterial(e)} aria-label="Add material" style={{ display: "grid", gap: "0.4rem" }}>
              <h4>Add material</h4>
              <label>
                <span>Name</span>
                <input
                  type="text"
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  placeholder="e.g. PMMA"
                  disabled={busy}
                />
              </label>
              <label>
                <span>Family</span>
                <select value={newFamily} onChange={(e) => setNewFamily(e.target.value as MaterialFamily)} disabled={busy}>
                  {FAMILY_OPTIONS.map((fam) => (
                    <option key={fam} value={fam}>{fam}</option>
                  ))}
                </select>
              </label>
              <label>
                <span>Notes</span>
                <input
                  type="text"
                  value={newNotes}
                  onChange={(e) => setNewNotes(e.target.value)}
                  placeholder="Optional notes"
                  disabled={busy}
                />
              </label>
              <button type="submit" disabled={busy}>Add material</button>
            </form>
          </div>

          <div>
            {selectedCard ? (
              <div>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", gap: "0.5rem", flexWrap: "wrap" }}>
                  <div>
                    <h3>{selectedCard.name}</h3>
                    <p style={{ margin: "0.15rem 0", opacity: 0.85 }}>
                      Family: <strong>{selectedCard.family}</strong>
                      {selectedCard.provenance_badge ? (
                        <span style={{ marginLeft: "0.5rem", padding: "0.1rem 0.45rem", border: "1px solid currentColor", borderRadius: "4px" }}>
                          {selectedCard.provenance_badge}
                        </span>
                      ) : null}
                    </p>
                    {selectedCard.notes ? <p style={{ margin: "0.25rem 0" }}>{selectedCard.notes}</p> : null}
                  </div>
                  <button type="button" onClick={() => void handleDeleteMaterial(selectedCard.material_id)} disabled={busy}>
                    Delete card
                  </button>
                </div>

                {CATEGORY_ORDER.map((category) => {
                  const canonicalList = canonicalByCategory.get(category) ?? [];
                  const extraList = customPropsForSelected.filter((entry) => entry.category === category);
                  if (canonicalList.length === 0 && extraList.length === 0) return null;
                  return (
                    <div key={category} style={{ marginTop: "0.85rem" }}>
                      <h4>{CATEGORY_LABEL[category]}</h4>
                      <table style={{ width: "100%", borderCollapse: "collapse" }}>
                        <thead>
                          <tr>
                            <th align="left">Property</th>
                            <th align="left">Value</th>
                            <th align="left">Unit</th>
                            <th align="left">Source &amp; author</th>
                            <th align="left">Action</th>
                          </tr>
                        </thead>
                        <tbody>
                          {canonicalList.map((def) => {
                            const entry = selectedCard.properties[def.key];
                            return (
                              <tr key={def.key}>
                                <td>{def.label}</td>
                                <td>{entry && entry.value !== null ? readable(entry.value, entry.unit).value : missingLabel}</td>
                                <td>{readable(entry?.value ?? null, entry?.unit ?? def.default_unit).unit}</td>
                                <td>
                                  {entry
                                    ? `${entry.source || "manual entry"} (${entry.filled_by})`
                                    : missingLabel}
                                </td>
                                <td>
                                  <button type="button" onClick={() => startEditCanonical(def, entry)} disabled={busy}>
                                    {entry ? "Edit" : "Fill"}
                                  </button>
                                </td>
                              </tr>
                            );
                          })}
                          {extraList.map((entry) => (
                            <tr key={entry.key}>
                              <td>{entry.label} <small>({entry.key})</small></td>
                              <td>{entry.value !== null ? String(entry.value) : missingLabel}</td>
                              <td>{entry.unit ?? "—"}</td>
                              <td>{entry.source || "manual entry"} ({entry.filled_by})</td>
                              <td>
                                <button type="button" onClick={() => startEditEntry(entry)} disabled={busy}>
                                  Edit
                                </button>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  );
                })}

                <form
                  onSubmit={(e) => void handleSaveProperty(e)}
                  aria-label="Edit or add property"
                  style={{ marginTop: "1rem", display: "grid", gap: "0.45rem", maxWidth: "560px" }}
                >
                  <h4>Edit or add property</h4>
                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "0.45rem" }}>
                    <label>
                      <span>Property key</span>
                      <input
                        type="text"
                        value={propForm.key}
                        onChange={(e) => setPropForm((p) => ({ ...p, key: e.target.value }))}
                        placeholder="e.g. thermal_conductivity"
                        disabled={busy}
                      />
                    </label>
                    <label>
                      <span>Category</span>
                      <select
                        value={propForm.category}
                        onChange={(e) => setPropForm((p) => ({ ...p, category: e.target.value as MaterialCategory }))}
                        disabled={busy}
                      >
                        {CATEGORY_ORDER.map((cat) => (
                          <option key={cat} value={cat}>{CATEGORY_LABEL[cat]}</option>
                        ))}
                      </select>
                    </label>
                  </div>
                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: "0.45rem" }}>
                    <label>
                      <span>Label</span>
                      <input
                        type="text"
                        value={propForm.label}
                        onChange={(e) => setPropForm((p) => ({ ...p, label: e.target.value }))}
                        placeholder="Display label"
                        disabled={busy}
                      />
                    </label>
                    <label>
                      <span>Value</span>
                      <input
                        type="text"
                        value={propForm.value}
                        onChange={(e) => setPropForm((p) => ({ ...p, value: e.target.value }))}
                        placeholder="Numeric or text"
                        disabled={busy}
                      />
                    </label>
                    <label>
                      <span>Unit</span>
                      <input
                        type="text"
                        value={propForm.unit}
                        onChange={(e) => setPropForm((p) => ({ ...p, unit: e.target.value }))}
                        placeholder="e.g. W/(m*K)"
                        disabled={busy}
                      />
                    </label>
                  </div>
                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "0.45rem" }}>
                    <label>
                      <span>Source</span>
                      <input
                        type="text"
                        value={propForm.source}
                        onChange={(e) => setPropForm((p) => ({ ...p, source: e.target.value }))}
                        placeholder="Textbook, standard, or datasheet"
                        disabled={busy}
                      />
                    </label>
                    <label>
                      <span>Conditions</span>
                      <input
                        type="text"
                        value={propForm.conditions}
                        onChange={(e) => setPropForm((p) => ({ ...p, conditions: e.target.value }))}
                        placeholder="e.g. 23 C"
                        disabled={busy}
                      />
                    </label>
                  </div>
                  <div>
                    <button type="submit" disabled={busy}>Save property</button>
                  </div>
                </form>
              </div>
            ) : (
              <p>Select a material card to inspect its properties.</p>
            )}
          </div>
        </div>
      ) : null}
    </section>
  );
}
