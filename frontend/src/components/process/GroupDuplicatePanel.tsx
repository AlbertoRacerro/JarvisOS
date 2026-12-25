import { useEffect, useMemo, useRef, useState } from "react";
import type {
  DraftGroup,
  DraftObject,
  DraftOp,
  DraftRegistry,
  GroupPort,
} from "../../api/processDraft";
import NumericInput from "../ui/NumericInput";

export const MAX_DRAFT_OBJECTS = 60;

export function cascadeNodeCount(k: number): number {
  if (k <= 1) return 0;
  if (k <= 3) return 1;
  const sizes = [0, 1, 2].map((i) => Math.floor(k / 3) + (i < k % 3 ? 1 : 0));
  return 1 + sizes.reduce((acc, s) => acc + cascadeNodeCount(s), 0);
}

export function parallelWiringCounts(branches: number) {
  const splitters = cascadeNodeCount(branches);
  const mixers = splitters;
  const streams = 2 * (branches + splitters - 1);
  return { splitters, mixers, streams, total: splitters + mixers + streams };
}

export function computeDuplicateBudget(
  objects: DraftObject[],
  members: string[],
  entry: GroupPort,
  exit: GroupPort,
  mode: "series" | "parallel",
  copies: number,
): number {
  const memberSet = new Set(members);
  let clonedStreams = 0;
  for (const item of objects) {
    if (item.kind !== "stream") continue;
    const skind = item.type === "EnergyStream" ? "energy" : "material";
    const src = item.source;
    const tgt = item.target;
    const srcIn = Boolean(src && memberSet.has(src.unit));
    const tgtIn = Boolean(tgt && memberSet.has(tgt.unit));
    if (srcIn && tgtIn) {
      clonedStreams += 1;
      continue;
    }
    if (!srcIn && !tgtIn) continue;
    const isEntry = Boolean(tgt && tgt.unit === entry.unit && tgt.port === entry.port && skind === entry.kind);
    const isExit = Boolean(src && src.unit === exit.unit && src.port === exit.port && skind === exit.kind);
    if (isEntry || isExit) continue;
    if ((srcIn && !tgt) || (tgtIn && !src)) {
      clonedStreams += 1;
    }
  }
  const wiring = mode === "series" ? copies : parallelWiringCounts(copies + 1).total;
  return copies * (members.length + clonedStreams) + wiring;
}

type GroupDuplicatePanelProps = {
  objects: DraftObject[];
  groups: Record<string, DraftGroup>;
  registry: DraftRegistry;
  onApply: (ops: DraftOp[]) => Promise<unknown> | void;
};

type PortChoice = { key: string; label: string; ref: GroupPort };

export function GroupDuplicatePanel({ objects, groups, registry, onApply }: GroupDuplicatePanelProps) {
  const units = useMemo(() => objects.filter((item) => item.kind === "unit"), [objects]);
  const unitById = useMemo(() => new Map(units.map((u) => [u.id, u])), [units]);
  const groupList = useMemo(() => Object.values(groups), [groups]);

  const groupedUnitIds = useMemo(() => {
    const ids = new Set<string>();
    for (const grp of groupList) {
      for (const uid of grp.members) ids.add(uid);
    }
    return ids;
  }, [groupList]);

  const [selectedMembers, setSelectedMembers] = useState<string[]>([]);
  const [groupName, setGroupName] = useState("");
  const [entryKey, setEntryKey] = useState("");
  const [exitKey, setExitKey] = useState("");

  const [dupTarget, setDupTarget] = useState("");
  const [dupMode, setDupMode] = useState<"series" | "parallel">("series");
  const [copiesText, setCopiesText] = useState("1");
  const copies = /^\d+$/.test(copiesText.trim()) ? Number.parseInt(copiesText.trim(), 10) : null;

  const specOf = (unit: DraftObject) => {
    if (unit.type === "StudioUnit" && unit.studio) {
      return {
        inlets: unit.studio.contract.inlets.map((p) => p.label),
        outlets: unit.studio.contract.outlets.map((p) => p.label),
        energy_inlets: [] as string[],
        energy_outlets: [] as string[],
        required_inlets: unit.studio.contract.inlets.length,
      };
    }
    return registry.units.find((u) => u.type === unit.type);
  };

  const entryChoices = useMemo<PortChoice[]>(() => {
    const out: PortChoice[] = [];
    for (const uid of selectedMembers) {
      const unit = unitById.get(uid);
      if (!unit) continue;
      const spec = specOf(unit);
      (spec?.inlets ?? []).forEach((label, port) => {
        out.push({ key: `${uid}:material:${port}`, label: `${unit.tag} · ${label}`, ref: { unit: uid, port, kind: "material" } });
      });
      (spec?.energy_inlets ?? []).forEach((label, port) => {
        out.push({ key: `${uid}:energy:${port}`, label: `${unit.tag} · ${label} (energia)`, ref: { unit: uid, port, kind: "energy" } });
      });
    }
    return out;
  }, [selectedMembers, unitById, registry]);

  const exitChoices = useMemo<PortChoice[]>(() => {
    const out: PortChoice[] = [];
    for (const uid of selectedMembers) {
      const unit = unitById.get(uid);
      if (!unit) continue;
      const spec = specOf(unit);
      (spec?.outlets ?? []).forEach((label, port) => {
        out.push({ key: `${uid}:material:${port}`, label: `${unit.tag} · ${label}`, ref: { unit: uid, port, kind: "material" } });
      });
      (spec?.energy_outlets ?? []).forEach((label, port) => {
        out.push({ key: `${uid}:energy:${port}`, label: `${unit.tag} · ${label} (energia)`, ref: { unit: uid, port, kind: "energy" } });
      });
    }
    return out;
  }, [selectedMembers, unitById, registry]);

  useEffect(() => {
    if (entryChoices.length && !entryChoices.some((c) => c.key === entryKey)) {
      setEntryKey(entryChoices[0].key);
    }
  }, [entryChoices, entryKey]);

  useEffect(() => {
    if (exitChoices.length && !exitChoices.some((c) => c.key === exitKey)) {
      setExitKey(exitChoices[exitChoices.length - 1].key);
    }
  }, [exitChoices, exitKey]);

  const singleUnits = useMemo(
    () =>
      units.filter((u) => {
        if (groupedUnitIds.has(u.id)) return false;
        const spec = specOf(u);
        return spec && spec.inlets.length === 1 && spec.outlets.length === 1 && (spec.required_inlets ?? 0) <= 1;
      }),
    [units, groupedUnitIds, registry],
  );

  const prevGroupIdsRef = useRef<Set<string>>(new Set(Object.keys(groups)));
  const pendingSelectNewGroupRef = useRef(false);

  useEffect(() => {
    setSelectedMembers((prev) => {
      const next = prev.filter((id) => unitById.has(id) && !groupedUnitIds.has(id));
      return next.length === prev.length ? prev : next;
    });
  }, [unitById, groupedUnitIds]);

  useEffect(() => {
    const prevIds = prevGroupIdsRef.current;
    if (pendingSelectNewGroupRef.current) {
      const added = groupList.find((g) => !prevIds.has(g.id));
      if (added) {
        pendingSelectNewGroupRef.current = false;
        setDupTarget(`group:${added.id}`);
      }
    }
    prevGroupIdsRef.current = new Set(groupList.map((g) => g.id));
  }, [groupList]);

  useEffect(() => {
    if (dupTarget) {
      const valid =
        (dupTarget.startsWith("group:") && Boolean(groups[dupTarget.slice(6)])) ||
        (dupTarget.startsWith("unit:") && singleUnits.some((u) => u.id === dupTarget.slice(5)));
      if (valid) return;
    }
    if (groupList.length > 0) setDupTarget(`group:${groupList[0].id}`);
    else if (singleUnits.length > 0) setDupTarget(`unit:${singleUnits[0].id}`);
    else setDupTarget("");
  }, [dupTarget, groupList, groups, singleUnits]);

  const selectedEntry = entryChoices.find((c) => c.key === entryKey)?.ref ?? null;
  const selectedExit = exitChoices.find((c) => c.key === exitKey)?.ref ?? null;

  const canCreateGroup =
    groupName.trim().length > 0 &&
    selectedMembers.length > 0 &&
    selectedMembers.length <= 12 &&
    selectedEntry !== null &&
    selectedExit !== null;

  const handleGroupCreate = async () => {
    if (!canCreateGroup || !selectedEntry || !selectedExit) return;
    const ok = await onApply([
      {
        op: "group_units",
        name: groupName.trim(),
        members: selectedMembers,
        entry: selectedEntry,
        exit: selectedExit,
        collapsed: false,
      },
    ]);
    if (ok) {
      pendingSelectNewGroupRef.current = true;
      setGroupName("");
      setSelectedMembers([]);
    }
  };

  const budgetInfo = useMemo(() => {
    const count = copies ?? 0;
    if (!dupTarget || count < 1) return { needed: 0, total: objects.length, over: false };
    let members: string[] = [];
    let entry: GroupPort | null = null;
    let exit: GroupPort | null = null;
    if (dupTarget.startsWith("group:")) {
      const grp = groups[dupTarget.slice(6)];
      if (grp) {
        members = grp.members;
        entry = grp.entry;
        exit = grp.exit;
      }
    } else if (dupTarget.startsWith("unit:")) {
      const uid = dupTarget.slice(5);
      members = [uid];
      entry = { unit: uid, port: 0, kind: "material" };
      exit = { unit: uid, port: 0, kind: "material" };
    }
    if (!entry || !exit || members.length === 0) return { needed: 0, total: objects.length, over: false };
    const needed = computeDuplicateBudget(objects, members, entry, exit, dupMode, count);
    return { needed, total: objects.length + needed, over: objects.length + needed > MAX_DRAFT_OBJECTS };
  }, [copies, dupMode, dupTarget, groups, objects]);

  const handleDuplicate = async () => {
    if (!dupTarget || !copies || copies < 1 || budgetInfo.over) return;
    if (dupTarget.startsWith("group:")) {
      await onApply([
        { op: "duplicate_group", source_group_id: dupTarget.slice(6), mode: dupMode, copies },
      ]);
    } else if (dupTarget.startsWith("unit:")) {
      await onApply([
        { op: "duplicate_group", source_unit_id: dupTarget.slice(5), mode: dupMode, copies },
      ]);
    }
  };

  const toggleMember = (uid: string) => {
    setSelectedMembers((prev) => (prev.includes(uid) ? prev.filter((id) => id !== uid) : [...prev, uid]));
  };

  return (
    <section className="draft-group-panel" aria-label="Gruppi e duplicazione" data-testid="group-duplicate-panel">
      <div className="draft-group-panel__col">
        <h3>Raggruppa in un nodo</h3>
        <label className="draft-field">
          <span>Nome del gruppo</span>
          <input
            type="text"
            aria-label="Nome del gruppo"
            placeholder="es. Treno reattori"
            value={groupName}
            maxLength={60}
            onChange={(e) => setGroupName(e.target.value)}
          />
        </label>
        <div className="draft-group-members" role="group" aria-label="Membri del gruppo">
          {units.map((unit) => {
            const inOtherGroup = groupedUnitIds.has(unit.id);
            return (
              <label key={unit.id} className="draft-group-member">
                <input
                  type="checkbox"
                  disabled={inOtherGroup}
                  checked={selectedMembers.includes(unit.id)}
                  onChange={() => toggleMember(unit.id)}
                />
                <span>{unit.tag} ({unit.type})</span>
              </label>
            );
          })}
        </div>
        {selectedMembers.length > 0 && (
          <div className="draft-group-ports">
            <label className="draft-field">
              <span>Porta di ingresso</span>
              <select aria-label="Porta di ingresso" value={entryKey} onChange={(e) => setEntryKey(e.target.value)}>
                {entryChoices.map((c) => (
                  <option key={c.key} value={c.key}>{c.label}</option>
                ))}
              </select>
            </label>
            <label className="draft-field">
              <span>Porta di uscita</span>
              <select aria-label="Porta di uscita" value={exitKey} onChange={(e) => setExitKey(e.target.value)}>
                {exitChoices.map((c) => (
                  <option key={c.key} value={c.key}>{c.label}</option>
                ))}
              </select>
            </label>
          </div>
        )}
        <button type="button" disabled={!canCreateGroup} onClick={() => void handleGroupCreate()}>
          Raggruppa in un nodo
        </button>

        {groupList.length > 0 && (
          <ul className="draft-group-list" aria-label="Gruppi esistenti">
            {groupList.map((grp) => (
              <li key={grp.id} className="draft-group-item">
                <span>
                  <strong>{grp.name}</strong> ({grp.members.length} unità)
                </span>
                <button
                  type="button"
                  onClick={() =>
                    void onApply([{ op: "toggle_group_collapsed", group_id: grp.id, collapsed: !grp.collapsed }])
                  }
                >
                  {grp.collapsed ? "Espandi" : "Comprimi"}
                </button>
                <button
                  type="button"
                  onClick={() => void onApply([{ op: "ungroup_units", group_id: grp.id }])}
                >
                  Separa
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="draft-group-panel__col">
        <h3>Duplica</h3>
        <label className="draft-field">
          <span>Gruppo o unità sorgente</span>
          <select aria-label="Sorgente duplicazione" value={dupTarget} onChange={(e) => setDupTarget(e.target.value)}>
            {groupList.length === 0 && singleUnits.length === 0 && <option value="">Nessuna sorgente idonea</option>}
            {groupList.map((grp) => (
              <option key={`g-${grp.id}`} value={`group:${grp.id}`}>
                Gruppo: {grp.name} ({grp.members.length} unità)
              </option>
            ))}
            {singleUnits.map((unit) => (
              <option key={`u-${unit.id}`} value={`unit:${unit.id}`}>
                Unità: {unit.tag} ({unit.type})
              </option>
            ))}
          </select>
        </label>
        <div className="draft-group-mode" role="group" aria-label="Modalità di duplicazione">
          <button
            type="button"
            aria-pressed={dupMode === "series"}
            onClick={() => setDupMode("series")}
          >
            In serie
          </button>
          <button
            type="button"
            aria-pressed={dupMode === "parallel"}
            onClick={() => setDupMode("parallel")}
          >
            In parallelo
          </button>
        </div>
        <label className="draft-field">
          <span>Copie</span>
          <NumericInput
            aria-label="Copie"
            integer
            min={1}
            max={20}
            value={copiesText}
            onValueChange={setCopiesText}
          />
        </label>
        <p className="draft-hint" data-testid="duplicate-budget-preview">
          Budget: {budgetInfo.needed} / {MAX_DRAFT_OBJECTS} nuovi oggetti ({budgetInfo.total} / {MAX_DRAFT_OBJECTS} totali)
        </p>
        <button
          type="button"
          disabled={!dupTarget || !copies || copies < 1 || budgetInfo.over}
          onClick={() => void handleDuplicate()}
        >
          Duplica
        </button>
      </div>
    </section>
  );
}
