import { useState } from "react";
import type { DraftObject, QuantityLimit } from "../../api/processDraft";
import NumericInput from "../ui/NumericInput";

const COMMON_QUANTITIES: Array<{ key: string; label: string; defaultUnit: string }> = [
  { key: "temperature", label: "Temperatura", defaultUnit: "degC" },
  { key: "pressure", label: "Pressione", defaultUnit: "Pa" },
  { key: "mass_flow", label: "Portata massica", defaultUnit: "kg/s" },
  { key: "vapor_fraction", label: "Frazione di vapore", defaultUnit: "1" },
  { key: "dissolved_oxygen", label: "O2 disciolto", defaultUnit: "kg/m^3" },
  { key: "ph", label: "pH", defaultUnit: "pH" },
  { key: "salinity", label: "Salinità", defaultUnit: "g/kg" },
  { key: "wall_shear_stress", label: "Sforzo di taglio a parete", defaultUnit: "Pa" },
];

type Props = {
  object: DraftObject;
  disabled?: boolean;
  onSaveLimit: (objectId: string, quantity: string, limit: Omit<QuantityLimit, "canonical_min" | "canonical_max" | "canonical_unit">) => Promise<void>;
  onDeleteLimit: (objectId: string, quantity: string) => Promise<void>;
};

export default function QuantityLimitsEditor({ object, disabled, onSaveLimit, onDeleteLimit }: Props) {
  const limits = object.limits ?? {};
  const entries = Object.entries(limits);
  const [quantity, setQuantity] = useState("temperature");
  const [customQuantity, setCustomQuantity] = useState("");
  const [minText, setMinText] = useState("");
  const [maxText, setMaxText] = useState("");
  const [unit, setUnit] = useState("degC");
  const [source, setSource] = useState("");
  const [conditions, setConditions] = useState("");
  const [inclusiveMin, setInclusiveMin] = useState(true);
  const [inclusiveMax, setInclusiveMax] = useState(true);
  const [basisRef, setBasisRef] = useState<QuantityLimit["basis_ref"]>(null);
  const [error, setError] = useState<string | null>(null);

  const selectedQuantity = quantity === "__custom__" ? customQuantity.trim() : quantity;

  const handleQuantityChange = (next: string) => {
    setQuantity(next);
    const preset = COMMON_QUANTITIES.find((item) => item.key === next);
    if (preset) setUnit(preset.defaultUnit);
  };

  const handleEditExisting = (qty: string, lim: QuantityLimit) => {
    const isPreset = COMMON_QUANTITIES.some((item) => item.key === qty);
    if (isPreset) {
      setQuantity(qty);
    } else {
      setQuantity("__custom__");
      setCustomQuantity(qty);
    }
    setMinText(lim.min != null ? String(lim.min) : "");
    setMaxText(lim.max != null ? String(lim.max) : "");
    setUnit(lim.unit);
    setSource(lim.source ?? "");
    setConditions(lim.conditions ?? "");
    setInclusiveMin(lim.inclusive_min ?? true);
    setInclusiveMax(lim.inclusive_max ?? true);
    setBasisRef(lim.basis_ref ?? null);
    setError(null);
  };

  const handleSave = async () => {
    setError(null);
    if (!selectedQuantity) {
      setError("Inserisci una chiave di grandezza.");
      return;
    }
    const minVal = minText.trim() === "" ? null : Number(minText);
    const maxVal = maxText.trim() === "" ? null : Number(maxText);
    if (minVal === null && maxVal === null) {
      setError("Indica almeno un estremo (min o max).");
      return;
    }
    if ((minVal !== null && !Number.isFinite(minVal)) || (maxVal !== null && !Number.isFinite(maxVal))) {
      setError("Gli estremi devono essere numeri finiti.");
      return;
    }
    try {
      await onSaveLimit(object.id, selectedQuantity, {
        min: minVal,
        max: maxVal,
        inclusive_min: inclusiveMin,
        inclusive_max: inclusiveMax,
        unit: unit.trim(),
        basis_ref: basisRef,
        source: source.trim() || null,
        conditions: conditions.trim(),
      });
      setMinText("");
      setMaxText("");
      setSource("");
      setConditions("");
      setInclusiveMin(true);
      setInclusiveMax(true);
      setBasisRef(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Impossibile salvare il limite");
    }
  };

  const handleDelete = async (qty: string) => {
    setError(null);
    try {
      await onDeleteLimit(object.id, qty);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Impossibile rimuovere il limite");
    }
  };

  return (
    <details className="inspector-section" data-testid="process-limits-section">
      <summary>Limiti ({entries.length})</summary>
      {entries.length === 0 ? (
        <p className="muted" style={{ fontSize: "0.85rem", margin: "6px 0" }}>
          Nessun limite configurato (vuoto per impostazione predefinita).
        </p>
      ) : (
        <ul style={{ listStyle: "none", padding: 0, margin: "6px 0", display: "grid", gap: 6 }}>
          {entries.map(([qty, lim]) => (
            <li
              key={qty}
              data-testid={`object-limit-${qty}`}
              style={{ border: "1px solid #d4d8df", borderRadius: 6, padding: "6px 8px", fontSize: "0.85rem" }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                <strong>{qty}</strong>
                <span>
                  {lim.min != null ? `min ${lim.min}` : ""}{lim.min != null && lim.max != null ? " / " : ""}
                  {lim.max != null ? `max ${lim.max}` : ""} {lim.unit}
                </span>
              </div>
              {(lim.source || lim.conditions) && (
                <div className="muted" style={{ fontSize: "0.78rem", marginTop: 2 }}>
                  {[lim.source, lim.conditions].filter(Boolean).join(" · ")}
                </div>
              )}
              <div style={{ display: "flex", gap: 6, marginTop: 4 }}>
                <button type="button" disabled={disabled} onClick={() => handleEditExisting(qty, lim)}>
                  Modifica
                </button>
                <button
                  type="button"
                  disabled={disabled}
                  onClick={() => void handleDelete(qty)}
                >
                  Rimuovi
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
      <div style={{ display: "grid", gap: 6, marginTop: 8 }}>
        <label style={{ fontSize: "0.82rem" }}>
          Grandezza
          <select value={quantity} onChange={(e) => handleQuantityChange(e.target.value)} disabled={disabled}>
            {COMMON_QUANTITIES.map((item) => (
              <option key={item.key} value={item.key}>{item.label}</option>
            ))}
            <option value="__custom__">Personalizzata…</option>
          </select>
        </label>
        {quantity === "__custom__" && (
          <input
            type="text"
            placeholder="Chiave grandezza personalizzata"
            value={customQuantity}
            onChange={(e) => setCustomQuantity(e.target.value)}
            disabled={disabled}
          />
        )}
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 4 }}>
          <NumericInput
            placeholder="Min"
            aria-label="Limite minimo"
            value={minText}
            onValueChange={(text) => setMinText(text)}
            disabled={disabled}
          />
          <NumericInput
            placeholder="Max"
            aria-label="Limite massimo"
            value={maxText}
            onValueChange={(text) => setMaxText(text)}
            disabled={disabled}
          />
          <input
            type="text"
            placeholder="Unità"
            aria-label="Unità limite"
            value={unit}
            onChange={(e) => setUnit(e.target.value)}
            disabled={disabled}
          />
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 4 }}>
          <label><input type="checkbox" checked={inclusiveMin} onChange={(e) => setInclusiveMin(e.target.checked)} disabled={disabled} /> Includi minimo</label>
          <label><input type="checkbox" checked={inclusiveMax} onChange={(e) => setInclusiveMax(e.target.checked)} disabled={disabled} /> Includi massimo</label>
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 4 }}>
          <input
            type="text"
            placeholder="Fonte (opzionale)"
            value={source}
            onChange={(e) => setSource(e.target.value)}
            disabled={disabled}
          />
          <input
            type="text"
            placeholder="Condizioni (opzionale)"
            value={conditions}
            onChange={(e) => setConditions(e.target.value)}
            disabled={disabled}
          />
        </div>
        {error && <div role="alert" style={{ color: "#b91c1c", fontSize: "0.82rem" }}>{error}</div>}
        <button type="button" disabled={disabled} onClick={() => void handleSave()}>
          Salva limite
        </button>
      </div>
    </details>
  );
}
