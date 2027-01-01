import assert from "node:assert/strict";
import test from "node:test";
import { composerHeaders } from "../src/api/composerSession.ts";
import { readFileSync } from "node:fs";

const origin = "http://127.0.0.1:8081";
globalThis.location = new URL(origin);
const bootstrap = "b".repeat(43);
const file = new File([bootstrap + "\n"], "composer-bootstrap.token");

test("pairing guidance wraps separately from the accessible short action", () => {
  const source = readFileSync(new URL("../src/components/ai/useJarvisSidecar.tsx", import.meta.url), "utf8");
  const css = readFileSync(new URL("../src/components/ai/JarvisSidecar.css", import.meta.url), "utf8");
  assert.match(source, /verified === false && <span id="composer-pairing-instructions">Seleziona il file composer-bootstrap\.token nella cartella ~\/\.local\/state\/jarvisos\.<\/span>/);
  assert.match(source, /aria-describedby=\{verified === false \? "composer-pairing-instructions" : undefined\}/);
  assert.match(source, />\s*Seleziona file\s*<\/button>/);
  assert.match(css, /\.jarvis-composer-pairing\s*\{[^}]*min-width:\s*0;[^}]*overflow-wrap:\s*anywhere;/);
});

test("pair once, resume with cookie and return only the paired header", async () => {
  const calls = [];
  const token = "a".repeat(64);
  globalThis.fetch = async (url, options) => {
    assert.equal(url.href, origin + "/ai/composer-session");
    assert.equal(options.credentials, "same-origin");
    assert.equal(options.redirect, "error");
    assert.equal(options.cache, "no-store");
    calls.push(options.headers);
    return Response.json({ token });
  };
  const expected = { "X-Jarvis-Composer-Token": token };
  assert.deepEqual(await composerHeaders("", file), expected);
  assert.deepEqual(await composerHeaders(""), expected);
  assert.deepEqual(calls, [{ "X-Jarvis-Composer-Bootstrap": bootstrap }, {}]);
});

test("unavailable or invalid sessions leave ordinary requests header-free", async () => {
  globalThis.fetch = async () => new Response(null, { status: 403 });
  assert.deepEqual(await composerHeaders(""), {});
  globalThis.fetch = async () => Response.json({ token: bootstrap });
  assert.deepEqual(await composerHeaders(""), {});
  globalThis.fetch = async () => { throw new Error("offline"); };
  assert.deepEqual(await composerHeaders(""), {});
});

test("never send the bootstrap to another origin", async () => {
  let called = false;
  globalThis.fetch = async () => { called = true; };
  assert.deepEqual(await composerHeaders("http://127.0.0.1:8082", file), {});
  assert.equal(called, false);
});

test("every queue mutation uses the paired header and unrelated actions skip pairing", async () => {
  const { readFileSync } = await import("node:fs");
  const ts = await import("typescript");
  const source = readFileSync(new URL("../src/api/workspaceActions.ts", import.meta.url), "utf8");
  const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  const api = {};
  const imports = { "./client": { API_BASE_URL: "" }, "./composerSession": { composerHeaders } };
  new Function("exports", "require", js)(api, name => imports[name]);

  const token = "a".repeat(64);
  const calls = [];
  globalThis.fetch = async (url, options) => {
    if (url.href === origin + "/ai/composer-session") return Response.json({ token });
    calls.push([url, options.method, options.headers["X-Jarvis-Composer-Token"]]);
    return Response.json({});
  };
  for (const operation of ["apply", "dismiss", "undo"]) {
    const mutate = api[operation + "WorkspaceAction"];
    await mutate("ws", "id", "queue");
    await mutate("ws", "id", "process");
    const path = "/workspaces/ws/actions/id/" + operation;
    assert.deepEqual(calls.splice(0), [[path, "POST", token], [path, "POST", undefined]]);
  }
});
