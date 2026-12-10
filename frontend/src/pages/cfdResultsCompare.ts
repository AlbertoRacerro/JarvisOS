// CFD results comparison: which runs a component has, how each reads as a status, and which are shown by default.
// Pure helpers so the selection rules are tested without rendering.
import type { NodeBadge } from "../components/design/designNodeStatus";

type CoverageLike = Readonly<{ state: string; reason: string | null; scope: { physics: { regime: string } } | null;
  entries: readonly { category: string; label: string; status: string }[] }>;
type RunLike = Readonly<{ run_id: string; state: string; queued_at: string; finished_at?: string; quality?: { label: string; reasons: readonly string[]; checks?: readonly { id: string; status: string }[]; coverage?: CoverageLike } }>;

const ACTIVE = new Set(["queued", "running", "stopping"]);
const FAILED = new Set(["failed", "refused", "interrupted"]);
const when = (run: RunLike) => { const time = Date.parse(run.finished_at ?? run.queued_at); return Number.isNaN(time) ? 0 : time; };

/** Newest first; the server order is kept for runs without a readable time. */
export function newestFirst<T extends RunLike>(runs: readonly T[]): T[] {
  return runs.map((run, index) => ({ run, index })).sort((a, b) => when(b.run) - when(a.run) || a.index - b.index).map((item) => item.run);
}

/** A finished run whose residual target was not met: its values are a last iterate, not a converged result. */
export function notConverged(run: RunLike): boolean {
  return run.state === "finished" && Boolean(run.quality?.checks?.some((c) => c.id === "residual_convergence" && c.status === "fail"));
}

/**
 * Spec 470: the persistent physical-scope label of a run's values, or `null` when the server sent no coverage.
 * A known scope names the narrow study and what it leaves out; an unknown one says why it cannot be stated.
 */
export function coverageLabel(run: RunLike): string | null {
  const coverage = run.quality?.coverage;
  if (!coverage) return null;
  if (coverage.state !== "known" || !coverage.scope) return `Coverage unknown: ${coverage.reason ?? "no reason recorded"}`;
  const regime = coverage.scope.physics.regime === "laminar" ? "laminar" : "turbulent";
  const skipped = coverage.entries.filter((entry) => entry.category === "unmodelled_physics" && entry.status === "skipped").map((entry) => entry.label);
  return `Scope: one straight smooth tube bore, single-phase steady incompressible ${regime} flow`
    + (skipped.length ? ` · not modelled: ${skipped.join(", ")}` : "") + " · rest of the component not covered";
}

/** Numerical convergence and physical coverage, as two separate statements. */
function coverageWord(run: RunLike): string {
  const coverage = run.quality?.coverage;
  return !coverage ? "" : coverage.state === "known" ? " · scope: smooth tube bore only" : " · coverage unknown";
}

/** One status word per run; the raw state stays in the tooltip. */
export function runBadge(run: RunLike): NodeBadge {
  if (run.state === "finished") {
    const quality = run.quality;
    const converged = quality?.checks?.some((c) => c.id === "residual_convergence" && c.status === "pass") ? " · converged" : "";
    if (quality?.label === "not_usable") return { state: "failed", detail: `Finished · ${quality.reasons[0] ?? "not reliable"}${coverageWord(run)}` };
    if (quality?.label === "usable_with_warnings") return { state: "ready", detail: `Finished · converged · mesh independence not studied${coverageWord(run)}` };
    if (quality?.label === "usable") return { state: "ready", detail: `Finished · converged${coverageWord(run)}` };
    return { state: "ready", detail: `Finished${quality?.coverage ? converged : ""}${coverageWord(run)}` };
  }
  if (ACTIVE.has(run.state)) return { state: "running", detail: run.state };
  if (FAILED.has(run.state)) return { state: "failed", detail: run.state };
  return { state: "empty", detail: run.state };
}

/** By default the latest finished run is compared; without one, the latest run. */
export function defaultCompareSelection(runs: readonly RunLike[]): string[] {
  const ordered = newestFirst(runs);
  const pick = ordered.find((run) => run.state === "finished") ?? ordered[0];
  return pick ? [pick.run_id] : [];
}

/** The runs shown, in list order: the operator's choice once made, otherwise the default; unknown ids are dropped. */
export function comparedRuns<T extends RunLike>(runs: readonly T[], chosen: readonly string[] | null): T[] {
  const ids = new Set(chosen ?? defaultCompareSelection(runs));
  return newestFirst(runs).filter((run) => ids.has(run.run_id));
}

/** Toggle one run in the comparison, starting from what is shown now. */
export function toggleCompared(runs: readonly RunLike[], chosen: readonly string[] | null, runId: string): string[] {
  const current = comparedRuns(runs, chosen).map((run) => run.run_id);
  return current.includes(runId) ? current.filter((id) => id !== runId) : [...current, runId];
}
