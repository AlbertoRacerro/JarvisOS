// The Process unit behind a Design component, with the CFD links of its draft (specs 229 and 505).
import { useEffect, useMemo, useState } from "react";
import { DESIGN_CFD_CHANGED_EVENT } from "../api/designProject";
import { getDraft, type CfdBinding, type DraftObject } from "../api/processDraft";
import type { CfdNoteLink } from "../components/process/cfdBindingLogic";

type Read = {
  token: object; source: string; unit: DraftObject | null; revision: string | null; links: CfdBinding[];
  error: string | null; failed: boolean;
};

/**
 * Reads again when the Parameters node is shown or hidden, after `changes` moves and after a stored CFD or mesh setup.
 * A link's currency is only claimed by the read asked for last: until it answers, or if it fails, the link is `unread`.
 */
export function useProcessSource({ workspaceId, draftId, unitId, shown, changes }: Readonly<{
  workspaceId?: string; draftId?: string | null; unitId?: string | null; shown: boolean; changes: number;
}>): { unit: DraftObject | null; revision: string | null; links: CfdNoteLink[]; error: string | null } {
  const source = workspaceId && draftId && unitId ? JSON.stringify([workspaceId, draftId, unitId]) : null;
  const [stored, setStored] = useState(0);
  const [read, setRead] = useState<Read | null>(null);
  useEffect(() => {
    const onStored = () => setStored((value) => value + 1);
    window.addEventListener(DESIGN_CFD_CHANGED_EVENT, onStored);
    return () => window.removeEventListener(DESIGN_CFD_CHANGED_EVENT, onStored);
  }, []);
  const token = useMemo(() => ({}), [source, shown, changes, stored]);
  useEffect(() => {
    if (!source) return;
    let live = true;
    void getDraft(workspaceId!, draftId!).then((process) => {
      if (!live) return;
      const unit = process.objects.find((item) => item.id === unitId && item.kind === "unit") ?? null;
      setRead({ token, source, unit, revision: process.revision, links: process.cfd_bindings ?? [],
        error: unit ? null : "The source Process unit is no longer in this draft.", failed: false });
    }).catch((cause: unknown) => {
      if (!live) return;
      setRead((previous) => {
        const last = previous?.source === source ? previous : null;
        return { token, source, unit: last?.unit ?? null, revision: null, links: last?.links ?? [],
          error: cause instanceof Error ? cause.message : "Process source is unavailable.", failed: true };
      });
    });
    return () => { live = false; };
  }, [token]); // eslint-disable-line react-hooks/exhaustive-deps
  const last = read && read.source === source ? read : null;
  if (!last) return { unit: null, revision: null, links: [], error: null };
  const unread = last.token !== token ? "pending" as const : last.failed ? "failed" as const : undefined;
  return {
    unit: last.unit, revision: last.revision, error: unread === "pending" ? null : last.error,
    links: unread ? last.links.map((link) => ({ ...link, unread })) : last.links,
  };
}
