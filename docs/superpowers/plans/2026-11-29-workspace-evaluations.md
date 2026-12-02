# Workspace Evaluation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an evaluation workspace for saved Agent test suites and repeatable, offline Harness regression reports with upgrade recommendations.

**Architecture:** A local SQLite-backed run service owns lifecycle, snapshots, cancellation and comparison. Agent cases call the existing debug execution loop through a server-only restricted profile. Harness cases drive the actual app through an ASGI transport with an isolated data directory, fake credentials and a deterministic model transport.

**Tech Stack:** FastAPI, HTTPX ASGITransport / MockTransport, asyncio, Pydantic, SQLite, React/TypeScript, pytest and Vite.

---

### Task 1: Local run records and baseline selection

**Files:** Create `backend/app/evaluation/{__init__,types,store,service}.py` and `tests/test_evaluations.py`; modify `backend/app/db.py` and `tests/test_db.py`.

- [x] Write and run a failing migration/lifecycle test. Expected assertions: schema 29 exists, queued/running records become interrupted on service startup, and a snapshot survives edits to the originating suite.
- [x] Implement schema 29 using one suite table (`id`, `agent_id`, `name`, `cases_json`, timestamps) and one run table (`id`, `kind`, `status`, `snapshot_json`, `results_json`, `comparison_json`, timestamps). Keep report identities independent of Agent and suite deletion. Guard one live run with a SQLite partial unique index over a constant for queued/running statuses. Record each completed case before starting the next.
- [x] Write and run a failing comparison test: same-version prior pass/fail plus current fail/pass yields `new_failure`, `persistent_failure` or `fixed`; also identify cases failing since a separate all-passed reference. An interrupted or errored run and another suite version must not be selectable. Implement version-scoped comparison at enqueue and populate per-case change information from the immutable reference on completion.
- [x] Verify: `python -m pytest tests/test_evaluations.py tests/test_db.py -q`.

### Task 2: Agent case runner and evaluations API

**Files:** Create `backend/app/evaluation/agent.py` and `backend/app/routes/evaluations.py`; modify `backend/app/routes/debug.py`, `backend/app/main.py` and `tests/test_evaluations.py`.

- [x] Write failing API test: create an Agent suite with a text condition, start a run with `acknowledged: true`, poll until done, and verify the mock response passes without creating a normal session or work directory. Check `409` for a second simultaneous run and `422` for an unacknowledged Agent run.
- [x] Split the existing debug entry into its public wrapper and a reusable internal entry with an evaluation-only profile, not configurable from public debug input. Construct its input from saved Agent/model fields; do not invoke workspace creation. In that profile expose only selected Knowledge and static Skill operations, do not dispatch any general registry tools, and cap the existing model counter. Persist only tool name and outcome, stated source metadata, answer, elapsed time and provider-reported usage, rather than raw request/response or credentials.
- [x] Use `GET/POST /api/evaluations/suites`, `PUT/DELETE /api/evaluations/suites/{id}`, `GET/POST /api/evaluations/runs`, `GET/DELETE /api/evaluations/runs/{id}`, and `POST /api/evaluations/runs/{id}/cancel`. Assemble a server-owned immutable suite/target snapshot; reject cross-base source IDs, enforce user acknowledgement for actual model calls, recheck target config and authorized knowledge before use, and disallow deleting active reports. One timeout per case plus cancellation must close the underlying async stream.
- [x] Add negative tests for a side-effect tool that must not execute, absence of provider usage, known source IDs versus merely named files, and cancellation leaving already completed rows intact. Run `python -m pytest tests/test_evaluations.py tests/test_agent_debug.py tests/test_knowledge_retrieval_runtime.py -q`.

### Task 3: Built-in Harness cases

**Files:** Create `backend/app/evaluation/harness.py`; modify `backend/app/routes/evaluations.py` and `tests/test_evaluations.py`.

- [x] Write failing API test: start a Harness run with no configured model; the outer app HTTP mock must not receive requests. Verify all stable case IDs pass and a second completed run has the first as reference. Also inject a failed observation in a test and verify the module and recommendation surface in the report.
- [x] Use an isolated `TemporaryDirectory`, app factory, and `httpx.ASGITransport`. Restrict the isolated mock client to the expected test model URL and synthetic payloads; create model credentials in memory and never load the normal data directory. Isolated instances need no evaluation service. Use a fresh fixture for each case. Exercise persisted chat routes, not a duplicate implementation of their logic.
- [x] Cases: `tool.authorization` (fixture tool list and execution), `tool.approval` (separate concurrent decision request, verify gate and decline), `model.rounds` (model request count plus stopped event), `plan.order` (plan and step events), `knowledge.scope` (different synthetic documents and unauthorized library request), and `runtime.errors` (controlled transport/tool error responses). Store explicit observations and useful localized remediation metadata. Do not treat unexpected executor exceptions as failures of assertions.
- [x] Verify: `python -m pytest tests/test_evaluations.py -q`.

### Task 4: Workspace page and end-to-end checks

**Files:** Create `frontend/src/pages/EvaluationsPage.tsx`, `frontend/src/evaluations.ts` and `frontend/src/evaluations.test.ts`; modify `frontend/src/App.tsx`, `frontend/src/styles.css`, `frontend/package.json` and `README.md`.

- [x] Add failing frontend tests for suite draft serialization (keeps explicit knowledge mode, strips empty library and checks) and progress/reference/status labels. Wire `评测` into the main workspace navigation and add `/evaluations` with two tabs, Agent/case/condition editors, run acknowledgement and model/permissions notice, reports with progress/cancel/delete, and Harness summary/upgrade recommendations.
- [x] Preserve UI draft state across run polling, abort requests when leaving the page, show per-case outcomes separately from run cancellation and executor errors, and render data via ordinary React text rather than injected HTML.
- [x] Verify: `python -m pytest -q`; `npm --prefix frontend test`; `npm --prefix frontend run build`; `git diff --check`. Launch with an isolated application data directory, open `/evaluations`, run the offline suite, read its report, and confirm history persists on reload. Verify Agent page with a synthetic provider and fixture only; do not call user-configured services during acceptance.
