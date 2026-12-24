// A link that names a Design version (spec 505): component ids differ between versions, so that one is activated.
import { useEffect, useRef } from "react";
import type { DesignVersionSet } from "../api/designProject";

export function useLinkedVersion({ requested, projectId, versions, activate, opened, missing }: Readonly<{
  requested: string | null | undefined; projectId: string | null; versions: DesignVersionSet | null;
  activate(versionId: string, expected: string): void; opened(): void; missing(): void;
}>): void {
  const asked = useRef<string | null>(null);
  useEffect(() => {
    if (!requested) { asked.current = null; return; }
    if (!versions || versions.project_id !== projectId) return;
    if (versions.active_version_id === requested) { asked.current = null; opened(); return; }
    if (!versions.versions.some((item) => item.id === requested)) { missing(); return; }
    if (asked.current === requested) return;
    asked.current = requested;
    activate(requested, versions.active_version_id);
  }, [requested, projectId, versions]); // eslint-disable-line react-hooks/exhaustive-deps
}
