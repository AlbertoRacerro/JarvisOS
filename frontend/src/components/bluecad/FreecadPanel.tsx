import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  FreecadApiError,
  applyFreecadEdit,
  applyFreecadSpreadsheetParams,
  getFreecadSpreadsheetParams,
  getFreecadStatus,
  listFreecadDocuments,
  listFreecadObjects,
  listFreecadSpreadsheetHistory,
  listFreecadSpreadsheets,
  previewFreecadEdit,
  previewFreecadSpreadsheetParams,
  API_BASE_URL,
  uploadBluecadFreecadFile,
  listBluecadFreecadReferences,
  addBluecadFreecadReference,
  removeBluecadFreecadReference,
  type BluecadFreecadReference,
  type BluecadFreecadUpload,
  type FreecadEditPreview,
  type FreecadFailedAlias,
  type FreecadInvalidObject,
  type FreecadObject,
  type FreecadSpreadsheet,
  type FreecadSpreadsheetApplyResponse,
  type FreecadSpreadsheetHistoryEntry,
  type FreecadSpreadsheetParam,
  type FreecadSpreadsheetPreviewResponse,
  type FreecadStatus
} from "../../api/client";

type Props = Readonly<{
  workspaceId: string;
  candidateId: string | null;
  freecadRefs: BluecadFreecadReference[];
  onFreecadRefsChange: (references: BluecadFreecadReference[]) => void;
}>;
type Property = { name: string; value: unknown; readOnly: boolean };

const freecadReason: Record<string, string> = {
  FREECAD_BRIDGE_UNAVAILABLE: "Imposta il percorso del python.exe di FreeCAD.",
  FREECAD_BRIDGE_DIGEST_UNCONFIGURED: "Imposta l'impronta SHA-256 del python.exe di FreeCAD.",
  FREECAD_BRIDGE_DIGEST_MISMATCH: "L'impronta del python.exe di FreeCAD è cambiata.",
  FREECAD_ADDON_NOT_RUNNING: "MCP Bridge è spento in FreeCAD. Attiva MCP On e riprova.",
  FREECAD_MCP_UNAUTHORIZED: "FreeCAD ha rifiutato il token MCP. Verifica il file del token.",
  FREECAD_MCP_DECLINED: "Lo script Jarvis è stato rifiutato nella finestra di FreeCAD.",
  FREECAD_MCP_PENDING: "La conferma dello script Jarvis è ancora in attesa in FreeCAD: se la dai ora non modificherà il documento.",
  FREECAD_EDIT_EXPIRED: "La conferma in FreeCAD è arrivata troppo tardi: il documento non è stato modificato.",
  FREECAD_MCP_TOKEN_MISSING: "Manca il file del token MCP FreeCAD.",
  FREECAD_MCP_TOKEN_UNSAFE: "Il file del token MCP è leggibile da altri utenti. Limita i permessi al proprietario.",
  FREECAD_STALE_PREVIEW: "Il valore è cambiato in FreeCAD. Ripeti l'anteprima.",
  FREECAD_ROLLBACK_FAILED: "FreeCAD non ha confermato il ripristino del valore precedente: controlla il documento.",
  FREECAD_BRIDGE_TIMEOUT: "FreeCAD non ha risposto in tempo.",
  FREECAD_DOCUMENT_NOT_FOUND: "Documento FreeCAD non trovato.",
  FREECAD_SHEET_NOT_FOUND: "Foglio Spreadsheet FreeCAD non trovato nel documento.",
  FREECAD_ALIAS_NOT_FOUND: "Alias parametro non trovato nel foglio FreeCAD.",
  FREECAD_INVALID_IDENTIFIER: "Nome FreeCAD non valido.",
  FREECAD_INVALID_EDIT: "Richiesta di modifica parametro non valida.",
  FREECAD_INVALID_EXPRESSION: "Espressione parametro non valida.",
  FREECAD_CROSS_DOCUMENT_REFUSED: "I riferimenti tra documenti FreeCAD (# o <<...>>) non sono consentiti.",
  FREECAD_PROPERTY_UNIT_MISMATCH: "Il nuovo valore deve mantenere la stessa unità di misura.",
  FREECAD_CELL_EVAL_ERROR: "Errore nella valutazione della cella nel foglio FreeCAD.",
  FREECAD_RECOMPUTE_FAILED: "Il ricalcolo del documento FreeCAD non è riuscito.",
};

type FreecadBannerError = {
  message: string;
  code: string | null;
  cause_error_code: string | null;
  invalid_objects: FreecadInvalidObject[];
  failed_aliases: FreecadFailedAlias[];
};

function freecadError(error: Error): string {
  if (error instanceof FreecadApiError) {
    const base = (error.code && freecadReason[error.code]) ?? error.detailMessage ?? error.message;
    const parts = [base];
    if (error.cause_error_code) {
      parts.push(`Causa: ${error.cause_error_code}`);
    }
    if (error.invalid_objects.length > 0) {
      parts.push(`Oggetti non validi: ${error.invalid_objects.map((obj) => `${obj.name} (${obj.state.join(", ")})`).join("; ")}`);
    }
    if (error.failed_aliases.length > 0) {
      parts.push(`Alias falliti: ${error.failed_aliases.map((item) => `${item.alias}: ${item.error_code}`).join("; ")}`);
    }
    return parts.join(" · ");
  }
  return freecadReason[error.message] ?? error.message;
}

function toBannerError(error: Error): FreecadBannerError {
  if (error instanceof FreecadApiError) {
    const code = error.code;
    return {
      message: (code && freecadReason[code]) ?? error.detailMessage ?? error.message,
      code,
      cause_error_code: error.cause_error_code,
      invalid_objects: error.invalid_objects,
      failed_aliases: error.failed_aliases,
    };
  }
  return {
    message: freecadError(error),
    code: null,
    cause_error_code: null,
    invalid_objects: [],
    failed_aliases: [],
  };
}

function FreecadErrorBanner({ error }: Readonly<{ error: FreecadBannerError }>) {
  return (
    <div className="error-banner" role="alert">
      <p>{error.message}</p>
      {(error.code || error.cause_error_code) && (
        <p>
          {error.code && <>Codice: <code>{error.code}</code></>}
          {error.code && error.cause_error_code && " · "}
          {error.cause_error_code && (
            <>Causa: <code>{error.cause_error_code}</code> — {freecadReason[error.cause_error_code] ?? error.cause_error_code}</>
          )}
        </p>
      )}
      {error.invalid_objects.length > 0 && (
        <p>
          Oggetti non validi:{" "}
          {error.invalid_objects.map((obj) => `${obj.name} (${obj.type_id}: ${obj.state.join(", ")})`).join("; ")}
        </p>
      )}
      {error.failed_aliases.length > 0 && (
        <p>
          Alias falliti:{" "}
          {error.failed_aliases.map((item) => `${item.alias}${item.cell ? ` [${item.cell}]` : ""}: ${item.error_code}`).join("; ")}
        </p>
      )}
    </div>
  );
}

function propertiesOf(object: FreecadObject): Property[] {
  const raw = object.Properties ?? object.properties ?? {};
  return Object.entries(raw).map(([name, entry]) => {
    if (entry && typeof entry === "object" && !Array.isArray(entry) && ("value" in entry || "Value" in entry)) {
      const record = entry as Record<string, unknown>;
      return { name, value: record.value ?? record.Value, readOnly: Boolean(record.read_only ?? record.readonly ?? record.ReadOnly) };
    }
    return { name, value: entry, readOnly: false };
  });
}

function display(value: unknown): string {
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value) ?? "";
}

function displayValueWithUnit(value: unknown, unit: string | null | undefined): string {
  if (value === null || value === undefined) return "—";
  const text = display(value);
  return unit ? `${text} ${unit}` : text;
}

function parseValue(raw: string, old: unknown): unknown {
  if (typeof old === "boolean") return raw === "true";
  if (typeof old === "number") return Number(raw);
  return raw;
}

function draftMapFromParams(parameters: FreecadSpreadsheetParam[]): Record<string, string> {
  const next: Record<string, string> = {};
  for (const item of parameters) {
    next[item.alias] = item.expression;
  }
  return next;
}

export default function FreecadPanel({ workspaceId, candidateId, freecadRefs, onFreecadRefsChange }: Props) {
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState<FreecadStatus | null>(null);
  const [documents, setDocuments] = useState<string[]>([]);
  const [document, setDocument] = useState("");
  const [objects, setObjects] = useState<FreecadObject[]>([]);
  const [objectName, setObjectName] = useState("");
  const [propertyName, setPropertyName] = useState("");
  const [value, setValue] = useState("");
  const [preview, setPreview] = useState<FreecadEditPreview | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [freecadUpload, setFreecadUpload] = useState<BluecadFreecadUpload | null>(null);
  const [freecadObjectName, setFreecadObjectName] = useState("");

  const [spreadsheets, setSpreadsheets] = useState<FreecadSpreadsheet[]>([]);
  const [sheetName, setSheetName] = useState("");
  const [sheetParams, setSheetParams] = useState<FreecadSpreadsheetParam[]>([]);
  const [snapshotDigest, setSnapshotDigest] = useState<string | null>(null);
  const [draftExpressions, setDraftExpressions] = useState<Record<string, string>>({});
  const [sheetPreview, setSheetPreview] = useState<FreecadSpreadsheetPreviewResponse | null>(null);
  const [sheetResult, setSheetResult] = useState<FreecadSpreadsheetApplyResponse | null>(null);
  const [sheetError, setSheetError] = useState<FreecadBannerError | null>(null);
  const [history, setHistory] = useState<FreecadSpreadsheetHistoryEntry[]>([]);
  const previewSeqRef = useRef(0);
  const activePreviewSeqRef = useRef(0);

  const selectedObject = objects.find((item) => item.Name === objectName);
  const properties = useMemo(() => selectedObject ? propertiesOf(selectedObject) : [], [selectedObject]);
  const selectedProperty = properties.find((item) => item.name === propertyName);

  const pendingEdits = useMemo(() => {
    return sheetParams
      .filter((param) => (draftExpressions[param.alias] ?? param.expression) !== param.expression)
      .map((param) => ({
        alias: param.alias,
        expected_expression: param.expression,
        expression: draftExpressions[param.alias] ?? param.expression
      }));
  }, [sheetParams, draftExpressions]);

  const previewMatchesDraft = useMemo(() => {
    if (!sheetPreview) return false;
    if (sheetPreview.document !== document || sheetPreview.sheet !== sheetName) return false;
    if (sheetPreview.edits.length === 0 || sheetPreview.edits.length !== pendingEdits.length) return false;
    const previewByAlias = new Map(sheetPreview.edits.map((item) => [item.alias, item]));
    return pendingEdits.every((pending) => {
      const previewed = previewByAlias.get(pending.alias);
      return (
        previewed !== undefined
        && previewed.new_expression === pending.expression
        && previewed.old_expression === pending.expected_expression
      );
    });
  }, [sheetPreview, document, sheetName, pendingEdits]);

  const loadHistory = useCallback(() => {
    if (!workspaceId) return Promise.resolve();
    return listFreecadSpreadsheetHistory(workspaceId)
      .then(setHistory)
      .catch(() => undefined);
  }, [workspaceId]);

  const loadSheetParameters = useCallback((doc: string, sheet: string) => {
    previewSeqRef.current += 1;
    if (!workspaceId || !doc || !sheet) {
      setSheetParams([]);
      setSnapshotDigest(null);
      setDraftExpressions({});
      return Promise.resolve();
    }
    return getFreecadSpreadsheetParams(workspaceId, doc, sheet).then((next) => {
      setSheetParams(next.parameters);
      setSnapshotDigest(next.snapshot_digest);
      setDraftExpressions(draftMapFromParams(next.parameters));
      setSheetPreview(null);
      setSheetError(null);
    });
  }, [workspaceId]);

  useEffect(() => {
    if (!selectedProperty) return;
    setValue(display(selectedProperty.value));
    setPreview(null);
  }, [propertyName, selectedProperty]);

  useEffect(() => {
    if (!open || !workspaceId) return;
    setMessage(null);
    setStatus(null);
    setSheetError(null);
    void loadHistory();
    void getFreecadStatus(workspaceId).then((next) => {
      setStatus(next);
      if (next.connected) return listFreecadDocuments(workspaceId);
      return [];
    }).then((next) => {
      setDocuments(next);
      setDocument(next[0] ?? "");
    }).catch((error: Error) => setMessage(freecadError(error)));
  }, [open, workspaceId, loadHistory]);

  useEffect(() => {
    previewSeqRef.current += 1;
    if (!document) {
      setObjects([]);
      setSpreadsheets([]);
      setSheetName("");
      setSheetParams([]);
      setSnapshotDigest(null);
      setDraftExpressions({});
      setSheetPreview(null);
      return;
    }
    void listFreecadObjects(workspaceId, document).then((next) => {
      setObjects(next);
      setObjectName(next[0]?.Name ?? "");
    }).catch((error: Error) => setMessage(freecadError(error)));
    void listFreecadSpreadsheets(workspaceId, document).then((next) => {
      setSpreadsheets(next);
      setSheetName(next[0]?.Name ?? "");
      setSheetPreview(null);
      setSheetResult(null);
      setSheetError(null);
    }).catch((error: Error) => setSheetError(toBannerError(error)));
  }, [document, workspaceId]);

  useEffect(() => {
    previewSeqRef.current += 1;
    if (!document || !sheetName) {
      setSheetParams([]);
      setSnapshotDigest(null);
      setDraftExpressions({});
      setSheetPreview(null);
      return;
    }
    void loadSheetParameters(document, sheetName).catch((error: Error) => setSheetError(toBannerError(error)));
  }, [document, sheetName, loadSheetParameters]);

  useEffect(() => {
    setPropertyName(properties.find((item) => !item.readOnly)?.name ?? "");
  }, [properties]);

  const editPayload = () => ({
    document,
    object: objectName,
    property: propertyName,
    value: parseValue(value, selectedProperty?.value)
  });
  const onPreview = () => {
    setBusy(true);
    void previewFreecadEdit(workspaceId, editPayload()).then((next) => {
      setPreview(next);
      setMessage(null);
    }).catch((error: Error) => setMessage(freecadError(error))).finally(() => setBusy(false));
  };
  const onApply = () => {
    if (!preview || !window.confirm("Confermi l'applicazione della modifica in FreeCAD?")) return;
    setBusy(true);
    void applyFreecadEdit(workspaceId, { ...editPayload(), old_value: preview.old_value }).then((next) => {
      setMessage(next.document_unchanged ? "Il documento non è stato modificato."
        : next.outcome.success === true ? `Valore aggiornato: ${display(next.new_value)}`
          : (next.message ?? "FreeCAD non ha confermato l'esito: controlla il documento."));
      setPreview(null);
      return listFreecadObjects(workspaceId, document).then(setObjects);
    }).catch((error: Error) => setMessage(freecadError(error))).finally(() => setBusy(false));
  };

  const onDraftChange = (alias: string, nextExpr: string) => {
    previewSeqRef.current += 1;
    setDraftExpressions((current) => ({ ...current, [alias]: nextExpr }));
    setSheetPreview(null);
    setSheetResult(null);
    setSheetError(null);
  };

  const onPreviewParams = () => {
    if (!document || !sheetName || pendingEdits.length === 0) return;
    const seq = ++previewSeqRef.current;
    activePreviewSeqRef.current = seq;
    setBusy(true);
    setSheetError(null);
    setSheetResult(null);
    void previewFreecadSpreadsheetParams(workspaceId, {
      document,
      sheet: sheetName,
      edits: pendingEdits.map(({ alias, expression }) => ({ alias, expression }))
    }).then((next) => {
      if (seq !== previewSeqRef.current) return;
      setSheetPreview(next);
      setSnapshotDigest(next.snapshot_digest);
    }).catch((error: Error) => {
      if (seq !== previewSeqRef.current) return;
      setSheetPreview(null);
      setSheetError(toBannerError(error));
    }).finally(() => {
      if (seq === activePreviewSeqRef.current) setBusy(false);
    });
  };

  const onApplyParams = () => {
    if (!document || !sheetName || !sheetPreview || !previewMatchesDraft) return;
    previewSeqRef.current += 1;
    setBusy(true);
    setSheetError(null);
    const edits = sheetPreview.edits.map((item) => ({
      alias: item.alias,
      expected_expression: item.old_expression,
      expression: item.new_expression
    }));
    void applyFreecadSpreadsheetParams(workspaceId, {
      document,
      sheet: sheetName,
      edits,
      snapshot_digest: sheetPreview.snapshot_digest ?? snapshotDigest
    }).then(async (next) => {
      setSheetResult(next);
      setSheetPreview(null);
      if (next.outcome.success) {
        await loadSheetParameters(document, sheetName);
      } else {
        setDraftExpressions(draftMapFromParams(sheetParams));
      }
      await loadHistory();
    }).catch(async (error: Error) => {
      const errorCode = error instanceof FreecadApiError ? error.code : error.message;
      setSheetError(toBannerError(error));
      if (errorCode === "FREECAD_STALE_PREVIEW") {
        setSheetPreview(null);
        await loadSheetParameters(document, sheetName).catch(() => undefined);
      }
      await loadHistory();
    }).finally(() => setBusy(false));
  };

  const onRefreshParams = () => {
    if (!document || !sheetName) return;
    setBusy(true);
    void loadSheetParameters(document, sheetName)
      .then(() => loadHistory())
      .catch((error: Error) => setSheetError(toBannerError(error)))
      .finally(() => setBusy(false));
  };

  const onChooseFile = (file: File | undefined) => {
    if (!file) return;
    setBusy(true);
    void uploadBluecadFreecadFile(workspaceId, file).then((next) => {
      setFreecadUpload(next);
      setFreecadObjectName(next.objects[0]?.name ?? "");
      setMessage(null);
    }).catch((error: Error) => setMessage(error.message)).finally(() => setBusy(false));
  };

  const onAddFreecad = () => {
    if (!candidateId || !freecadUpload || !freecadObjectName) return;
    setBusy(true);
    void addBluecadFreecadReference(workspaceId, candidateId, {
      file_sha256: freecadUpload.file_sha256,
      object_name: freecadObjectName
    }).then(() => listBluecadFreecadReferences(workspaceId, candidateId))
      .then(onFreecadRefsChange)
      .catch((error: Error) => setMessage(error.message))
      .finally(() => setBusy(false));
  };

  const onRemoveFreecad = (reference: BluecadFreecadReference) => {
    setBusy(true);
    void removeBluecadFreecadReference(reference).then(() => {
      if (candidateId) return listBluecadFreecadReferences(workspaceId, candidateId);
      return [];
    }).then(onFreecadRefsChange)
      .catch((error: Error) => setMessage(error.message))
      .finally(() => setBusy(false));
  };

  return <section className="bluecad-freecad" aria-labelledby="freecad-panel-title">
    <button type="button" className="secondary-button" onClick={() => setOpen((current) => !current)} aria-expanded={open}>FreeCAD</button>
    {open && <div className="bluecad-freecad__panel">
      <h2 id="freecad-panel-title">FreeCAD</h2>
      {status && !status.configured && <div role="status"><p>FreeCAD non configurato. {freecadReason[status.code ?? ""]}</p><ol><li>Installa l&apos;add-on MCP Bridge in FreeCAD.</li><li>Genera il token nell&apos;add-on e salvalo in ~/.config/jarvis/freecad_mcp_token con permessi 0600.</li><li>Attiva MCP On in FreeCAD.</li><li>Imposta JARVISOS_FREECAD_PYTHON_PATH e JARVISOS_FREECAD_PYTHON_SHA256 per python.exe.</li></ol></div>}
      {status && status.configured && !status.connected && <p role="status">{freecadReason[status.code ?? ""] ?? "Collegamento MCP FreeCAD non disponibile."}</p>}
      {status?.connected && <p role="status">FreeCAD connesso.</p>}
      <p>In modalità Ask, FreeCAD chiede conferma per ogni script Jarvis: ping, list_documents, get_objects, get_object, edit_object, list_spreadsheets, get_spreadsheet_params, set_spreadsheet_params.</p>
      {message && <p className="error-banner" role="alert">{message}</p>}
      {status?.connected && <label>Documento<select value={document} onChange={(event) => { previewSeqRef.current += 1; setDocument(event.target.value); }}>{documents.map((item) => <option key={item}>{item}</option>)}</select></label>}
      {status?.connected && document && <section className="bluecad-freecad__spreadsheets" aria-labelledby="freecad-params-title">
        <h3 id="freecad-params-title">Parametri nominati (Spreadsheet)</h3>
        {sheetError && <FreecadErrorBanner error={sheetError} />}
        {spreadsheets.length === 0 && !sheetError && <p>Nessun foglio Spreadsheet::Sheet nel documento selezionato.</p>}
        {spreadsheets.length > 0 && <>
          <label>Foglio parametri (Spreadsheet)
            <select value={sheetName} onChange={(event) => { previewSeqRef.current += 1; setSheetName(event.target.value); }}>
              {spreadsheets.map((item) => (
                <option key={item.Name} value={item.Name}>
                  {item.Label || item.Name} ({item.alias_count})
                </option>
              ))}
            </select>
          </label>
          {sheetParams.length === 0 && <p>Nessun parametro con alias nel foglio selezionato.</p>}
          {sheetParams.length > 0 && <>
            <table className="bluecad-table bluecad-freecad__params-table">
              <thead>
                <tr>
                  <th>Alias</th>
                  <th>Cella</th>
                  <th>Espressione</th>
                  <th>Valore calcolato</th>
                  <th>Nuova espressione</th>
                </tr>
              </thead>
              <tbody>
                {sheetParams.map((param) => (
                  <tr key={`${param.alias}:${param.cell}`}>
                    <td><code>{param.alias}</code></td>
                    <td>{param.cell}</td>
                    <td><code>{param.expression || "—"}</code></td>
                    <td>
                      {param.recompute_error
                        ? <span className="bluecad-freecad__cell-error">{freecadReason[param.recompute_error] ?? param.recompute_error}</span>
                        : displayValueWithUnit(param.value, param.unit)}
                    </td>
                    <td>
                      <input
                        aria-label={`Nuova espressione per ${param.alias}`}
                        value={draftExpressions[param.alias] ?? param.expression}
                        onChange={(event) => onDraftChange(param.alias, event.target.value)}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="bluecad-freecad__actions">
              <button
                type="button"
                className="secondary-button"
                onClick={onPreviewParams}
                disabled={busy || pendingEdits.length === 0}
              >
                Anteprima modifiche
              </button>
              <button
                type="button"
                className="primary-button"
                onClick={onApplyParams}
                disabled={busy || !sheetPreview || !previewMatchesDraft}
              >
                Applica e ricalcola
              </button>
              <button
                type="button"
                className="secondary-button"
                onClick={onRefreshParams}
                disabled={busy}
              >
                Aggiorna parametri
              </button>
            </div>
          </>}
          {sheetPreview && <div className="bluecad-freecad__preview" role="status" aria-label="Anteprima modifiche parametri">
            <strong>Anteprima prima/dopo ({sheetPreview.edits.length})</strong>
            <ul>
              {sheetPreview.edits.map((edit) => (
                <li key={edit.alias}>
                  <code>{edit.alias}</code> ({edit.cell}): {edit.old_expression || "—"}
                  {edit.old_value !== null ? ` (${displayValueWithUnit(edit.old_value, edit.unit)})` : ""} → <strong>{edit.new_expression}</strong>
                </li>
              ))}
            </ul>
          </div>}
          {sheetResult && (
            <div
              className={sheetResult.outcome.success ? "bluecad-freecad__result" : "error-banner"}
              role={sheetResult.outcome.success ? "status" : "alert"}
            >
              {sheetResult.outcome.success ? (
                <>
                  <strong>Modifiche applicate e FreeCAD ricalcolato.</strong>
                  <ul>
                    {sheetResult.edits.map((edit) => (
                      <li key={edit.alias}>
                        <code>{edit.alias}</code>: {edit.before_expression} → {edit.after_expression ?? edit.expression}
                        {" "}({displayValueWithUnit(edit.after_value, edit.after_unit)})
                      </li>
                    ))}
                  </ul>
                </>
              ) : (
                <>
                  <strong>
                    {sheetResult.message ?? "Il documento non è stato modificato; il foglio è tornato allo stato precedente."}
                  </strong>
                  {sheetResult.outcome.error_code && (
                    <p>
                      Codice: <code>{sheetResult.outcome.error_code}</code> — {freecadReason[sheetResult.outcome.error_code] ?? sheetResult.outcome.error_code}
                    </p>
                  )}
                  {sheetResult.outcome.cause_error_code && (
                    <p>
                      Causa: <code>{sheetResult.outcome.cause_error_code}</code> — {freecadReason[sheetResult.outcome.cause_error_code] ?? sheetResult.outcome.cause_error_code}
                    </p>
                  )}
                  {sheetResult.invalid_objects.length > 0 && (
                    <p>
                      Oggetti non validi:{" "}
                      {sheetResult.invalid_objects.map((obj) => `${obj.name} (${obj.type_id}: ${obj.state.join(", ")})`).join("; ")}
                    </p>
                  )}
                  {sheetResult.failed_aliases.length > 0 && (
                    <p>
                      Alias falliti:{" "}
                      {sheetResult.failed_aliases.map((item) => `${item.alias}${item.cell ? ` [${item.cell}]` : ""}: ${item.error_code}`).join("; ")}
                    </p>
                  )}
                </>
              )}
            </div>
          )}
        </>}
      </section>}
      <section className="bluecad-freecad__history" aria-labelledby="freecad-history-title">
        <h3 id="freecad-history-title">Storico modifiche parametri</h3>
        {history.length === 0 && <p>Nessuna modifica parametri registrata.</p>}
        {history.length > 0 && (
          <ul className="bluecad-freecad__history-list">
            {history.map((entry) => (
              <li key={entry.id} className="bluecad-freecad__history-item">
                <div className="bluecad-freecad__history-meta">
                  <strong>{entry.document}.{entry.sheet}</strong>
                  <span className={`status-pill bluecad-freecad__source-badge bluecad-freecad__source-badge--${entry.source}`}>
                    {entry.source}
                  </span>
                  <span className="status-pill">{entry.outcome.mutation_outcome}</span>
                  {entry.outcome.error_code && <code>{entry.outcome.error_code}</code>}
                  {entry.outcome.cause_error_code && (
                    <span className="bluecad-freecad__history-cause">
                      Causa: <code>{entry.outcome.cause_error_code}</code>
                    </span>
                  )}
                  <small>{entry.created_at}</small>
                </div>
                <ul>
                  {entry.edits.map((edit) => (
                    <li key={`${entry.id}:${edit.alias}`}>
                      <code>{edit.alias}</code>{edit.cell ? ` (${edit.cell})` : ""}:{" "}
                      {edit.before_expression}
                      {edit.before_value !== null ? ` (${displayValueWithUnit(edit.before_value, edit.before_unit)})` : ""}
                      {" → "}
                      {edit.after_expression ?? edit.expression}
                      {edit.after_value !== null ? ` (${displayValueWithUnit(edit.after_value, edit.after_unit)})` : ""}
                    </li>
                  ))}
                </ul>
                {entry.invalid_objects.length > 0 && (
                  <small>
                    Oggetti non validi: {entry.invalid_objects.map((obj) => `${obj.name} (${obj.state.join(", ")})`).join("; ")}
                  </small>
                )}
                {entry.failed_aliases.length > 0 && (
                  <small>
                    Alias falliti: {entry.failed_aliases.map((item) => `${item.alias}: ${item.error_code}`).join("; ")}
                  </small>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>
      {status?.connected && objects.length > 0 && <div>
        <h3>Oggetti</h3>
        <ul>{objects.map((item) => <li key={item.Name}><strong>{item.Label ?? item.Name}</strong> · {item.TypeId ?? "FreeCAD"}</li>)}</ul>
        {selectedObject && <details>
          <summary>Proprietà di {selectedObject.Label ?? selectedObject.Name}</summary>
          <dl>{properties.map((property) => <div key={property.name}><dt>{property.name}</dt><dd>{display(property.value)}</dd></div>)}</dl>
        </details>}
        <form onSubmit={(event) => { event.preventDefault(); onPreview(); }}>
          <label>Oggetto<select value={objectName} onChange={(event) => setObjectName(event.target.value)}>{objects.map((item) => <option key={item.Name} value={item.Name}>{item.Label ?? item.Name}</option>)}</select></label>
          <label>Proprietà<select value={propertyName} onChange={(event) => setPropertyName(event.target.value)}>{properties.map((item) => <option key={item.name} value={item.name} disabled={item.readOnly}>{item.name}</option>)}</select></label>
          <label>Nuovo valore<input value={value} onChange={(event) => setValue(event.target.value)} /></label>
          <button type="submit" disabled={busy || !selectedProperty || selectedProperty.readOnly}>Anteprima</button>
        </form>
        {preview && <div role="status"><p>Anteprima: {display(preview.old_value)} → {display(preview.new_value)}</p><button type="button" onClick={onApply} disabled={busy}>Applica</button></div>}
      </div>}
      <h3>Parte FreeCAD nella vista</h3>
      {(status?.configured || status?.code?.startsWith("FREECAD_MCP_TOKEN_")) && candidateId && <div>
        <label>Scegli file .FCStd<input type="file" accept=".FCStd" onChange={(event) => onChooseFile(event.target.files?.[0])} /></label>
        {freecadUpload && <div>
          <label>Oggetto FreeCAD<select value={freecadObjectName} onChange={(event) => setFreecadObjectName(event.target.value)}>
            {freecadUpload.objects.map((item) => <option key={item.name} value={item.name}>{item.label || item.name}</option>)}
          </select></label>
          <button type="button" disabled={busy || !freecadObjectName} onClick={onAddFreecad}>Aggiungi alla vista</button>
        </div>}
        {freecadRefs.length === 0 && <p>Nessuna parte FreeCAD nella vista.</p>}
        {freecadRefs.map((reference) => <article key={reference.id} className="bluecad-freecad__reference">
          <strong>{reference.document_file_name}</strong>
          <p>{reference.object_label || reference.object_name}</p>
          <p>{reference.fcstd_sha256.slice(0, 12)} · STEP {reference.step_sha256.slice(0, 12)} · GLB {reference.glb_sha256.slice(0, 12)}</p>
          <p>{reference.valid ? "Valida" : `Non valida: ${reference.finding ?? "artefatto modificato"}`}</p>
          {reference.valid && <p>
            {reference.step_url && <a href={`${API_BASE_URL}${reference.step_url}`}>STEP</a>}
            {reference.stl_url && <> · <a href={`${API_BASE_URL}${reference.stl_url}`}>STL</a></>}
            {reference.three_mf_url && <> · <a href={`${API_BASE_URL}${reference.three_mf_url}`}>3MF</a></>}
          </p>}
          <button type="button" disabled={busy} onClick={() => onRemoveFreecad(reference)}>Rimuovi</button>
        </article>)}
      </div>}
    </div>}
  </section>;
}
