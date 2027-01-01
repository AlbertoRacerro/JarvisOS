import assert from "node:assert/strict";
import test from "node:test";
import * as session from "../src/api/composerSession.ts";
const { composerHeaders, composerVerified, subscribeComposerSession } = session;
import { readFileSync } from "node:fs";

const origin = "http://127.0.0.1:8081";
globalThis.location = new URL(origin);
const bootstrap = "b".repeat(43);
const file = new File([bootstrap + "\n"], "composer-bootstrap.token");

test("pairing guidance wraps separately from the accessible short action", () => {
  const source = readFileSync(new URL("../src/components/ai/useJarvisSidecar.tsx", import.meta.url), "utf8");
  const css = readFileSync(new URL("../src/components/ai/JarvisSidecar.css", import.meta.url), "utf8");
  assert.match(source, /useSyncExternalStore\(subscribeComposerSession, composerVerified\)/);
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

async function loadApi(name) {
  const ts = await import("typescript");
  const source = readFileSync(new URL(`../src/api/${name}.ts`, import.meta.url), "utf8");
  const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  const api = {};
  const imports = { "./client": { API_BASE_URL: "" }, "./composerSession": session };
  new Function("exports", "require", js)(api, name => imports[name]);

  return api;
}

test("sending during pairing preserves successful verification in either response order", async () => {
  const api = await loadApi("threads");
  for (const pairingFirst of [true, false]) {
    const pairing = Promise.withResolvers();
    const cookie = Promise.withResolvers();
    const started = Promise.withResolvers();
    globalThis.fetch = async (url, options) => {
      if (options.headers["X-Jarvis-Composer-Bootstrap"]) {
        started.resolve();
        return pairing.promise;
      }
      if (url.href === origin + "/ai/composer-session") return cookie.promise;
      assert.equal(options.headers["X-Jarvis-Composer-Token"], undefined);
      return Response.json({ interaction: { id: "ordinary-chat" } });
    };
    const pair = composerHeaders("", file);
    await started.promise;
    const send = api.submitThreadInteraction("ws", "thread", "request", "Hello", undefined, {
      routeClass: "local:llamacpp", directComposer: true,
    });
    if (pairingFirst) pairing.resolve(Response.json({ token: "a".repeat(64) }));
    cookie.resolve(new Response(null, { status: 403 }));
    await send;
    if (!pairingFirst) pairing.resolve(Response.json({ token: "a".repeat(64) }));
    await pair;
    assert.equal(composerVerified(), true);
  }
});

test("restart between token fetch and POST restores the picker without replay", async () => {
  const api = await loadApi("threads");
  const token = "a".repeat(64);
  let posts = 0;
  globalThis.fetch = async (url, options) => {
    if (url.href === origin + "/ai/composer-session") return Response.json({ token });
    posts++;
    assert.equal(options.method, "POST");
    assert.equal(options.headers["X-Jarvis-Composer-Token"], token);
    assert.equal(composerVerified(), true);
    return Response.json({ interaction: { id: "ordinary-chat" } }, {
      headers: { "X-Jarvis-Composer-Verified": "false" },
    });
  };
  const result = await api.submitThreadInteraction("ws", "thread", "request", "Hello", undefined, {
    routeClass: "local:llamacpp", directComposer: true,
  });
  assert.equal(result.id, "ordinary-chat");
  assert.equal(posts, 1);
  assert.equal(composerVerified(), false);
  globalThis.fetch = async () => Response.json({ token: "b".repeat(64) });
  await composerHeaders("", file);
  assert.equal(composerVerified(), true);
});

test("request after restart restores the picker and permits pairing again", async () => {
  const statuses = [];
  const unsubscribe = subscribeComposerSession(() => statuses.push(composerVerified()));
  try {
    globalThis.fetch = async () => Response.json({ token: "a".repeat(64) });
    await composerHeaders("", file);
    const api = await loadApi("threads");
    const interaction = { id: "ordinary-chat" };
    globalThis.fetch = async (url, options) => {
      if (url.href === origin + "/ai/composer-session") return new Response(null, { status: 403 });
      assert.equal(options.headers["X-Jarvis-Composer-Token"], undefined);
      return Response.json({ interaction });
    };
    const result = await api.submitThreadInteraction("ws", "thread", "request", "Hello", undefined, {
      routeClass: "local:llamacpp", directComposer: true,
    });
    assert.deepEqual(result, interaction);
    globalThis.fetch = async () => Response.json({ token: "b".repeat(64) });
    await composerHeaders("", file);
    assert.deepEqual(statuses, [true, false, true]);
  } finally {
    unsubscribe();
  }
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
  const api = await loadApi("workspaceActions");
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
