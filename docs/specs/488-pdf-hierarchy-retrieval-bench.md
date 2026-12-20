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
