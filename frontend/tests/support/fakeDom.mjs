// The smallest DOM react-dom needs, so a test can mount real components, run their effects and click them.
// Events are delivered by calling the handler React holds for the node; there is no layout and no bubbling.
import fs from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const src = resolve(dirname(fileURLToPath(import.meta.url)), "../../src");
const require = createRequire(import.meta.url);

class Node extends EventTarget {
  constructor(nodeType, ownerDocument) {
    super();
    Object.assign(this, { nodeType, ownerDocument, parentNode: null, childNodes: [] });
  }
  get firstChild() { return this.childNodes[0] ?? null; }
  get lastChild() { return this.childNodes.at(-1) ?? null; }
  get nextSibling() { return this.parentNode?.childNodes[this.parentNode.childNodes.indexOf(this) + 1] ?? null; }
  appendChild(child) { return this.insertBefore(child, null); }
  insertBefore(child, before) {
    child.parentNode?.removeChild(child);
    const at = before ? this.childNodes.indexOf(before) : this.childNodes.length;
    this.childNodes.splice(at, 0, child);
    child.parentNode = this;
    return child;
  }
  removeChild(child) {
    // Like a browser, removing the focused node leaves the focus on the body.
    const document = this.ownerDocument ?? this;
    if (child.contains(document.activeElement)) document.activeElement = document.body;
    this.childNodes.splice(this.childNodes.indexOf(child), 1);
    child.parentNode = null;
    return child;
  }
  contains(other) {
    for (let node = other; node; node = node.parentNode) if (node === this) return true;
    return false;
  }
  get textContent() { return this.nodeType === 3 || this.nodeType === 8 ? this.nodeValue : this.childNodes.filter((item) => item.nodeType !== 8).map((item) => item.textContent).join(""); }
  set textContent(value) {
    for (const child of [...this.childNodes]) this.removeChild(child);
    if (value !== "") this.appendChild(this.ownerDocument.createTextNode(String(value)));
  }
}

class Element extends Node {
  constructor(document, tag, namespaceURI = "http://www.w3.org/1999/xhtml") {
    super(1, document);
    const attributes = new Map();
    Object.assign(this, { tagName: tag.toUpperCase(), nodeName: tag.toUpperCase(), namespaceURI, attributes, style: { setProperty() {} }, value: "" });
  }
  setAttribute(name, value) { this.attributes.set(name, String(value)); }
  setAttributeNS(_namespace, name, value) { this.setAttribute(name, value); }
  getAttribute(name) { return this.attributes.get(name) ?? null; }
  hasAttribute(name) { return this.attributes.has(name); }
  removeAttribute(name) { this.attributes.delete(name); }
  removeAttributeNS(_namespace, name) { this.removeAttribute(name); }
  get options() { return elements(this).filter((item) => item.tagName === "OPTION"); }
  focus() { if (!this.hasAttribute("disabled")) this.ownerDocument.activeElement = this; }
  blur() { this.ownerDocument.activeElement = this.ownerDocument.body; }
  scrollIntoView() {}
  getScreenCTM() { return null; }
  setPointerCapture() {}
  releasePointerCapture() {}
  getBoundingClientRect() { return { x: 0, y: 0, left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }; }
}

const characterData = (document, nodeType, value) => Object.assign(new Node(nodeType, document), { nodeValue: String(value) });

/** Installs window and document globals; returns the controls a test needs. Call once, before any component loads. */
export function installDom() {
  const document = new Node(9, null);
  Object.assign(document, {
    createElement: (tag) => new Element(document, tag),
    createElementNS: (namespace, tag) => new Element(document, tag, namespace),
    createTextNode: (value) => characterData(document, 3, value),
    createComment: (value) => characterData(document, 8, value),
  });
  document.documentElement = document.appendChild(new Element(document, "html"));
  document.body = document.documentElement.appendChild(new Element(document, "body"));
  document.activeElement = document.body;
  const intervals = new Map();
  const window = Object.assign(new EventTarget(), {
    document, HTMLIFrameElement: class {}, location: { pathname: "/", search: "" },
    setTimeout, clearTimeout,
    setInterval: (callback) => { const id = intervals.size + 1; intervals.set(id, callback); return id; },
    clearInterval: (id) => { intervals.delete(id); },
    requestAnimationFrame: (callback) => setTimeout(callback, 0), cancelAnimationFrame: clearTimeout,
  });
  document.defaultView = window;
  const ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
  Object.assign(globalThis, { window, document, ResizeObserver, IS_REACT_ACT_ENVIRONMENT: true });
  /** Fires every interval the mounted components hold, as time passing would. */
  const tick = () => [...intervals.values()].forEach((callback) => callback());
  return { window, document, tick };
}

// The icon package's CommonJS build does not load under Node; an icon draws nothing here.
const noIcons = new Proxy({}, { get: (_target, name) => (name === "__esModule" ? true : () => null) });

/** Loads a module of `src` with its real imports. `stubs` replace a module, keyed by its path under `src`. */
export function loader(stubs = {}) {
  const cache = new Map();
  const load = (path) => {
    const key = path.replace(/\.tsx?$/, "");
    if (stubs[key]) return stubs[key];
    if (cache.has(key)) return cache.get(key).exports;
    const file = [path, `${key}.ts`, `${key}.tsx`].map((item) => resolve(src, item)).find((item) => fs.existsSync(item) && fs.statSync(item).isFile());
    if (!file) throw new Error(`no module ${path}`);
    const mod = { exports: {} };
    cache.set(key, mod);
    const source = fs.readFileSync(file, "utf8").replaceAll("import.meta.env", "({})");
    const code = ts.transpileModule(source, {
      fileName: file,
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
    }).outputText;
    new Function("require", "module", "exports", code)((name) => {
      if (name.endsWith(".css")) return {};
      if (name === "@phosphor-icons/react") return noIcons;
      if (!name.startsWith(".")) return require(name);
      return load(resolve(dirname(file), name).slice(src.length + 1));
    }, mod, mod.exports);
    return mod.exports;
  };
  return load;
}

export const elements = (root) => root.childNodes.filter((item) => item.nodeType === 1).flatMap((item) => [item, ...elements(item)]);
export const props = (node) => node[Object.keys(node).find((key) => key.startsWith("__reactProps$"))] ?? {};
const nameOf = (node) => node.getAttribute("aria-label") ?? node.textContent;
const matches = (name, wanted) => (wanted instanceof RegExp ? wanted.test(name) : name === wanted);
/** Elements of a tag (or any, with "*") whose accessible name (aria-label, else text) matches. */
export const all = (root, tag, name) => elements(root)
  .filter((node) => (tag === "*" || node.tagName === tag.toUpperCase()) && (name === undefined || matches(nameOf(node), name)));
export const one = (root, tag, name) => {
  const found = all(root, tag, name);
  if (found.length !== 1) throw new Error(`${found.length} <${tag}> named ${name}; wanted one`);
  return found[0];
};
export const disabled = (node) => Boolean(props(node).disabled);

/** React, mounted on the fake DOM: render, let reads settle, click, type. */
export function mount(load) {
  const React = require("react");
  const { createRoot } = require("react-dom/client");
  const { act } = React;
  const container = globalThis.document.body.appendChild(globalThis.document.createElement("div"));
  const root = createRoot(container);
  const settle = async () => { for (let i = 0; i < 4; i++) await act(async () => { await new Promise((done) => setImmediate(done)); }); };
  const fire = async (run) => { await act(async () => { run(); }); await settle(); };
  const event = (node) => ({ currentTarget: node, target: node, button: 0, preventDefault() {}, stopPropagation() {} });
  return {
    React, container, settle, act: fire,
    render: (element) => fire(() => root.render(element)),
    unmount: () => fire(() => { root.unmount(); container.parentNode.removeChild(container); }),
    async click(node) {
      if (disabled(node)) throw new Error(`clicked a disabled control: ${nameOf(node)}`);
      await fire(() => { node.focus(); props(node).onClick(event(node)); });
    },
    async type(node, value) {
      await fire(() => { node.value = value; props(node).onChange({ ...event(node), target: { value }, currentTarget: { value } }); });
    },
    async toggle(details, open = true) { await fire(() => props(details).onToggle({ currentTarget: { open } })); },
  };
}

/** A fetch that answers from `route(method, path, body)` and records each call. */
export function fakeFetch(route) {
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    const call = { method: options.method ?? "GET", path: String(url).replace(/^https?:\/\/[^/]+/, ""), body: options.body ? JSON.parse(options.body) : undefined };
    calls.push(call);
    const answer = await route(call.method, call.path, call.body);
    const [status, body] = Array.isArray(answer) && typeof answer[0] === "number" ? answer : [200, answer];
    return new Response(JSON.stringify(body ?? null), { status, headers: { "Content-Type": "application/json" } });
  };
  return calls;
}
