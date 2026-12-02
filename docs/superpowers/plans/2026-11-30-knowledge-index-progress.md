# Knowledge Base Import Index Progress Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Show actual file-indexing progress and outcomes on the Knowledge Base Files tab.

**Architecture:** Extend the existing document response with optional progress derived from current-revision jobs in the published generation and persisted vectors in the configured space. Reuse the Files page polling and track the latest upload locally by the returned document IDs. Do not change the worker, index persistence, or retrieval policy.

**Tech Stack:** FastAPI, SQLite, pytest, React, TypeScript, Vitest.

---

### Task 1: Expose document progress on the existing API

**Files:** `backend/app/kb/storage.py`, `backend/app/routes/knowledge_bases.py`, `tests/test_kb_index_lifecycle.py`, `tests/test_knowledge_base_api.py`.

- [x] Add assertions for `index_progress: {"stage": "queued"}` at upload, null on lexical-only/no-text/failed results, and separate `index_error` for an embedding failure. Add a controlled multi-batch embedder test: block its second batch, GET documents and assert `completed_chunks == 16` and `total_chunks > 16`, then release it and assert `search_status == "searchable"` with no progress. Block a second document's parse to assert both the running and queued phases in the list.
- [x] Run `python -m pytest -q tests/test_knowledge_base_api.py tests/test_kb_index_lifecycle.py`; new assertions must fail on the missing fields.
- [x] Select document rows joined to `kb_index_state` and the `chunk`/`embed` jobs by document ID, revision and `published_generation`; also filter the embed job by the current `space_id`. For running embed jobs count `kb_chunks` and matching `kb_vectors` within the same SQLite statement. Map processing documents to `queued`/`parsing`, ready documents with queued/running embedding to `vector_queued`/`vectorizing`, and expose failed embed job detail separately from document parse errors. Keep `search_status` based on publication. Return `queued` in the upload/replacement response while work is enqueued.
- [x] Re-run the targeted pytest command and verify the batch and failure cases.

### Task 2: Display the import progress

**Files:** `frontend/src/knowledgeImportProgress.ts`, `frontend/src/knowledgeImportProgress.test.ts`, `frontend/src/pages/KnowledgeBasePage.tsx`, `frontend/src/styles.css`.

- [x] Add Vitest assertions for exact vector counts in the phase label and for a batch with documents in several outcomes. Pending embedding and missing IDs must not count as finished; unrelated documents must not count at all. Run `npm --prefix frontend exec -- vitest run frontend/src/knowledgeImportProgress.test.ts` from the repository root and verify it fails before implementation.
- [x] Implement phase labels and a batch summary helper. The file row displays the phase above the terminal state while pending, a determinate native progress element for known vector totals, and the error/retry once applicable. The upload area says how many files are being uploaded, then shows the last batch's counts under the uploader; track its IDs by knowledge base and remove explicitly deleted IDs. Request a fresh list after upload (also on partial errors), retry and deletion; keep polling without overlapping requests.
- [x] Run the frontend progress test, `npm --prefix frontend run typecheck`, the existing frontend suite, and the knowledge-base backend regression tests. Smoke the API with a fresh server against temporary local data if needed to avoid writing test documents into the user's library.

No git commits unless requested.
