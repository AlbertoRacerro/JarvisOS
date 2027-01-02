import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const sidecar = readFileSync(new URL("../src/components/ai/useJarvisSidecar.tsx", import.meta.url), "utf8");

// Thread list refreshes without clobbering selection: on opening history, tab focus, visibilitychange, and missing thread after submit.
assert.match(sidecar, /const refreshThreads = useCallback\(\(opts\?: \{ selectFirstIfUnset\?: boolean \}\) =>/);
assert.match(sidecar, /if \(selectFirst\) \{\s*setSelectedThreadId\(\(current\) => current \?\? nextThreads\[0\]\?\.id \?\? null\);\s*\}/);
assert.match(sidecar, /window\.addEventListener\("focus", onFocus\);/);
assert.match(sidecar, /document\.addEventListener\("visibilitychange", onVisibility\);/);
assert.match(sidecar, /<details className="jarvis-sidecar__history" onToggle=\{\(event\) => \{ if \(event\.currentTarget\.open\) refreshThreads\(\); \}\}>/);
assert.match(sidecar, /if \(!foundInList\) refreshThreads\(\);/);

// Loading a thread detail keeps its summary present and ordered in the chat list.
assert.match(sidecar, /const summary: ThreadSummary = \{\s*id: next\.id,\s*workspace_id: next\.workspace_id,\s*title: next\.title,\s*created_at: next\.created_at,\s*last_activity_at: next\.last_activity_at,\s*\};/);

// Switching workspace clears any stale history search filter so threads are never hidden behind an invisible query.
assert.match(sidecar, /setThreads\(\[\]\);\s*setHistoryQuery\(""\);/);

// Creating a thread deduplicates by id in case a concurrent refresh already listed it.
assert.match(sidecar, /setThreads\(\(current\) => \[created, \.\.\.current\.filter\(\(item\) => item\.id !== created\.id\)\]\);/);

// History thread buttons remain clickable while a turn is in flight, and a failure on another thread never overwrites the open draft.
assert.match(sidecar, /shownThreads\.map\(\(thread\) => <li key=\{thread\.id\}><button type="button" aria-current=\{thread\.id === selectedThreadId \? "true" : undefined\} onClick=/);
assert.match(sidecar, /if \(selectedThreadRef\.current !== captured\.threadId \|\| \(typed && typed !== captured\.prompt\)\)/);

// listSimulatedConversations owns its own request ref so synchronous refreshThreads() cannot dead-drop it.
const simBlock = sidecar.match(/void listSimulatedConversations\(workspaceId\)[\s\S]*?\}\);/);
assert.ok(simBlock, "expected listSimulatedConversations call block");
assert.doesNotMatch(simBlock[0], /listOwner/);
assert.match(simBlock[0], /simListOwner\.current !== simListToken/);

// refreshThreads clears loadingThreads on the latest listToken even when the winning request was a background refresh.
assert.match(sidecar, /\.finally\(\(\) => \{\s*if \(workspaceOwner\.current === workspaceToken && listOwner\.current === listToken\) \{\s*setLoadingThreads\(false\);\s*\}\s*\}\);/);

console.log("chat visibility static checks passed");
