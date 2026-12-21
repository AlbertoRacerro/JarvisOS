import { useCallback, useEffect, useState, type FormEvent } from "react";
import { listSimulationRuns, type SimulationRun } from "../../api/client";
import { getWorkspaceMaterials, type MaterialCard } from "../../api/materials";
import NumericInput from "../ui/NumericInput";
import {
  runStructuralScreening,
  type FormulaProvenance,
  type PressureEndCondition,
  type StructuralScreeningInput,
  type StructuralScreeningResult,
  type SubCheckVerdict,
  type SupportCondition,
  type ValidityGate,
} from "../../api/structuralScreening";

export interface StructuralScreeningSectionProps {
  workspaceId: string;
}

const REQUIRED_MAT_KEYS = [
  "youngs_modulus",
  "poisson_ratio",
  "density",
  "yield_strength",
] as const;

function formatSi(value: number | null | undefined, unit: string, digits = 4): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "not evaluated";
  const abs = Math.abs(value);
  if (abs !== 0 && (abs >= 1e5 || abs < 1e-3)) {
    return `${value.toExponential(3)} ${unit}`.trim();
  }
  return `${value.toFixed(digits)} ${unit}`.trim();
}

function VerdictBadge({ status }: Readonly<{ status: SubCheckVerdict }>) {
  return (
    <span className={`check-badge check-badge--${status}`} data-screening-status={status}>
      {status}
    </span>
  );
}

function GatesList({ gates }: Readonly<{ gates: ValidityGate[] }>) {
  if (gates.length === 0) return null;
  return (
    <details className="structural-screening__details">
      <summary>
        Validity gates ({gates.filter((g) => g.passed).length}/{gates.length} passed)
      </summary>
      <ul className="structural-screening__gates">
        {gates.map((gate) => (
          <li key={gate.gate_name} className={gate.passed ? "is-pass" : "is-fail"}>
            <div className="structural-screening__gate-head">
              <strong>{gate.gate_name}</strong>
              <span className={`check-badge check-badge--${gate.passed ? "pass" : "fail"}`}>
                {gate.passed ? "pass" : "not_evaluated"}
              </span>
            </div>
            <div className="structural-screening__gate-meta">
              <span>
                Rule: <code>{gate.operator} {String(gate.threshold)}</code>
              </span>
              <span>
                Operands:{" "}
                <code>
                  {Object.entries(gate.evaluated_operands)
                    .map(([k, v]) => `${k}=${v === null ? "null" : typeof v === "number" ? v.toPrecision(4) : v}`)
                    .join(", ")}
                </code>
              </span>
              <span>Source: {gate.source}</span>
              {gate.detail ? <span>{gate.detail}</span> : null}
            </div>
          </li>
        ))}
      </ul>
    </details>
  );
}

function FormulasList({ formulas }: Readonly<{ formulas: FormulaProvenance[] }>) {
  if (formulas.length === 0) return null;
  return (
    <details className="structural-screening__details">
      <summary>Equations &amp; provenance ({formulas.length})</summary>
      <ul className="structural-screening__formulas">
        {formulas.map((formula) => (
          <li key={formula.name}>
            <strong>{formula.name}</strong> ({formula.units}): <code>{formula.equation}</code>
            <div className="structural-screening__formula-source">Source: {formula.source}</div>
          </li>
        ))}
      </ul>
    </details>
  );
}

export default function StructuralScreeningSection({
  workspaceId,
}: Readonly<StructuralScreeningSectionProps>) {
  const [materials, setMaterials] = useState<MaterialCard[]>([]);
  const [simRuns, setSimRuns] = useState<SimulationRun[]>([]);

  const [materialMode, setMaterialMode] = useState<"library" | "manual">("library");
  const [selectedMaterialId, setSelectedMaterialId] = useState<string>("aisi-316l");
  const [youngsModulusPa, setYoungsModulusPa] = useState("193000000000");
  const [poissonRatio, setPoissonRatio] = useState("0.29");
  const [densityKgM3, setDensityKgM3] = useState("8000");
  const [yieldStrengthPa, setYieldStrengthPa] = useState("205000000");
  const [utsPa, setUtsPa] = useState("");

  // Geometry, supports, fluids (SI)
  const [outerDiameterM, setOuterDiameterM] = useState("0.20");
  const [wallThicknessM, setWallThicknessM] = useState("0.010");
  const [spanLengthM, setSpanLengthM] = useState("4.0");
  const [supportCondition, setSupportCondition] = useState<SupportCondition>("simply_supported");
  const [fillFraction, setFillFraction] = useState("1.0");
  const [internalFluidDensity, setInternalFluidDensity] = useState("1000");
  const [externalWaterDensity, setExternalWaterDensity] = useState("1025");
  const [extraMassKgM, setExtraMassKgM] = useState("0");

  // Pressures & safety factor
  const [internalPressurePa, setInternalPressurePa] = useState("500000");
  const [externalPressurePa, setExternalPressurePa] = useState("100000");
  const [pressureEndCondition, setPressureEndCondition] =
    useState<PressureEndCondition>("closed_end");
  const [safetyFactor, setSafetyFactor] = useState("1.5");

  // Optional regular wave (normal incidence)
  const [includeWave, setIncludeWave] = useState(false);
  const [waveHeightM, setWaveHeightM] = useState("1.5");
  const [wavePeriodS, setWavePeriodS] = useState("7.0");
  const [waterDepthM, setWaterDepthM] = useState("30.0");
  const [submergenceDepthM, setSubmergenceDepthM] = useState("5.0");
  const [dragCoeffCd, setDragCoeffCd] = useState("1.0");
  const [inertiaCoeffCm, setInertiaCoeffCm] = useState("2.0");

  // Optional sourced S-N fatigue inputs (no defaults fabricated)
  const [includeFatigue, setIncludeFatigue] = useState(false);
  const [snCurveSource, setSnCurveSource] = useState("");
  const [snApplicability, setSnApplicability] = useState("");
  const [snSlopeM, setSnSlopeM] = useState("");
  const [snRefStressPa, setSnRefStressPa] = useState("");
  const [snRefCycles, setSnRefCycles] = useState("");
  const [designCycles, setDesignCycles] = useState("");
  const [cyclicRangePa, setCyclicRangePa] = useState("");
  const [cyclicMeanPa, setCyclicMeanPa] = useState("");
  const [fatigueExponentB, setFatigueExponentB] = useState("");
  const [snMinCycles, setSnMinCycles] = useState("");
  const [snMaxCycles, setSnMaxCycles] = useState("");
  const [waterViscosity, setWaterViscosity] = useState("");

  // Optional workspace-scoped FEM 10x comparison
  const [selectedFemRunId, setSelectedFemRunId] = useState("");
  const [femSampleLocation, setFemSampleLocation] = useState("");

  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<StructuralScreeningResult | null>(null);

  const loadWorkspaceContext = useCallback(async () => {
    try {
      const matRes = await getWorkspaceMaterials(workspaceId);
      setMaterials(matRes.materials);
      if (matRes.materials.length > 0) {
        const preferred =
          matRes.materials.find((m) => m.material_id === "aisi-316l") ??
          matRes.materials.find((m) => REQUIRED_MAT_KEYS.every((k) => k in m.properties)) ??
          matRes.materials[0];
        setSelectedMaterialId((prev) =>
          matRes.materials.some((m) => m.material_id === prev) ? prev : preferred.material_id,
        );
      }
    } catch {
      // Materials list may fail only on unreachable workspace; screening handles errors explicitly
    }
    try {
      const runs = await listSimulationRuns(workspaceId);
      setSimRuns(runs);
    } catch {
      // Best-effort FEM run list
    }
  }, [workspaceId]);

  useEffect(() => {
    void loadWorkspaceContext();
  }, [loadWorkspaceContext]);

  const selectedCard = materials.find((m) => m.material_id === selectedMaterialId) ?? null;
  const missingCardProps = selectedCard
    ? REQUIRED_MAT_KEYS.filter((key) => !(key in selectedCard.properties))
    : [];

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setRunning(true);
    setError(null);
    try {
      const payload: StructuralScreeningInput = {
        member_orientation: "horizontal",
        submergence_state: "fully_submerged",
        motion_state: "stationary",
        cross_section: "circular_uniform",
        outer_diameter_m: Number(outerDiameterM),
        wall_thickness_m: Number(wallThicknessM),
        span_length_m: Number(spanLengthM),
        support_condition: supportCondition,
        fill_fraction: Number(fillFraction),
        internal_fluid_density_kg_m3: Number(internalFluidDensity),
        external_water_density_kg_m3: Number(externalWaterDensity),
        extra_distributed_mass_kg_m: Number(extraMassKgM || "0"),
        internal_pressure_pa: Number(internalPressurePa),
        external_pressure_pa: Number(externalPressurePa),
        pressure_end_condition: pressureEndCondition,
        safety_factor_static: Number(safetyFactor || "1.5"),
        ...(materialMode === "library"
          ? { material_id: selectedMaterialId }
          : {
              youngs_modulus_pa: Number(youngsModulusPa),
              poisson_ratio: Number(poissonRatio),
              density_kg_m3: Number(densityKgM3),
              yield_strength_pa: Number(yieldStrengthPa),
            }),
        ...(utsPa.trim() ? { ultimate_tensile_strength_pa: Number(utsPa) } : {}),
        ...(includeWave
          ? {
              wave_height_m: Number(waveHeightM),
              wave_period_s: Number(wavePeriodS),
              water_depth_m: Number(waterDepthM),
              submergence_depth_m: Number(submergenceDepthM),
              wave_incidence: "normal" as const,
              drag_coeff_cd: Number(dragCoeffCd),
              inertia_coeff_cm: Number(inertiaCoeffCm),
              ...(waterViscosity.trim() ? { water_kinematic_viscosity_m2_s: Number(waterViscosity) } : {}),
            }
          : {}),
        ...(includeFatigue
          ? {
              ...(snCurveSource.trim() ? { sn_curve_source: snCurveSource.trim() } : {}),
              ...(snApplicability.trim() ? { sn_applicability: snApplicability.trim() } : {}),
              ...(snSlopeM.trim() ? { sn_slope_m: Number(snSlopeM) } : {}),
              ...(snRefStressPa.trim() ? { sn_reference_stress_pa: Number(snRefStressPa) } : {}),
              ...(snRefCycles.trim() ? { sn_reference_cycles: Number(snRefCycles) } : {}),
              ...(designCycles.trim() ? { design_cycles: Number(designCycles) } : {}),
              ...(cyclicRangePa.trim() ? { cyclic_stress_range_pa: Number(cyclicRangePa) } : {}),
              ...(cyclicMeanPa.trim() ? { cyclic_mean_stress_pa: Number(cyclicMeanPa) } : {}),
              ...(fatigueExponentB.trim() ? { fatigue_strength_exponent_b: Number(fatigueExponentB) } : {}),
              ...(snMinCycles.trim() ? { sn_min_cycles: Number(snMinCycles) } : {}),
              ...(snMaxCycles.trim() ? { sn_max_cycles: Number(snMaxCycles) } : {}),
            }
          : {}),
        ...(selectedFemRunId.trim()
          ? {
              fem_comparison: {
                run_id: selectedFemRunId.trim(),
                ...(femSampleLocation.trim()
                  ? { sample_location: femSampleLocation.trim() }
                  : {}),
              },
            }
          : {}),
      };

      const res = await runStructuralScreening(workspaceId, payload);
      setResult(res);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Structural screening failed.");
    } finally {
      setRunning(false);
    }
  };

  return (
    <section
      className="structural-screening"
      aria-label="Structural screening (pre-FEM)"
    >
      <div className="structural-screening__head">
        <div>
          <h3>Structural screening (pre-FEM)</h3>
          <p className="design-project__dynamic-intro">
            Fast closed-form filter for <strong>stationary, horizontal, fully submerged, uniform circular straight spans</strong> in SI units (<code>m, Pa, kg/m³, N, N·m, s</code>) before CalculiX FEM.
          </p>
        </div>
        {result ? (
          <div className="structural-screening__overall-badge">
            <span className="verdict-label">Overall:</span>
            <span
              className={`verdict-badge verdict-badge--${
                result.overall_verdict === "pass"
                  ? "usable"
                  : result.overall_verdict === "fail"
                  ? "not_usable"
                  : "usable_with_warnings"
              }`}
              data-overall-verdict={result.overall_verdict}
            >
              {result.overall_verdict.toUpperCase()}
            </span>
            <span className="structural-screening__recommendation">
              {result.recommendation}
            </span>
          </div>
        ) : null}
      </div>

      {error ? (
        <p role="alert" className="design-project__error">
          {error}
        </p>
      ) : null}

      <div className="design-project__motion-grid">
        <div className="design-project__motion-form-container">
          <form
            aria-label="Structural screening inputs"
            onSubmit={(e) => void handleSubmit(e)}
            className="design-project__motion-form"
          >
            <fieldset className="structural-screening__fieldset">
              <legend>Material source</legend>
              <div className="structural-screening__radio-row">
                <label>
                  <input
                    type="radio"
                    name="screening-material-mode"
                    checked={materialMode === "library"}
                    onChange={() => setMaterialMode("library")}
                  />
                  Materials Library (Spec 500)
                </label>
                <label>
                  <input
                    type="radio"
                    name="screening-material-mode"
                    checked={materialMode === "manual"}
                    onChange={() => setMaterialMode("manual")}
                  />
                  Manual SI override
                </label>
              </div>

              {materialMode === "library" ? (
                <div className="design-field-row">
                  <label htmlFor="screening-material-select">Library material</label>
                  <select
                    id="screening-material-select"
                    value={selectedMaterialId}
                    onChange={(e) => setSelectedMaterialId(e.target.value)}
                  >
                    {materials.map((m) => (
                      <option key={m.material_id} value={m.material_id}>
                        {m.name} ({m.material_id})
                      </option>
                    ))}
                  </select>
                  {missingCardProps.length > 0 ? (
                    <small className="design-project__error">
                      manca il dato: {missingCardProps.join(", ")}
                    </small>
                  ) : null}
                </div>
              ) : (
                <div className="design-project__fields-grid">
                  <div className="design-field-row">
                    <label htmlFor="screening-e-pa">Young&apos;s modulus E (Pa)</label>
                    <NumericInput
                      id="screening-e-pa"
                      value={youngsModulusPa}
                      min={0}
                      minExclusive
                      onValueChange={setYoungsModulusPa}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-nu">Poisson&apos;s ratio nu (-)</label>
                    <NumericInput
                      id="screening-nu"
                      value={poissonRatio}
                      min={0}
                      max={0.499}
                      onValueChange={setPoissonRatio}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-rho">Material density (kg/m³)</label>
                    <NumericInput
                      id="screening-rho"
                      value={densityKgM3}
                      min={0}
                      minExclusive
                      onValueChange={setDensityKgM3}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-sy-pa">Yield strength (Pa)</label>
                    <NumericInput
                      id="screening-sy-pa"
                      value={yieldStrengthPa}
                      min={0}
                      minExclusive
                      onValueChange={setYieldStrengthPa}
                    />
                  </div>
                </div>
              )}

              <div className="design-field-row">
                <label htmlFor="screening-uts-pa">Ultimate tensile strength override (Pa, optional)</label>
                <NumericInput
                  id="screening-uts-pa"
                  placeholder="Optional (uses library card if present)"
                  value={utsPa}
                  min={0}
                  minExclusive
                  onValueChange={setUtsPa}
                />
              </div>
            </fieldset>

            <fieldset className="structural-screening__fieldset">
              <legend>Geometry, supports &amp; fluids (SI)</legend>
              <div className="design-project__fields-grid">
                <div className="design-field-row">
                  <label htmlFor="screening-od">Outer diameter D (m)</label>
                  <NumericInput
                    id="screening-od"
                    value={outerDiameterM}
                    min={0}
                    minExclusive
                    onValueChange={setOuterDiameterM}
                  />
                </div>
                <div className="design-field-row">
                  <label htmlFor="screening-wt">Wall thickness t (m)</label>
                  <NumericInput
                    id="screening-wt"
                    value={wallThicknessM}
                    min={0}
                    minExclusive
                    onValueChange={setWallThicknessM}
                  />
                </div>
                <div className="design-field-row">
                  <label htmlFor="screening-span">Span length L (m)</label>
                  <NumericInput
                    id="screening-span"
                    value={spanLengthM}
                    min={0}
                    minExclusive
                    onValueChange={setSpanLengthM}
                  />
                </div>
                <div className="design-field-row">
                  <label htmlFor="screening-support">Support condition</label>
                  <select
                    id="screening-support"
                    value={supportCondition}
                    onChange={(e) => setSupportCondition(e.target.value as SupportCondition)}
                  >
                    <option value="simply_supported">simply_supported</option>
                    <option value="fixed_fixed">fixed_fixed</option>
                    <option value="cantilever">cantilever</option>
                  </select>
                </div>
                <div className="design-field-row">
                  <label htmlFor="screening-fill">Internal fill fraction (0..1)</label>
                  <NumericInput
                    id="screening-fill"
                    value={fillFraction}
                    min={0}
                    max={1}
                    onValueChange={setFillFraction}
                  />
                </div>
                <div className="design-field-row">
                  <label htmlFor="screening-rho-int">Internal fluid density (kg/m³)</label>
                  <NumericInput
                    id="screening-rho-int"
                    value={internalFluidDensity}
                    min={0}
                    onValueChange={setInternalFluidDensity}
                  />
                </div>
                <div className="design-field-row">
                  <label htmlFor="screening-rho-ext">External water density (kg/m³)</label>
                  <NumericInput
                    id="screening-rho-ext"
                    value={externalWaterDensity}
                    min={0}
                    minExclusive
                    onValueChange={setExternalWaterDensity}
                  />
                </div>
                <div className="design-field-row">
                  <label htmlFor="screening-extra-mass">Extra distributed mass (kg/m)</label>
                  <NumericInput
                    id="screening-extra-mass"
                    value={extraMassKgM}
                    min={0}
                    onValueChange={setExtraMassKgM}
                  />
                </div>
              </div>
            </fieldset>

            <fieldset className="structural-screening__fieldset">
              <legend>Pressure &amp; static safety factor</legend>
              <div className="design-project__fields-grid">
                <div className="design-field-row">
                  <label htmlFor="screening-pi">Internal pressure p_i (Pa)</label>
                  <NumericInput
                    id="screening-pi"
                    value={internalPressurePa}
                    min={0}
                    onValueChange={setInternalPressurePa}
                  />
                </div>
                <div className="design-field-row">
                  <label htmlFor="screening-po">External pressure p_o (Pa)</label>
                  <NumericInput
                    id="screening-po"
                    value={externalPressurePa}
                    min={0}
                    onValueChange={setExternalPressurePa}
                  />
                </div>
                <div className="design-field-row">
                  <label htmlFor="screening-end-cond">Pressure end condition</label>
                  <select
                    id="screening-end-cond"
                    value={pressureEndCondition}
                    onChange={(e) => setPressureEndCondition(e.target.value as PressureEndCondition)}
                  >
                    <option value="open_end">open_end</option>
                    <option value="closed_end">closed_end</option>
                  </select>
                </div>
                <div className="design-field-row">
                  <label htmlFor="screening-sf">Static safety factor SF</label>
                  <NumericInput
                    id="screening-sf"
                    value={safetyFactor}
                    min={1}
                    onValueChange={setSafetyFactor}
                  />
                </div>
              </div>
            </fieldset>

            <fieldset className="structural-screening__fieldset">
              <legend>
                <label>
                  <input
                    type="checkbox"
                    checked={includeWave}
                    onChange={(e) => setIncludeWave(e.target.checked)}
                  />{" "}
                  Regular Airy wave (normal incidence)
                </label>
              </legend>
              {includeWave ? (
                <div className="design-project__fields-grid">
                  <div className="design-field-row">
                    <label htmlFor="screening-wave-h">Wave height H (m)</label>
                    <NumericInput
                      id="screening-wave-h"
                      value={waveHeightM}
                      min={0}
                      minExclusive
                      onValueChange={setWaveHeightM}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-wave-t">Wave period T (s)</label>
                    <NumericInput
                      id="screening-wave-t"
                      value={wavePeriodS}
                      min={0}
                      minExclusive
                      onValueChange={setWavePeriodS}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-water-depth">Water depth d (m)</label>
                    <NumericInput
                      id="screening-water-depth"
                      value={waterDepthM}
                      min={0}
                      minExclusive
                      onValueChange={setWaterDepthM}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-submergence">Submergence depth z_sub (m)</label>
                    <NumericInput
                      id="screening-submergence"
                      value={submergenceDepthM}
                      min={0}
                      minExclusive
                      onValueChange={setSubmergenceDepthM}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-cd">Drag coeff C_d (-)</label>
                    <NumericInput
                      id="screening-cd"
                      value={dragCoeffCd}
                      min={0}
                      minExclusive
                      onValueChange={setDragCoeffCd}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-cm">Inertia coeff C_m (-)</label>
                    <NumericInput
                      id="screening-cm"
                      value={inertiaCoeffCm}
                      min={0}
                      minExclusive
                      onValueChange={setInertiaCoeffCm}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-nu-water">Water kinematic viscosity (m²/s, optional)</label>
                    <NumericInput
                      id="screening-nu-water"
                      placeholder="Engine default if blank"
                      value={waterViscosity}
                      min={0}
                      minExclusive
                      onValueChange={setWaterViscosity}
                    />
                  </div>
                </div>
              ) : (
                <small className="design-empty">
                  Wave loading omitted — wave bending will report not_evaluated and block overall pass.
                </small>
              )}
            </fieldset>

            <fieldset className="structural-screening__fieldset">
              <legend>
                <label>
                  <input
                    type="checkbox"
                    checked={includeFatigue}
                    onChange={(e) => setIncludeFatigue(e.target.checked)}
                  />{" "}
                  Sourced S-N cyclic fatigue (optional)
                </label>
              </legend>
              {includeFatigue ? (
                <div className="design-project__fields-grid">
                  <div className="design-field-row">
                    <label htmlFor="screening-sn-source">S-N curve source</label>
                    <input
                      id="screening-sn-source"
                      type="text"
                      value={snCurveSource}
                      onChange={(e) => setSnCurveSource(e.target.value)}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-sn-app">S-N applicability</label>
                    <input
                      id="screening-sn-app"
                      type="text"
                      value={snApplicability}
                      onChange={(e) => setSnApplicability(e.target.value)}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-sn-m">S-N slope m (-)</label>
                    <NumericInput
                      id="screening-sn-m"
                      value={snSlopeM}
                      min={0}
                      minExclusive
                      onValueChange={setSnSlopeM}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-sn-sref">S-N ref stress amplitude (Pa)</label>
                    <NumericInput
                      id="screening-sn-sref"
                      value={snRefStressPa}
                      min={0}
                      minExclusive
                      onValueChange={setSnRefStressPa}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-sn-nref">S-N ref cycles (-)</label>
                    <NumericInput
                      id="screening-sn-nref"
                      value={snRefCycles}
                      min={0}
                      minExclusive
                      onValueChange={setSnRefCycles}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-design-cycles">Design cycles (-)</label>
                    <NumericInput
                      id="screening-design-cycles"
                      value={designCycles}
                      min={0}
                      minExclusive
                      onValueChange={setDesignCycles}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-cyc-range">Cyclic stress range (Pa, optional)</label>
                    <NumericInput
                      id="screening-cyc-range"
                      placeholder="Uses wave amplitude if blank"
                      value={cyclicRangePa}
                      min={0}
                      onValueChange={setCyclicRangePa}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-cyc-mean">Cyclic mean stress (Pa, optional)</label>
                    <NumericInput
                      id="screening-cyc-mean"
                      placeholder="Uses static axial stress if blank"
                      value={cyclicMeanPa}
                      onValueChange={setCyclicMeanPa}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-fatigue-b">Fatigue strength exponent b (-, optional)</label>
                    <NumericInput
                      id="screening-fatigue-b"
                      placeholder="Alternative to slope m (m = -1/b)"
                      value={fatigueExponentB}
                      onValueChange={setFatigueExponentB}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-sn-min">S-N valid from cycles (-, optional)</label>
                    <NumericInput
                      id="screening-sn-min"
                      value={snMinCycles}
                      min={0}
                      minExclusive
                      onValueChange={setSnMinCycles}
                    />
                  </div>
                  <div className="design-field-row">
                    <label htmlFor="screening-sn-max">S-N valid up to cycles (-, optional)</label>
                    <NumericInput
                      id="screening-sn-max"
                      value={snMaxCycles}
                      min={0}
                      minExclusive
                      onValueChange={setSnMaxCycles}
                    />
                  </div>
                </div>
              ) : (
                <small className="design-empty">
                  No generic fatigue defaults permitted — cyclic check reports manca il dato / not_evaluated.
                </small>
              )}
            </fieldset>

            <fieldset className="structural-screening__fieldset">
              <legend>10x FEM cross-check (workspace CalculiX run)</legend>
              <div className="design-project__fields-grid">
                <div className="design-field-row">
                  <label htmlFor="screening-fem-run">Persisted FEM run_id</label>
                  <select
                    id="screening-fem-run"
                    value={selectedFemRunId}
                    onChange={(e) => setSelectedFemRunId(e.target.value)}
                  >
                    <option value="">None (pre-FEM screening only)</option>
                    {simRuns.map((run) => (
                      <option key={run.id} value={run.id}>
                        {run.run_label ? `${run.run_label} (${run.id})` : run.id} [{run.status}]
                      </option>
                    ))}
                  </select>
                </div>
                <div className="design-field-row">
                  <label htmlFor="screening-fem-loc">Sample location selector (optional)</label>
                  <input
                    id="screening-fem-loc"
                    type="text"
                    placeholder="e.g. inner_bore or outer_top"
                    value={femSampleLocation}
                    onChange={(e) => setFemSampleLocation(e.target.value)}
                  />
                </div>
              </div>
            </fieldset>

            <div className="design-project__motion-actions">
              <button
                type="submit"
                className="ui-button ui-button--primary"
                disabled={running}
              >
                {running ? "Running structural screening…" : "Run structural screening"}
              </button>
            </div>
          </form>
        </div>

        <div className="design-project__motion-results-container">
          <h3>Screening Results &amp; Validity Gates</h3>
          {result ? (
            <div className="design-project__motion-results">
              {result.blocking_reasons.length > 0 ? (
                <div className="structural-screening__blocking">
                  <strong>Blocking / unevaluated reasons:</strong>
                  <ul>
                    {result.blocking_reasons.map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                  </ul>
                </div>
              ) : null}

              <div className="structural-screening__card">
                <div className="structural-screening__card-head">
                  <h4>Material &amp; BlueCad mm-N-s Boundary</h4>
                  <span className="check-badge check-badge--pass">{result.material.mode}</span>
                </div>
                <p>
                  <strong>{result.material.name}</strong> — E={formatSi(result.material.youngs_modulus_pa, "Pa")},
                  nu={result.material.poisson_ratio}, rho={formatSi(result.material.density_kg_m3, "kg/m³", 1)},
                  sigma_y={formatSi(result.material.yield_strength_pa, "Pa")}
                </p>
                <small>
                  CalculiX mm-N-s: E={result.material.calculix_mm_n_s.E} MPa, rho=
                  {result.material.calculix_mm_n_s.rho.toExponential(3)} tonne/mm³, yield=
                  {result.material.calculix_mm_n_s.yield_strength} MPa
                </small>
              </div>

              <div className="structural-screening__card">
                <div className="structural-screening__card-head">
                  <h4>1. Ring / Hoop &amp; External Collapse</h4>
                  <VerdictBadge status={result.ring.status} />
                </div>
                <dl className="design-project__motion-outputs">
                  <div>
                    <dt>sigma_theta (inner)</dt>
                    <dd>{formatSi(result.ring.sigma_theta_inner_pa, "Pa")}</dd>
                  </div>
                  <div>
                    <dt>sigma_r (inner)</dt>
                    <dd>{formatSi(result.ring.sigma_r_inner_pa, "Pa")}</dd>
                  </div>
                  <div>
                    <dt>sigma_z ({result.ring.pressure_end_condition})</dt>
                    <dd>{formatSi(result.ring.sigma_z_pressure_pa, "Pa")}</dd>
                  </div>
                  <div>
                    <dt>Roark p_cr</dt>
                    <dd>{formatSi(result.ring.roark_critical_collapse_pressure_pa, "Pa")}</dd>
                  </div>
                </dl>
                <small>{result.ring.assumption_note}</small>
                <GatesList gates={result.ring.gates} />
                <FormulasList formulas={result.ring.formulas} />
              </div>

              <div className="structural-screening__card">
                <div className="structural-screening__card-head">
                  <h4>2. Weight &amp; Buoyancy</h4>
                  <VerdictBadge status={result.weight_and_buoyancy.status} />
                </div>
                <dl className="design-project__motion-outputs">
                  <div>
                    <dt>Dry weight</dt>
                    <dd>{formatSi(result.weight_and_buoyancy.dry_weight_n_m, "N/m", 2)}</dd>
                  </div>
                  <div>
                    <dt>Total weight</dt>
                    <dd>{formatSi(result.weight_and_buoyancy.total_weight_n_m, "N/m", 2)}</dd>
                  </div>
                  <div>
                    <dt>Buoyancy</dt>
                    <dd>{formatSi(result.weight_and_buoyancy.buoyancy_n_m, "N/m", 2)}</dd>
                  </div>
                  <div>
                    <dt>Net vertical load</dt>
                    <dd>{formatSi(result.weight_and_buoyancy.net_vertical_load_n_m, "N/m", 2)}</dd>
                  </div>
                  <div>
                    <dt>Buoyancy / Weight</dt>
                    <dd>{result.weight_and_buoyancy.buoyancy_to_weight_ratio.toFixed(3)}</dd>
                  </div>
                </dl>
                <GatesList gates={result.weight_and_buoyancy.gates} />
                <FormulasList formulas={result.weight_and_buoyancy.formulas} />
              </div>

              <div className="structural-screening__card">
                <div className="structural-screening__card-head">
                  <h4>3. Static Bending ({result.static_bending.support_condition})</h4>
                  <VerdictBadge status={result.static_bending.status} />
                </div>
                <dl className="design-project__motion-outputs">
                  <div>
                    <dt>M_static</dt>
                    <dd>{formatSi(result.static_bending.max_bending_moment_n_m, "N·m", 2)}</dd>
                  </div>
                  <div>
                    <dt>sigma_b,static</dt>
                    <dd>{formatSi(result.static_bending.max_bending_stress_pa, "Pa")}</dd>
                  </div>
                  <div>
                    <dt>tau_max,static</dt>
                    <dd>{formatSi(result.static_bending.max_shear_stress_pa, "Pa")}</dd>
                  </div>
                  <div>
                    <dt>delta_max</dt>
                    <dd>{formatSi(result.static_bending.max_deflection_m, "m", 5)}</dd>
                  </div>
                </dl>
                <GatesList gates={result.static_bending.gates} />
                <FormulasList formulas={result.static_bending.formulas} />
              </div>

              <div className="structural-screening__card">
                <div className="structural-screening__card-head">
                  <h4>4. Regular-Wave Bending (normal incidence)</h4>
                  <VerdictBadge status={result.wave_bending.status} />
                </div>
                <small>{result.wave_bending.conservative_bound_label}</small>
                <dl className="design-project__motion-outputs">
                  <div>
                    <dt>Wavelength</dt>
                    <dd>{formatSi(result.wave_bending.wavelength_m, "m", 2)}</dd>
                  </div>
                  <div>
                    <dt>q_wave,bound</dt>
                    <dd>{formatSi(result.wave_bending.q_wave_bound_n_m, "N/m", 2)}</dd>
                  </div>
                  <div>
                    <dt>M_wave,bound</dt>
                    <dd>{formatSi(result.wave_bending.max_wave_moment_n_m, "N·m", 2)}</dd>
                  </div>
                  <div>
                    <dt>sigma_a (wave)</dt>
                    <dd>{formatSi(result.wave_bending.cyclic_bending_stress_amplitude_pa, "Pa")}</dd>
                  </div>
                </dl>
                <GatesList gates={result.wave_bending.gates} />
                <FormulasList formulas={result.wave_bending.formulas} />
              </div>

              <div className="structural-screening__card">
                <div className="structural-screening__card-head">
                  <h4>5a. Static Utilisation (von Mises)</h4>
                  <VerdictBadge status={result.static_utilisation.status} />
                </div>
                <dl className="design-project__motion-outputs">
                  <div>
                    <dt>Max von Mises</dt>
                    <dd>{formatSi(result.static_utilisation.max_von_mises_pa, "Pa")}</dd>
                  </div>
                  <div>
                    <dt>Allowable (sigma_y/SF)</dt>
                    <dd>{formatSi(result.static_utilisation.allowable_stress_pa, "Pa")}</dd>
                  </div>
                  <div>
                    <dt>Utilisation eta_static</dt>
                    <dd>
                      {result.static_utilisation.utilisation_ratio !== null
                        ? result.static_utilisation.utilisation_ratio.toFixed(4)
                        : "not evaluated"}
                    </dd>
                  </div>
                  <div>
                    <dt>Critical location</dt>
                    <dd>{result.static_utilisation.critical_location ?? "—"}</dd>
                  </div>
                </dl>
                <GatesList gates={result.static_utilisation.gates} />
                <FormulasList formulas={result.static_utilisation.formulas} />
              </div>

              <div className="structural-screening__card">
                <div className="structural-screening__card-head">
                  <h4>5b. Cyclic Fatigue Utilisation (Basquin + Goodman)</h4>
                  <VerdictBadge status={result.cyclic_utilisation.status} />
                </div>
                {result.cyclic_utilisation.status === "not_evaluated" ? (
                  <p className="design-empty">
                    {result.cyclic_utilisation.reason ?? result.cyclic_utilisation.missing_data_label}
                  </p>
                ) : (
                  <dl className="design-project__motion-outputs">
                    <div>
                      <dt>Goodman sigma_ar</dt>
                      <dd>{formatSi(result.cyclic_utilisation.goodman_equivalent_stress_pa, "Pa")}</dd>
                    </div>
                    <div>
                      <dt>S-N allowable</dt>
                      <dd>
                        {formatSi(
                          result.cyclic_utilisation.allowable_amplitude_at_design_cycles_pa,
                          "Pa",
                        )}
                      </dd>
                    </div>
                    <div>
                      <dt>Stress utilisation</dt>
                      <dd>
                        {result.cyclic_utilisation.stress_utilisation_ratio?.toFixed(4) ?? "—"}
                      </dd>
                    </div>
                    <div>
                      <dt>Miner damage D</dt>
                      <dd>{result.cyclic_utilisation.miner_damage_ratio?.toFixed(4) ?? "—"}</dd>
                    </div>
                  </dl>
                )}
                <GatesList gates={result.cyclic_utilisation.gates} />
                <FormulasList formulas={result.cyclic_utilisation.formulas} />
              </div>

              {result.fem_x10_check ? (
                <div className="structural-screening__card">
                  <div className="structural-screening__card-head">
                    <h4>6. 10x FEM Cross-Check ({result.fem_x10_check.run_id})</h4>
                    <VerdictBadge status={result.fem_x10_check.status} />
                  </div>
                  {result.fem_x10_check.reason ? (
                    <p>{result.fem_x10_check.reason}</p>
                  ) : null}
                  <dl className="design-project__motion-outputs">
                    <div>
                      <dt>Sample location</dt>
                      <dd>{result.fem_x10_check.sample_location ?? "—"}</dd>
                    </div>
                    <div>
                      <dt>Screening estimate</dt>
                      <dd>{formatSi(result.fem_x10_check.screening_estimate_pa, "Pa")}</dd>
                    </div>
                    <div>
                      <dt>FEM von Mises</dt>
                      <dd>{formatSi(result.fem_x10_check.fem_peak_pa, "Pa")}</dd>
                    </div>
                    <div>
                      <dt>Discrepancy ratio</dt>
                      <dd>
                        {result.fem_x10_check.ratio !== null
                          ? `${result.fem_x10_check.ratio.toFixed(3)}x`
                          : result.fem_x10_check.discrepancy_over_10x
                          ? "unbounded (>10x)"
                          : "—"}
                      </dd>
                    </div>
                  </dl>
                </div>
              ) : null}
            </div>
          ) : (
            <div className="design-empty">
              Configure geometry, material, pressure end condition, and optional wave / S-N / FEM
              parameters, then click &quot;Run structural screening&quot;.
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
