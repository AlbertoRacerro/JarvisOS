import { useState } from "react";
import { compareDesignVersionSimilarity, type DesignVersion, type SimilarityResult } from "../../api/designProject";
import NumericInput from "../ui/NumericInput";

const show = (value: number) => Number(value.toPrecision(4)).toString();

/** Spec 399: dimensionless groups of the tubular units of two Design versions, compared group by group. Nothing is fetched until "Confronta". */
export default function VersionSimilarity({ projectId, versions, activeVersionId }: Readonly<{ projectId: string; versions: DesignVersion[]; activeVersionId: string }>) {
  const [reference, setReference] = useState(versions[0]?.id ?? "");
  const [candidate, setCandidate] = useState(activeVersionId);
  const [percent, setPercent] = useState("10");
  const [result, setResult] = useState<SimilarityResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const tolerance = Number(percent) / 100;
  const valid = percent.trim() !== "" && Number.isFinite(tolerance) && tolerance > 0 && tolerance <= 1;
  const compare = async () => {
    setBusy(true); setError(null);
    try { setResult(await compareDesignVersionSimilarity(projectId, reference, candidate, tolerance)); }
    catch (reason) { setResult(null); setError(reason instanceof Error ? reason.message : "Comparison failed."); }
    finally { setBusy(false); }
  };
  return <details className="design-project__fold" data-version-similarity>
    <summary>Similitudine di scala</summary>
    <label htmlFor="similarity-reference">Reference version</label>
    <select id="similarity-reference" value={reference} onChange={(event) => setReference(event.target.value)}>
      {versions.map((version) => <option key={version.id} value={version.id}>{version.label}</option>)}
    </select>
    <label htmlFor="similarity-candidate">Candidate version</label>
    <select id="similarity-candidate" value={candidate} onChange={(event) => setCandidate(event.target.value)}>
      {versions.map((version) => <option key={version.id} value={version.id}>{version.label}</option>)}
    </select>
    <label htmlFor="similarity-tolerance">Tolerance (%)</label>
    <NumericInput id="similarity-tolerance" min={0} max={100} minExclusive value={percent} onValueChange={setPercent} />
    <button type="button" disabled={busy || !reference || !candidate || !valid} onClick={() => void compare()}>Confronta</button>
    {error ? <p role="alert" className="design-empty">{error}</p> : null}
    {result ? <div data-similarity-result>
      <p data-similarity-message>{result.message}</p>
      {result.paired_by === "single_unit" ? <p className="design-empty">The two versions hold one tubular unit each; they are compared although their names differ.</p> : null}
      {result.pairs.map((pair) => <table key={`${pair.reference_unit}|${pair.candidate_unit}`}>
        <caption>{pair.reference_unit === pair.candidate_unit ? pair.reference_unit : `${pair.reference_unit} → ${pair.candidate_unit}`}</caption>
        <thead><tr><th>Group</th><th>Reference</th><th>Candidate</th><th>Ratio</th><th>Result</th></tr></thead>
        <tbody>{pair.comparison.map((row) => <tr key={row.group}>
          <td title={row.formula}>{row.group}</td>
          <td>{show(row.reference)}{row.reference_regime ? ` (${row.reference_regime})` : ""}</td>
          <td>{show(row.candidate)}{row.candidate_regime ? ` (${row.candidate_regime})` : ""}</td>
          <td>{row.ratio === null ? "—" : show(row.ratio)}</td>
          <td data-preserved={row.preserved}>{row.preserved ? "preserved" : `not preserved: ${row.reason}`}</td>
        </tr>)}</tbody>
      </table>)}
      {result.only_in_reference.length ? <p>Only in reference: {result.only_in_reference.join(", ")}</p> : null}
      {result.only_in_candidate.length ? <p>Only in candidate: {result.only_in_candidate.join(", ")}</p> : null}
      {result.invalid_parameters.map((item) => <p key={`${item.version}|${item.unit}`}>Not compared ({item.version}) {item.unit}: {item.reason}</p>)}
    </div> : null}
  </details>;
}
