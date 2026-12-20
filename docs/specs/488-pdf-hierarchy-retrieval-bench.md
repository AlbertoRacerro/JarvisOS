# 488 — Hierarchical PDF reading measured against the existing retrieval stack

Status: ready
Depends on: none

Per il maintainer: misurare quale metodo trova meglio il punto giusto dentro lunghi PDF tecnici, prima di adottarne uno nuovo.

## Goal

The retrieval bench can be run on long technical PDFs (papers, solver manuals) and compare, on the same questions,
three ways of finding the right place in a PDF: the existing hybrid index over page text, the existing index over
the Docling structured blocks, and the open-source PageIndex library (a section tree navigated by the local model).
The result says, per arm, how often the right page or section is in the first three answers, how long it took and
how much local model work it cost. PageIndex is adopted into Jarvis only if it wins on that measure.

## Why

Item 2b of the maintainer's 2026-12-14 queue change (`L20261214071923-156a`), corrected by the 2026-12-15 addendum
(`L20261214232337-98c7`): use the open-source library locally, never send documents to the PageIndex cloud service,
and measure it against the existing retrieval stack on the existing retrieval bench before adopting it, reusing the
existing paper PDF tool. Literature PDFs are the source of the published parameters every model in the design loop
rests on; finding the right table or section faster is the value claimed, and it is unmeasured.

## Removes or replaces

Nothing in this slice. If PageIndex loses, nothing is added to the product and the bench arm stays as the record of
why; if it wins, a follow-up spec wires it behind the existing literature reader, replacing nothing it does not beat.

## Code facts checked at `f4f7a497`

- `backend/app/modules/ai/retrieval_bench.py::evaluate_retrieval_request` scores questions (`expected_ids`,
  `accepted_ids`) against `lexical`, `vector` or `hybrid` search and reports top-1/3/10.
- `backend/app/modules/ai/retrieval_bench.py::_corpus_documents` reads only `.md` and `.txt` corpus files; a PDF corpus
  is not supported today.
- `backend/app/modules/ai/retrieval_index.py::SQLiteIndexStore` is the existing index (sqlite-vec hybrid with the
  local embedder and reranker selected by `default_embedder` / `default_reranker`).
- `backend/app/modules/memory/pdf_text.py::read_pdf_pages` returns page texts of a local PDF; `cached_pdf_pages` caches
  them. `backend/app/modules/agents/hermes/paper_pdf_tool.py` downloads open-access PDFs and reads them through it.
- `backend/app/modules/memory/structured_pdf.py::structured_view` converts a stored PDF to located blocks with Docling in
  an isolated, resource-limited worker (`structured_pdf_worker.py`).

Host-ops amendment facts checked at `0875c39c`:
- `scripts/host_ops.py::OPERATIONS` and `scripts/host_ops.py::DEFAULT_POLICY` register and gate host operations;
  `scripts/host_ops.py::op_local_eval_run` reads host-only keys via `scripts/host_ops.py::_eval_credential`, checks
  loopback `/v1` bases via `scripts/host_ops.py::_loopback_base`, and disables redirects via
  `scripts/host_ops.py::_RejectRedirects`, while `scripts/host_ops.py::_run_benchmark` runs sandboxed/cgroup-bounded
  commands.
- `scripts/host_ops.py::install_release` installs `scripts/` from merged CI-green `master` commits into host-only
  `Paths.install` outside sandbox mounts.
- `scripts/benchmarks/pageindex_bench.py::check_environment` and
  `scripts/benchmarks/pageindex_bench.py::prepare_environment` require `OPENAI_BASE_URL` to be loopback and pin
  `OPENAI_API_KEY` to `scripts/benchmarks/pageindex_bench.py::DUMMY_KEY` (`sk-local-dummy`).
- `backend/app/modules/relay_gateway/sandbox.py::build_bwrap_args` runs `bwrap --unshare-all` (including network
  isolation), so a sandboxed child reaches host services only through an explicitly bridged Unix socket.

## External library facts checked 2026-12-15 (upstream repository, to be re-checked at install)

- PageIndex is MIT-licensed. It calls models through LiteLLM (`litellm.completion`); an OpenAI-compatible server is
  reached with a model name `openai/<model>` and `OPENAI_BASE_URL`. Indexing also calls the model (node summaries,
  tree refinement); the tree skeleton comes from the PDF layout.
- Local mode reads text-based PDFs (or markdown) and writes a tree JSON with `node_id`, `title`, `start_index`,
  `end_index` (1-based inclusive pages), `summary` and child `nodes`; scanned PDFs need the cloud service and are out.
- The upstream README states that its local client retrieves pages with the user's own model (`chat()`); the code
  that does it was not read. The MCP server is cloud-only and is not used.

## Capability map entries touched

none (bench and measurement only; no route, module or AI capability changes)

## Scope

In scope:
1. **PDF corpus in the bench.** `_corpus_documents` accepts `.pdf` files: one passage per page from `read_pdf_pages`,
   `object_id` `<file>#p<page>`, so an expected id can name a file, a page or a section heading. Existing `.md`/`.txt`
   behaviour and ids are unchanged. PDFs bypass the 256 KB text-file cap of `document_intake` (papers and manuals are
   larger) and are bounded by `read_pdf_pages`' own limits; the existing `MAX_PASSAGES` cap still applies and a corpus
   over it fails with a stated reason rather than being truncated.
2. **Structured arm.** A request option `pdf_passages: "pages" | "structured"`; `structured` builds passages from the
   Docling blocks of `structured_view` (same ids plus the block heading), and fails the request with a clear reason
   when Docling is unavailable, never silently falling back to pages.
3. **PageIndex arm, offline and separate.** A benchmark script under `scripts/benchmarks/` runs PageIndex as a
   separately installed library, in its own process, with `OPENAI_BASE_URL` pinned to the local model's
   OpenAI-compatible endpoint and a dummy key. It refuses to start when that endpoint is not loopback or when any other
   provider key (`ANTHROPIC_API_KEY`, `OPENROUTER_API_KEY`, a real `OPENAI_API_KEY`) is set in its environment, sets
   LiteLLM's local cost map so it fetches nothing at import, and records the model, library version and endpoint host
   with the result. One run is traced (connect calls) and the PR states that only loopback connections were made.
   The arm answers the same question file with the page range it selects, scored by the same matching rule as the
   bench (an expected page counts as hit when inside the selected range, and the range width is reported so a wide
   range cannot win by covering everything). If the library's own retrieval turns out not to run locally, the script
   navigates the tree with the local model through one fixed, versioned prompt, and the report says so.
4. **One comparison report.** Per arm: top-1 and top-3 hit share, questions answered, errors, median wall time per
   question, index build time, and for the PageIndex arm local model calls and tokens, both for indexing and per
   question, and the median selected range width in pages. Peak GPU memory is recorded when
   readable and marked missing otherwise, never estimated.
5. **Question set.** At least 30 questions over at least 5 long text-based PDFs (papers and a solver manual), each with an
   expected page or section written by reading the PDF, kept with the PDFs under the data root, outside the
   repository. The repository holds only a small synthetic PDF fixture for tests.
6. **Decision.** PageIndex is proposed for adoption only if its top-3 hit share beats the best existing arm by at
   least 10 points on the same questions with no more errors, and its per-question time fits interactive use
   (median under 30 s on the maintainer's machine). The numbers and the decision go in a ledger note.

Out of scope (binding non-goals):
- No document, page text or question is sent to any cloud service or to the PageIndex cloud MCP server.
- No PageIndex code vendored into the repository; it is installed by its own installer if its licence is confirmed
  MIT at install time (checked and stated in the PR).
- No product UI or Hermes tool change in this slice; wiring is a follow-up spec decided by the result.
- No change to default embedder, reranker or index.

## Files likely touched

- `backend/app/modules/ai/retrieval_bench.py`
- `backend/tests/test_retrieval_bench.py` (PDF corpus and structured arm, offline, synthetic PDF)
- `backend/tests/fixtures/` (one small synthetic PDF)
- `scripts/benchmarks/pageindex_bench.py` (new)
- `scripts/benchmarks/module.toml` (entrypoint)

## Design constraints

- The PageIndex arm must run with no network access except loopback; the loopback check is code, tested offline.
- The local model shares 12 GB of VRAM with the rest of Jarvis: the arm runs only through a registered job, one
  model at a time, never during a live chat turn.
- Missing measurements stay missing; a failed question counts as a miss with its error, never as excluded.
- Tests run offline with the hashing embedder and a fake PageIndex callable.

## Acceptance criteria

1. The bench scores a PDF corpus by page with existing questions unaffected (`.md`/`.txt` ids unchanged).
2. `pdf_passages: "structured"` without Docling fails with a stated reason.
3. The PageIndex script refuses a non-loopback endpoint or a set cloud provider key, and records model, library
   version and endpoint host; a traced run shows only loopback connections.
4. One real comparison over the question set is run as a registered job and its report and decision are recorded.

## Required tests

- Offline: PDF corpus page ids and matching; structured arm with a fake `structured_view`; unavailable Docling;
  PageIndex script endpoint guard and scoring with a fake library.

## Definition of done

Test gate green, acceptance criteria met, the real comparison recorded in the ledger, STATUS row updated.

## Amendment (pending review): Dedicated host-ops operation via narrow loopback proxy

Status: draft amendment, pending review. Preserves all prior Scope, Design constraints, and Acceptance criteria 1–4;
closes the gap where the live local model on `127.0.0.1:18081` requires a host-only bearer token that neither
`jarvis-sandbox` nor `pageindex` / `litellm` may see.

### Dedicated operation (`pageindex_bench.run`)

- Add `pageindex_bench.run` (`op_pageindex_bench_run`) to `scripts/host_ops.py::OPERATIONS`, omitted from
  `DEFAULT_POLICY` so fresh/unconfigured hosts fail closed until explicitly activated in host `policy.json`.
- Purpose-built solely for running `scripts/benchmarks/pageindex_bench.py run` against the **already-loaded** local
  model via `http://127.0.0.1:18081/v1`.
- **No load/unload:** never calls `systemctl` to start, stop, or restart a model unit and never calls runtime load/unload
  or stop/start endpoints. Runs a host-side readiness check (`GET /v1/models` with the host credential through
  `_RejectRedirects` + `ProxyHandler({})`) before starting; if `127.0.0.1:18081` is unreachable or the configured model
  is absent, fails closed (`Failed`) without mutating runtime state.
- Acquires an exclusive host-state lock under `Paths.state` so two runs cannot overlap.
- **No user-controlled inputs:** request `args` accepts only `{}` or `{"bench": "<registered_name>"}` naming an entry
  in host `policy.json`; unknown arguments (including any `base_url`, `host`, `port`, `model`, `script`, `argv`,
  `command`, `python`, `questions`, `pdf_dir`, `out`, `worktree`, or `credential_file`) are refused.

### Key isolation and fixed narrow host proxy

- **Host-only key:** read solely inside `host_ops.py` via `_eval_credential` (absolute regular non-symlink file
  directly under `Paths.config`, owned by host UID, mode `0600`, non-empty, no control/whitespace characters). Never
  passed to `jarvis-sandbox`, `pageindex`, `litellm`, child `env`, child `argv`, child-visible files, executor logs,
  proxy responses, or signed receipts (`detail` / `error`). Before signing, verify the credential string does not
  appear anywhere in serialized `detail` or `error` (fail closed otherwise).
- **Ephemeral narrow proxy:** `host_ops.py` starts a request-scoped HTTP server bound to `127.0.0.1:0` (torn down
  unconditionally in `finally` on completion, error, cancel, or timeout).
  - **Ingress auth:** requires `Authorization: Bearer sk-local-dummy` (`DUMMY_KEY`), rejects missing/other auth with
    HTTP 401 without contacting upstream, and strips incoming `Authorization` before forwarding.
  - **Allowlisted surface:** accepts only `POST /v1/chat/completions` (and `GET /v1/models` if required by the client);
    refuses `CONNECT`, absolute-form URIs, query strings, `..` traversal, non-JSON bodies, oversized payloads, and all
    other paths/methods (including `/load`, `/unload`, `/slots`, `/props`) with HTTP 403/404.
  - **Model & body pinning:** parses JSON request body, refuses if `model` differs from the policy-pinned `model`,
    rejects or overrides `stream: true` to `false` (bounded response body), and enforces per-request and overall run
    deadlines.
  - **Fixed upstream, no redirect, sanitized errors:** forwards only to the policy-pinned `http://127.0.0.1:18081/v1`
    (validated strictly as `http://127.0.0.1:<port>/v1`, no `localhost` DNS, no `https`, no credentials/query/fragment),
    injecting `Authorization: Bearer <host_credential>` only on the host-to-upstream request, with `ProxyHandler({})`
    and `_RejectRedirects()` (never follows 3xx redirects or env proxies). Upstream errors return status code only,
    never upstream headers or error bodies.

### Trusted pinned code, controlled inputs, and constrained egress

- **Trusted pinned code:** runs only the host-installed `Paths.install / "current" / "scripts" / "benchmarks" / "pageindex_bench.py"`
  (from a merged CI-green `master` release, outside sandbox-writable trees) using a host-owned, policy-pinned Python
  interpreter outside sandbox-writable paths (ownership/mode verified; never an agent-writable worktree or `.venv`).
- **Controlled inputs:** `questions_file` and `pdf_dir` come strictly from host `policy.json` under an allowlisted
  host benchmark/data root, verified without following symlinks (`O_NOFOLLOW`, regular files only, no `.env` files,
  bounded file count, PDF bytes, and question count/schema). Output goes to a host-created `0700` `--out` path, read
  back via `read_regular` under a byte cap, schema-validated, and returned in the receipt `detail` without raw PDF
  text, prompts, or secrets.
- **Constrained egress:** child executes in an empty `0700` `cwd` (preventing `.env` discovery), scrubbed `env`
  (`PATH`, `LANG=C.UTF-8`, empty `HOME`/`TMPDIR`, `OPENAI_BASE_URL` pinned to the host proxy, `OPENAI_API_KEY=sk-local-dummy`,
  `LITELLM_LOCAL_MODEL_COST_MAP=True`, `NO_PROXY=127.0.0.1`, `PYTHONDONTWRITEBYTECODE=1`; no `HTTP_PROXY`/`HTTPS_PROXY`,
  cloud keys, or `LITELLM_MODEL_COST_MAP_URL`), bounded by `systemd-run --user --scope` (`MemoryMax`, `CPUQuota`,
  `TasksMax`, `timeout_s`). Where executed inside a network-isolated sandbox (`--unshare-net` / `bwrap --unshare-all`),
  the proxy is exposed exclusively through a bind-mounted Unix domain socket bridged to loopback inside the sandbox;
  otherwise a traced run verifies zero non-loopback socket connections.

### Real host activation and verification (post-merge)

1. Merge the implementation PR (CI green) and install the release on the host (`host_ops.py install --sha <merged_sha>`
   or `release.install`); verify `host_ops.py health` and `preflight` pass.
2. Confirm host prerequisites outside the repo: `~/.config/jarvisos-hostops/local-model-key` (mode `0600`), host-owned
   Python venv with MIT-verified `pageindex` and `litellm`, and the controlled PDF corpus + question file under the
   data root; confirm `127.0.0.1:18081` already has the target model loaded.
3. Host session adds `pageindex_bench.run` to `~/.config/jarvisos-hostops/policy.json` (mode `0600`) with pinned
   `base_url` (`http://127.0.0.1:18081/v1`), `credential_file`, `model`, `python`, `questions_file`, `pdf_dir`, and
   resource/timeout bounds; re-check `host_ops.py health`.
4. Run `host_ops.py request pageindex_bench.run --args '{"bench":"pageindex-488"}'` (under a registered job wrapper if
   long-running) and verify `host_ops.py verify <id> --op pageindex_bench.run` returns `outcome: "ok"`, no model
   load/unload or unit restart occurred, no secret appears in receipt/logs, one traced run shows only loopback
   connections, and the 3-arm comparison + adoption decision are recorded in the ledger.

### Additional acceptance criteria and offline regression tests (preserving 1–4)

5. `scripts/host_ops.py` defines `pageindex_bench.run` (excluded from `DEFAULT_POLICY`) enforcing no load/unload,
   host-only credential isolation, an ephemeral narrow `127.0.0.1` proxy with `sk-local-dummy`, no redirects, pinned
   code/inputs, and zero user-controlled hosts, scripts, paths, or commands.
6. Offline regression tests (fake `127.0.0.1:0` `ThreadingHTTPServer` upstream + fake `pageindex_bench.py`/library
   fixture, never calling live `18081` or real keys) pass for:
   - **Refusal:** unconfigured policy op; unknown request args; unregistered bench; non-`127.0.0.1` / `https` /
     `localhost` upstream URL; missing/symlink/insecure-mode/empty/outside-config credential; untrusted or symlinked
     `python`, `pdf_dir`, `questions_file`, or `.env` presence; concurrent lock; proxy rejecting `GET /slots`,
     `POST /unload`, `CONNECT`, `..`, wrong/missing dummy key, model mismatch, oversized body, and 3xx upstream
     redirects; unreachable upstream or missing model failing without any `systemctl` load/unload/start/stop calls.
   - **Secrecy:** real credential absent from child `env`, `argv`, temp files, proxy requests seen by child, upstream
     error propagation, logs, and signed receipt JSON; upstream receives real `Bearer` key only from the host proxy;
     injected key echo in fake child output/error is caught/redacted and never reaches the receipt.
   - **Traced loopback:** end-to-end proxy -> fake `127.0.0.1:0` upstream succeeds and socket-connect tracing/hooks
     confirm only loopback (`127.0.0.1`) connections occur while non-loopback destinations fail closed.
7. Live host activation and verification steps above complete with a signed `ok` receipt and recorded comparison.

Files touched by this amendment (when implemented): `scripts/host_ops.py`, `backend/tests/test_host_ops.py` (or a
dedicated `host_ops` PageIndex test file), and `scripts/benchmarks/pageindex_bench.py` only if proxy/Unix-bridge flags
are required.
