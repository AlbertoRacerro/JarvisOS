import { useEffect, useRef, useState, type FormEvent } from "react";
import { createPortal } from "react-dom";

import { listenForJarvisChange } from "../../app/workspaceActionSurface";
import { StudioApiError } from "../../api/studio";
import {
  createDesignHold,
  deleteDesignHold,
  freezeDesignVersion,
  readDesignGovernance,
  unfreezeDesignVersion,
  updateDesignHold,
  type DesignGovernanceRead,
  type HoldCategory,
} from "../../api/designGovernance";
import {
  AUTO_HOLD_LABEL,
  CATEGORY_LABEL,
  CHANGED_STATUS_LABEL,
  IMPACT_LABEL,
  LEVEL_TONE,
  formatGovNumber,
  formatRelDelta,
  governanceChip,
  verdictLabel,
} from "./governanceLogic";
import DesignDatasheetModal from "./DesignDatasheetModal";
import "./designGovernance.css";

const POLL_MS = 30_000;
const said = (cause: unknown, fallback: string) =>
  cause instanceof StudioApiError && !cause.message.startsWith("Request failed") ? cause.message : fallback;

const CATEGORIES: readonly HoldCategory[] = ["geometry", "process", "material", "solver", "prototype"];

export default function DesignGovernance({
  projectId,
  versionId,
  place,
  selectedComponentId = null,
  selectedComponentName = null,
}: Readonly<{
  projectId: string;
  versionId: string;
  place: string;
  selectedComponentId?: string | null;
  selectedComponentName?: string | null;
}>) {
  const [data, setData] = useState<DesignGovernanceRead | null>(null);
  const [open, setOpen] = useState(false);
  const [datasheetOpen, setDatasheetOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Freeze form state
  const [freezeLabel, setFreezeLabel] = useState("");
  const [freezeNote, setFreezeNote] = useState("");

  // New HOLD form state
  const [title, setTitle] = useState("");
  const [category, setCategory] = useState<HoldCategory>("geometry");
  const [owner, setOwner] = useState("");
  const [impact, setImpact] = useState("");

  // Resolution note per holdId when resolving
  const [noteByHold, setNoteByHold] = useState<Record<string, string>>({});

  const button = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLElement>(null);
  const generation = useRef(0);

  const refresh = async () => {
    const mine = generation.current;
    try {
      const next = await readDesignGovernance(projectId, versionId);
      if (mine === generation.current) {
        setData(next);
        setError(null);
      }
    } catch (cause) {
      if (mine === generation.current && open) setError(said(cause, "JarvisOS non risponde: riprovo da solo"));
    }
  };

  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      if (document.visibilityState === "visible" && live) {
        await refresh();
      }
      if (live) timer = setTimeout(() => void poll(), POLL_MS);
    };
    void poll();
    const stopListen = listenForJarvisChange(() => {
      if (live) void refresh();
    });
    return () => {
      live = false;
      generation.current += 1;
      stopListen();
      if (timer) clearTimeout(timer);
    };
  }, [projectId, versionId, place, open]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (open) panel.current?.focus();
  }, [open]);

  const mutate = async (work: () => Promise<DesignGovernanceRead>, onDone?: () => void) => {
    setBusy(true);
    setError(null);
    generation.current += 1;
    try {
      setData(await work());
      onDone?.();
    } catch (cause) {
      setError(said(cause, "Operazione non salvata: riprova"));
    } finally {
      generation.current += 1;
      setBusy(false);
    }
  };

  const close = () => {
    setOpen(false);
    setError(null);
    button.current?.focus();
  };

  const submitHold = (event: FormEvent) => {
    event.preventDefault();
    const clean = title.trim();
    if (!clean || busy) return;
    void mutate(
      () => createDesignHold(projectId, versionId, { title: clean, category, owner: owner.trim(), impact: impact.trim() }),
      () => {
        setTitle("");
        setOwner("");
        setImpact("");
      },
    );
  };

  const chip = data ? governanceChip(data) : null;

  return (
    <>
      <button
        ref={button}
        type="button"
        className="design-governance__button"
        aria-expanded={open}
        aria-label="Governance del progetto"
        onClick={() => (open ? close() : setOpen(true))}
      >
        Governance
        {chip ? <span data-tone={chip.tone}>{chip.levelShort}</span> : null}
        {chip && chip.openHoldCount > 0 ? (
          <span className="design-governance__holds-chip" title="HOLD aperti">
            {chip.openHoldCount}
          </span>
        ) : null}
      </button>

      {open && button.current
        ? createPortal(
            <aside
              ref={panel}
              tabIndex={-1}
              className="design-governance"
              aria-label="Governance del progetto"
              onKeyDown={(event) => {
                if (event.key === "Escape") {
                  event.stopPropagation();
                  close();
                }
              }}
            >
              <header>
                <h2>Governance</h2>
                <div className="design-governance__header-actions">
                  <button
                    type="button"
                    onClick={() => setDatasheetOpen(true)}
                  >
                    Scheda tecnica
                  </button>
                  <button type="button" onClick={close} aria-label="Chiudi">
                    ×
                  </button>
                </div>
              </header>

              {error ? (
                <p role="alert" className="design-governance__error">
                  {error}
                </p>
              ) : null}

              {data && data.unreadable.length > 0 ? (
                <p role="alert" className="design-governance__error">
                  Fonti non leggibili: {data.unreadable.join(", ")}
                </p>
              ) : null}

              {!data && !error ? (
                <p className="design-governance__meta">Caricamento…</p>
              ) : data ? (
                <>
                  {/* 1. Livello di validazione */}
                  <section className="design-governance__section" aria-label="Livello di validazione">
                    <div className="design-governance__level-head">
                      <h3>Livello di validazione</h3>
                      <span
                        className="design-governance__badge"
                        data-tone={LEVEL_TONE[data.validation_level.level]}
                      >
                        {data.validation_level.label}
                      </span>
                    </div>
                    {data.validation_level.reasons.length > 0 ? (
                      <ul className="design-governance__facts">
                        {data.validation_level.reasons.map((item) => (
                          <li key={item}>{item}</li>
                        ))}
                      </ul>
                    ) : null}
                    {data.validation_level.blockers.length > 0 ? (
                      <>
                        <h4>Per il livello successivo</h4>
                        <ul className="design-governance__facts design-governance__blockers">
                          {data.validation_level.blockers.map((item) => (
                            <li key={item}>{item}</li>
                          ))}
                        </ul>
                      </>
                    ) : null}
                  </section>

                  {/* 2. Congelamento e impatto modifiche */}
                  <section className="design-governance__section" aria-label="Congelamento e impatto modifiche">
                    <h3>Congelamento versione</h3>
                    {data.freeze ? (
                      <>
                        <p className="design-governance__meta">
                          <strong>{data.freeze.label}</strong> · {data.freeze.frozen_at.slice(0, 10)} ·{" "}
                          <code>{data.freeze.snapshot_digest.slice(0, 8)}</code>
                        </p>
                        {data.freeze.note ? <p className="design-governance__meta">{data.freeze.note}</p> : null}
                        {data.change_impact ? (
                          <>
                            <p
                              className="design-governance__impact"
                              data-summary={data.change_impact.impact_summary}
                              role="status"
                            >
                              {IMPACT_LABEL[data.change_impact.impact_summary]}
                            </p>
                            {data.change_impact.changed_numbers.length > 0 ? (
                              <table className="design-governance__table" aria-label="Numeri variati">
                                <thead>
                                  <tr>
                                    <th>Grandezza</th>
                                    <th>Stato</th>
                                    <th>Delta</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {data.change_impact.changed_numbers.map((row) => (
                                    <tr key={row.key}>
                                      <td>
                                        {row.where} · {row.label}
                                        <div className="design-governance__meta">
                                          {formatGovNumber(row.frozen_value, row.unit)} →{" "}
                                          {formatGovNumber(row.current_value, row.unit)}
                                        </div>
                                      </td>
                                      <td>{CHANGED_STATUS_LABEL[row.status]}</td>
                                      <td>{formatRelDelta(row.rel_delta)}</td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            ) : null}
                            {data.change_impact.new_numbers.length > 0 ? (
                              <>
                                <h4>Nuovi numeri dopo il congelamento</h4>
                                <table className="design-governance__table" aria-label="Nuovi numeri">
                                  <thead>
                                    <tr>
                                      <th>Grandezza</th>
                                      <th>Valore</th>
                                    </tr>
                                  </thead>
                                  <tbody>
                                    {data.change_impact.new_numbers.map((row) => (
                                      <tr key={row.key}>
                                        <td>
                                          {row.where} · {row.label}
                                        </td>
                                        <td>{formatGovNumber(row.current_value, row.unit)}</td>
                                      </tr>
                                    ))}
                                  </tbody>
                                </table>
                              </>
                            ) : null}
                            {data.change_impact.requirement_regressions.length > 0 ? (
                              <>
                                <h4>Regressioni requisiti</h4>
                                <ul className="design-governance__facts design-governance__blockers">
                                  {data.change_impact.requirement_regressions.map((reg) => (
                                    <li key={reg.id}>
                                      {reg.label}: {verdictLabel(reg.frozen_verdict)} → {verdictLabel(reg.current_verdict)}
                                    </li>
                                  ))}
                                </ul>
                              </>
                            ) : null}
                          </>
                        ) : null}
                        <div className="design-governance__hold-actions">
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => void mutate(() => unfreezeDesignVersion(projectId, versionId))}
                          >
                            Scongela
                          </button>
                        </div>
                      </>
                    ) : (
                      <div className="design-governance__form">
                        <input
                          value={freezeLabel}
                          maxLength={120}
                          placeholder="Etichetta baseline (facoltativa)"
                          aria-label="Etichetta congelamento"
                          onChange={(event) => setFreezeLabel(event.target.value)}
                        />
                        <input
                          value={freezeNote}
                          maxLength={1000}
                          placeholder="Nota (facoltativa)"
                          aria-label="Nota congelamento"
                          onChange={(event) => setFreezeNote(event.target.value)}
                        />
                        <button
                          type="button"
                          className="design-governance__primary"
                          disabled={busy}
                          onClick={() =>
                            void mutate(
                              () =>
                                freezeDesignVersion(projectId, versionId, {
                                  label: freezeLabel.trim(),
                                  note: freezeNote.trim(),
                                }),
                              () => {
                                setFreezeLabel("");
                                setFreezeNote("");
                              },
                            )
                          }
                        >
                          Congela versione
                        </button>
                      </div>
                    )}
                  </section>

                  {/* 3. Lista HOLD (Cosa manca) */}
                  <section className="design-governance__section" aria-label="Lista HOLD">
                    <h3>Lista HOLD (Cosa manca)</h3>
                    <form className="design-governance__form" onSubmit={submitHold}>
                      <input
                        value={title}
                        maxLength={200}
                        placeholder="Nuovo HOLD: cosa manca?"
                        aria-label="Titolo HOLD"
                        onChange={(event) => setTitle(event.target.value)}
                      />
                      <div className="design-governance__form-row">
                        <select
                          value={category}
                          aria-label="Categoria HOLD"
                          onChange={(event) => setCategory(event.target.value as HoldCategory)}
                        >
                          {CATEGORIES.map((cat) => (
                            <option key={cat} value={cat}>
                              {CATEGORY_LABEL[cat]}
                            </option>
                          ))}
                        </select>
                        <input
                          value={owner}
                          maxLength={120}
                          placeholder="Responsabile"
                          aria-label="Responsabile HOLD"
                          onChange={(event) => setOwner(event.target.value)}
                        />
                      </div>
                      <input
                        value={impact}
                        maxLength={500}
                        placeholder="Impatto (facoltativo)"
                        aria-label="Impatto HOLD"
                        onChange={(event) => setImpact(event.target.value)}
                      />
                      <button
                        type="submit"
                        className="design-governance__primary"
                        disabled={busy || !title.trim()}
                      >
                        Aggiungi HOLD
                      </button>
                    </form>

                    {data.holds.length > 0 ? (
                      <ul className="design-governance__list">
                        {data.holds.map((hold) => (
                          <li key={hold.id} className="design-governance__hold" data-status={hold.status}>
                            <div className="design-governance__hold-head">
                              <strong>{hold.title}</strong>
                              <span className="design-governance__meta">{CATEGORY_LABEL[hold.category]}</span>
                            </div>
                            {hold.owner || hold.impact ? (
                              <div className="design-governance__hold-meta">
                                {[hold.owner && `Resp: ${hold.owner}`, hold.impact].filter(Boolean).join(" · ")}
                              </div>
                            ) : null}
                            {hold.status === "resolved" && hold.resolution_note ? (
                              <div className="design-governance__hold-meta">Chiusura: {hold.resolution_note}</div>
                            ) : null}
                            {hold.status === "open" ? (
                              <input
                                value={noteByHold[hold.id] ?? ""}
                                maxLength={1000}
                                placeholder="Nota di chiusura (facoltativa)"
                                aria-label={`Nota chiusura ${hold.title}`}
                                onChange={(event) =>
                                  setNoteByHold((prev) => ({ ...prev, [hold.id]: event.target.value }))
                                }
                              />
                            ) : null}
                            <div className="design-governance__hold-actions">
                              <button
                                type="button"
                                disabled={busy}
                                onClick={() =>
                                  void mutate(
                                    () =>
                                      updateDesignHold(projectId, versionId, hold.id, {
                                        status: hold.status === "open" ? "resolved" : "open",
                                        resolution_note:
                                          hold.status === "open" ? (noteByHold[hold.id] ?? "").trim() : undefined,
                                      }),
                                    () => {
                                      if (hold.status === "open") {
                                        setNoteByHold((prev) => {
                                          const next = { ...prev };
                                          delete next[hold.id];
                                          return next;
                                        });
                                      }
                                    },
                                  )
                                }
                              >
                                {hold.status === "open" ? "Risolvi" : "Riapri"}
                              </button>
                              <button
                                type="button"
                                disabled={busy}
                                onClick={() => void mutate(() => deleteDesignHold(projectId, versionId, hold.id))}
                              >
                                Elimina
                              </button>
                            </div>
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="design-governance__meta">Nessun HOLD esplicito registrato.</p>
                    )}

                    {data.auto_holds.length > 0 ? (
                      <>
                        <h4>HOLD automatici dai requisiti</h4>
                        <ul className="design-governance__list">
                          {data.auto_holds.map((item) => (
                            <li
                              key={`${item.key}:${item.severity}`}
                              className="design-governance__hold"
                              data-severity={item.severity}
                            >
                              <div className="design-governance__hold-head">
                                <strong>{item.title}</strong>
                                <span className="design-governance__meta">{AUTO_HOLD_LABEL[item.severity]}</span>
                              </div>
                              <div className="design-governance__hold-meta">{item.reason}</div>
                            </li>
                          ))}
                        </ul>
                      </>
                    ) : null}
                  </section>
                </>
              ) : null}
            </aside>,
            button.current.closest(".design-project") ?? document.body,
          )
        : null}

      {datasheetOpen ? (
        <DesignDatasheetModal
          projectId={projectId}
          versionId={versionId}
          selectedComponentId={selectedComponentId}
          selectedComponentName={selectedComponentName}
          onClose={() => setDatasheetOpen(false)}
        />
      ) : null}
    </>
  );
}
