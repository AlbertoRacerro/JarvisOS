import { useState, type FormEvent } from "react";
import {
  readCapabilityProvenance,
  type CapabilityProvenanceResult,
} from "../api/coding";

const VERDICT_LABELS: Record<CapabilityProvenanceResult["verdict"], string> = {
  present_and_registered: "Presente e registrata in UI",
  present_in_code_not_ui_registered: "Presente nel codice, non registrata in UI",
  ui_only: "Solo UI",
  spec_only_not_implemented: "Solo spec (non implementata)",
  not_found: "Non trovata",
};

export function CapabilityProvenanceView({
  queryText,
  onQueryChange,
  onSubmit,
  loading,
  error,
  result,
}: Readonly<{
  queryText: string;
  onQueryChange: (value: string) => void;
  onSubmit: (event: FormEvent) => void;
  loading: boolean;
  error: string | null;
  result: CapabilityProvenanceResult | null;
}>) {
  return (
    <details className="coding-provenance" data-capability-provenance>
      <summary>Traccia origine funzionalità</summary>
      <form className="final-fusion__toolbar-line" onSubmit={onSubmit}>
        <input
          type="text"
          aria-label="Cerca funzionalità o spec"
          value={queryText}
          onChange={(event) => onQueryChange(event.target.value)}
          placeholder="Es. 402, runtime-estimate, relay_monitor…"
          maxLength={200}
        />
        <button type="submit" disabled={loading || !queryText.trim()}>
          {loading ? "Ricerca…" : "Traccia"}
        </button>
      </form>
      {error ? (
        <div className="final-fusion__source-empty" role="status">
          <strong>Tracciamento non riuscito</strong>
          <span>{error}</span>
        </div>
      ) : null}
      {result ? (
        <div className="coding-provenance__result">
          <div className="coding-provenance__head">
            <span className="coding-provenance__verdict" data-provenance-verdict={result.verdict}>
              {VERDICT_LABELS[result.verdict] ?? result.verdict}
            </span>
          </div>
          <p className="coding-provenance__summary" data-provenance-summary>
            {result.summary}
          </p>
          {result.last_change ? (
            <div className="coding-provenance__last-change">
              <strong>Ultima modifica:</strong>{" "}
              <code>{result.last_change.short_sha}</code> · {result.last_change.subject}
              {result.last_change.pr_numbers.length
                ? ` (${result.last_change.pr_numbers.map((pr) => `#${pr}`).join(", ")})`
                : ""}
            </div>
          ) : null}
          {result.specs.length ? (
            <div className="coding-provenance__section">
              <strong>Spec / STATUS ({result.specs.length})</strong>
              <ul>
                {result.specs.map((spec) => (
                  <li key={spec.spec_id}>
                    <code>{spec.spec_id}</code> · {spec.title} · <span>{spec.status}</span>
                    {spec.prs.length ? ` (${spec.prs.map((pr) => `#${pr}`).join(", ")})` : ""}
                    {spec.spec_path ? ` · ${spec.spec_path}` : ""}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          {result.ui_matches.length ? (
            <div className="coding-provenance__section">
              <strong>Registrazione UI ({result.ui_matches.length})</strong>
              <ul>
                {result.ui_matches.map((match) => (
                  <li key={`${match.path}:${match.line}`}>
                    <code>{match.path}:{match.line}</code> · {match.kind}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          {result.backend_matches.length ? (
            <div className="coding-provenance__section">
              <strong>Moduli backend ({result.backend_matches.length})</strong>
              <ul>
                {result.backend_matches.map((match) => (
                  <li key={`${match.path}:${match.line}`}>
                    <code>{match.path}:{match.line}</code> · {match.kind}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      ) : null}
    </details>
  );
}

export default function CapabilityProvenancePanel() {
  const [queryText, setQueryText] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<CapabilityProvenanceResult | null>(null);

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    const trimmed = queryText.trim();
    if (!trimmed) return;
    setLoading(true);
    setError(null);
    try {
      const payload = await readCapabilityProvenance(trimmed);
      setResult(payload);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
      setResult(null);
    } finally {
      setLoading(false);
    }
  };

  return (
    <CapabilityProvenanceView
      queryText={queryText}
      onQueryChange={setQueryText}
      onSubmit={(event) => void handleSubmit(event)}
      loading={loading}
      error={error}
      result={result}
    />
  );
}
