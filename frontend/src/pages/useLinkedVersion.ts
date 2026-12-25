// A link that names a Design version (spec 505): component ids differ between versions, so that one is activated.
import { useEffect, useRef } from "react";
import type { DesignVersionSet } from "../api/designProject";

export function useLinkedVersion({ requested, projectId, versions, activate, opened, missing }: Readonly<{
  requested: string | null | undefined; projectId: string | null; versions: DesignVersionSet | null;
  activate(versionId: string, expected: string): void; opened(): void; missing(): void;
}>): void {
  const asked = useRef<{ version: string; from: string } | null>(null);
  useEffect(() => {
    if (!requested) { asked.current = null; return; }
    if (!versions || versions.project_id !== projectId) return;
    if (versions.active_version_id === requested) { opened(); return; }
    if (!versions.versions.some((item) => item.id === requested)) { missing(); return; }
    if (asked.current?.version === requested) {
      // Refused, and another version was chosen since: that choice ends the link.
      if (asked.current.from !== versions.active_version_id) opened();
      return;
    }
    asked.current = { version: requested, from: versions.active_version_id };
    activate(requested, versions.active_version_id);
  }, [requested, projectId, versions]); // eslint-disable-line react-hooks/exhaustive-deps
}
