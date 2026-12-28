import type { ReactNode } from "react";
import type { ResultsState, UnitResult } from "../../api/processDraft";
import {
  BALANCE_FIELDS, branchExplanation, formatReported, formatSig, gasTransferWords, growthVersusDilution, nSourceNote, pbrFailureHeading,
  pinDescription, prettyUnits, severityWord,
} from "./pbrLogic";
import { firstSentence } from "./resultsLayout";
import { Empty, StatusLine } from "./RunResults";

export type PbrFailure = { code: string | null; message: string };

const GROUPS: Array<{ title: string; keys: string[] }> = [
  { title: "Tempo di residenza", keys: ["hrt_d", "volume_m3", "volumetric_flow_m3_h", "dilution_h"] },
  { title: "Circolazione interna", keys: ["circulation_flow_m3_h", "pass_transit_time_s", "circulation_to_throughflow_ratio"] },
  { title: "Coltura", keys: ["biomass_mean", "volumetric_productivity", "net_biomass_production", "outlet_biomass_throughput"] },
  { title: "Azoto, ossigeno e luce", keys: ["nitrogen_mean", "nitrogen_min", "oxygen_mean", "oxygen_max", "oxygen_saturation_ratio_max", "oxygen_gas_transfer", "optical_depth_max"] },
  { title: "Idraulica", keys: ["reynolds_number", "pressure_drop", "pumping_power"] },
];
const SHOWN_ELSEWHERE = new Set(["lambda_h"]);
const LABEL_OVERRIDES: Record<string, string> = {
  dilution_h: "Tasso di diluizione D (base ingresso processo)",
  hrt_d: "Tempo di residenza idraulico (base ingresso processo)",
  volumetric_flow_m3_h: "Portata volumetrica Q (base ingresso processo)",
};
const humanKey = (key: string) => key.replace(/_/g, " ").replace(/^./, (letter) => letter.toUpperCase());

function Rows({ result, keys }: { result: UnitResult; keys: string[] }) {
  const rows = keys.filter((key) => result.reported[key] !== undefined);
  if (!rows.length) return null;
  return <dl className="pbr-rows">{rows.map((key) => <div key={key}><dt>{LABEL_OVERRIDES[key] ?? result.reported[key].label ?? humanKey(key)}</dt><dd>{formatReported(key, result.reported[key])}</dd></div>)}</dl>;
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return <section className="pbr-section" aria-label={title}><h5>{title}</h5>{children}</section>;
}

export default function PbrResults({ result, results, failure }: {
  result: UnitResult | undefined; results: ResultsState; failure: PbrFailure | null;
}) {
  const stale = results.state === "stale";
  const reported = result?.reported ?? {};
  const known = new Set([...GROUPS.flatMap((group) => group.keys), ...SHOWN_ELSEWHERE]);
  const other = Object.keys(reported).filter((key) => !known.has(key));
  const lambda = reported.lambda_h?.value;
  const dilution = reported.dilution_h?.value;
  const gas = reported.oxygen_gas_transfer;
  return <section className={`pbr-results${stale ? " is-stale" : ""}`} aria-label="Risultati · Jarvis">
    <h4>Risultati · Jarvis{stale ? " (non aggiornati)" : ""}</h4>
    {/* The run panel holds the full engine text; here one sentence, the rest and the code in the tooltip. */}
    {failure && <div className="pbr-failure" role="alert" title={`${failure.code ? `${failure.code}: ` : ""}${failure.message}`}>
      <strong>{pbrFailureHeading(failure.code)}</strong>
      <p>{firstSentence(failure.message)}</p>
    </div>}
    {stale && <p className="pbr-note pbr-note--warning" role="status">I dati sono cambiati dopo questa simulazione. I valori sotto descrivono la simulazione precedente, non la bozza attuale.</p>}
    {/* Before a result the same sections show their rows with `empty` values under one status line. */}
    {!result && <>
      {!failure && <StatusLine tone="idle">{results.state === "none" ? "Nessuna simulazione eseguita" : "Nessun risultato per questa unità"}</StatusLine>}
      <Section title="Regime stazionario"><dl className="pbr-rows"><div><dt>Ramo</dt><dd><Empty /></dd></div></dl></Section>
      {GROUPS.map((group) => <Section key={group.title} title={group.title}>
        <dl className="pbr-rows">{group.keys.map((key) => <div key={key}><dt>{LABEL_OVERRIDES[key] ?? humanKey(key)}</dt><dd><Empty /></dd></div>)}</dl>
      </Section>)}
    </>}
    {result && <>
      {result.fidelity && <p className="pbr-fidelity"><strong>Fedeltà</strong> {result.fidelity}</p>}
      {result.model_pin && <p className="pbr-provenance" title={`Id scheda ${result.model_pin.card_id}, digest ${result.model_pin.card_digest}; id set parametri ${result.model_pin.set_id ?? "sconosciuto"}, digest ${result.model_pin.set_digest ?? "sconosciuto"}`}>
        <strong>Modello biologico</strong> {pinDescription(result.model_pin)}<br />{nSourceNote(result.model_pin.n_source)}</p>}
      <Section title="Regime stazionario">
        {result.branch === "washout" || result.branch === "productive" ? <>
          <p><strong className={`pbr-branch pbr-branch--${result.branch}`}>{result.branch === "washout" ? "Dilavamento (washout)" : "Produttivo"}</strong></p>
          <p>{branchExplanation(result.branch, result.numerics?.coexistence_with_washout, result.numerics?.inhibitory_self_shading)}</p>
        </> : <dl className="pbr-rows"><div><dt>Ramo</dt><dd><Empty /></dd></div></dl>}
        {typeof lambda === "number" && typeof dilution === "number" && <>
          <dl className="pbr-rows">
            <div><dt>{reported.lambda_h.label ?? "Tasso di crescita coltura sottile Λ"}</dt><dd>{formatSig(lambda)} {prettyUnits(reported.lambda_h.units ?? "1/h")}</dd></div>
            <div><dt>{LABEL_OVERRIDES.dilution_h}</dt><dd>{formatSig(dilution)} {prettyUnits(reported.dilution_h?.units ?? "1/h")}</dd></div>
          </dl>
          <p>{growthVersusDilution(lambda, dilution, result.numerics?.inhibitory_self_shading, result.branch)}</p></>}
      </Section>
      {GROUPS.map((group) => {
        const keys = group.keys.filter((key) => key !== "dilution_h" || typeof lambda !== "number");
        if (!keys.some((key) => reported[key] !== undefined)) return null;
        return <Section key={group.title} title={group.title}>
          <Rows result={result} keys={keys} />
          {group.title === "Azoto, ossigeno e luce" && gas && <p>{gasTransferWords(gas.value)}</p>}
        </Section>;
      })}
      {other.length > 0 && <Section title="Altri valori riportati"><Rows result={result} keys={other} /></Section>}
      {result.unit_balances && Object.keys(result.unit_balances).length > 0 && <Section title="Bilanci di unità">
        <p className="draft-hint">Il residuo deve restare entro la tolleranza più il margine di generazione dichiarato.</p>
        <ul className="pbr-balances">{Object.entries(result.unit_balances).map(([field, row]) => {
          const unit = prettyUnits(row.unit);
          return <li key={field} className={row.passed ? "is-ok" : "is-bad"}>
            <strong>{BALANCE_FIELDS[field] ?? humanKey(field)}</strong> <span className="pbr-chip pbr-chip--plain">{row.passed ? "chiude" : "non chiude"}</span>
            <dl className="pbr-rows">
              <div><dt>Ingresso / uscita</dt><dd>{formatSig(row.in)} / {formatSig(row.out)} {unit}</dd></div>
              <div><dt>Generato</dt><dd>{formatSig(row.generated ?? 0)} {unit}</dd></div>
              <div><dt>Residuo</dt><dd>{formatSig(row.residual)} {unit}</dd></div>
              <div><dt>Tolleranza</dt><dd>{formatSig(row.tolerance)} {unit}</dd></div>
              <div><dt>Margine di generazione</dt><dd>{formatSig(row.generation_allowance ?? 0)} {unit}</dd></div>
            </dl></li>;
        })}</ul>
      </Section>}
      {result.numerics && <details className="pbr-numerics"><summary>Dettagli numerici</summary>
        <dl className="pbr-rows">
          {result.numerics.map_evaluations !== undefined && <div><dt>Valutazioni mappa</dt><dd>{result.numerics.map_evaluations}</dd></div>}
          {result.numerics.bracket && <div><dt>Intervallo radice</dt><dd>{formatSig(result.numerics.bracket.value[0])} a {formatSig(result.numerics.bracket.value[1])} {prettyUnits(result.numerics.bracket.units)}</dd></div>}
          {Object.entries(result.numerics.periodicity ?? {}).map(([name, row]) => <div key={name}><dt>Residuo periodicità · {name}</dt>
            <dd>{formatSig(row.residual)} (tolleranza {formatSig(row.tolerance)}) {prettyUnits(row.units)}</dd></div>)}
          {result.numerics.z_identity_max && <div><dt>Errore massimo identità stato conservato</dt><dd>{formatSig(result.numerics.z_identity_max.value)} {prettyUnits(result.numerics.z_identity_max.units)}</dd></div>}
          {result.numerics.scan_interval && <div><dt>Intervallo scansione rami</dt><dd>{formatSig(result.numerics.scan_interval.value[0])}–{formatSig(result.numerics.scan_interval.value[1])} {prettyUnits(result.numerics.scan_interval.units)} ({result.numerics.scan_points ?? "—"} punti)</dd></div>}
          {result.numerics.domain_limit?.kind && <div><dt>Limite dominio ricerca</dt><dd>{result.numerics.domain_limit.kind} ({formatSig(result.numerics.domain_limit.upper_bound_kg_m3)} kg m⁻³)</dd></div>}
          {result.numerics.coexistence_with_washout && <div><dt>Coesistenza con dilavamento</dt><dd>Sì (dipendente dall'inoculo)</dd></div>}
          {(result.numerics.alternative_branches?.length ?? 0) > 0 && <div><dt>Rami stabili alternativi</dt><dd>{result.numerics.alternative_branches!.length}</dd></div>}
          {result.numerics.wall_time_s !== undefined && <div><dt>Tempo di calcolo</dt><dd>{formatSig(result.numerics.wall_time_s)} s</dd></div>}
        </dl></details>}
      {(result.findings?.length ?? 0) > 0 && <Section title="Segnalazioni">
        <ul className="pbr-findings">{result.findings!.map((finding, index) => { const tone = severityWord(finding.severity); return <li key={`${finding.code}-${index}`} className={`pbr-finding pbr-finding--${tone.tone}`}>
          <strong>{tone.text}</strong> {finding.message}<small>{finding.code}</small></li>; })}</ul>
      </Section>}
      {(result.caveats?.length ?? 0) > 0 && <Section title="Avvertenze"><ul className="pbr-caveats">{result.caveats!.map((caveat) => <li key={caveat}>{caveat}</li>)}</ul></Section>}
    </>}
  </section>;
}
