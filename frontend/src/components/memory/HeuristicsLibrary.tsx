import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchEngineeringHeuristics,
  type EngineeringHeuristicItem,
} from "../../api/consult";

const DOMAIN_OPTIONS = [
  { value: "all", label: "Tutti" },
  { value: "process", label: "process" },
  { value: "cfd", label: "cfd" },
  { value: "cad", label: "cad" },
  { value: "economics", label: "economics" },
  { value: "general", label: "general" },
] as const;

type Props = Readonly<{
  workspaceId: string | null;
}>;

export default function HeuristicsLibrary({ workspaceId }: Props) {
  const [isOpen, setIsOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [domain, setDomain] = useState("all");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [items, setItems] = useState<EngineeringHeuristicItem[]>([]);
  const requestSeqRef = useRef(0);

  const loadHeuristics = useCallback(
    (nextQuery: string, nextDomain: string, nextWorkspaceId: string | null) => {
      const seq = ++requestSeqRef.current;
      setLoading(true);
      setError(null);
      void fetchEngineeringHeuristics({
        query: nextQuery,
        domain: nextDomain,
        workspaceId: nextWorkspaceId,
        limit: 8,
      })
        .then((response) => {
          if (requestSeqRef.current !== seq) return;
          setItems(response.items);
        })
        .catch(() => {
          if (requestSeqRef.current !== seq) return;
          setItems([]);
          setError("Impossibile caricare le euristiche.");
        })
        .finally(() => {
          if (requestSeqRef.current === seq) {
            setLoading(false);
          }
        });
    },
    [],
  );

  useEffect(() => {
    if (!isOpen) return;
    loadHeuristics(query, domain, workspaceId);
  }, [isOpen, query, domain, workspaceId, loadHeuristics]);

  return (
    <details
      className="memory-search__heuristics"
      open={isOpen}
      onToggle={(event) => setIsOpen(event.currentTarget.open)}
    >
      <summary>Libreria di euristiche</summary>
      <div className="memory-search__heuristics-controls">
        <label htmlFor="heuristics-query">Cerca per situazione</label>
        <input
          id="heuristics-query"
          type="text"
          value={query}
          placeholder="Es. model choice, balance closure, dimensionless..."
          onChange={(event) => setQuery(event.target.value)}
        />
        <label htmlFor="heuristics-domain">Dominio</label>
        <select
          id="heuristics-domain"
          aria-label="Dominio euristiche"
          value={domain}
          onChange={(event) => setDomain(event.target.value)}
        >
          {DOMAIN_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
        <button
          type="button"
          onClick={() => loadHeuristics(query, domain, workspaceId)}
          disabled={loading}
        >
          {loading ? "Ricerca in corso…" : "Cerca euristiche"}
        </button>
      </div>

      {error && (
        <p className="memory-search__error" role="alert">
          {error}
        </p>
      )}

      {!loading && !error && items.length === 0 ? (
        <p className="memory-search__empty">Nessuna euristica corrispondente.</p>
      ) : (
        <ul className="memory-search__heuristics-list">
          {items.map((item) => (
            <li key={item.id} className="memory-search__heuristics-item">
              <article className="memory-search__card">
                <header className="memory-search__item-header">
                  <span className="memory-search__owner">
                    {item.source === "builtin" ? "Metodo" : "Consulto salvato"}
                  </span>
                  <strong className="memory-search__title">{item.title}</strong>
                  <span className="memory-search__location">{item.domain}</span>
                </header>
                <p className="memory-search__excerpt">{item.summary}</p>
                {item.checklist.length > 0 && (
                  <ul className="memory-search__heuristics-checklist">
                    {item.checklist.map((step, index) => (
                      <li key={index}>{step}</li>
                    ))}
                  </ul>
                )}
              </article>
            </li>
          ))}
        </ul>
      )}
    </details>
  );
}
