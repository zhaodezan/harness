# RAG 检索评测 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在工作区现有评测页面增加独立的检索质量评测，保留 Agent 和 Harness 的历史。

**Architecture:** 在现有评测数据库中持久化 RAG 用例集；复用评测服务运行队列、报告历史与取消。逐题调用生产 `KnowledgeSearch.search`，按文档评分并报告有效覆盖与共同样本对比，录入和展示复用现有 React 页面。

**Tech Stack:** FastAPI、SQLite、Pydantic、asyncio、React、TypeScript、pytest、Vitest。

---

### Task 1: 迁移和纯评分

**Files:** `backend/app/db.py`, `backend/app/evaluation/{store,types,rag}.py`, `tests/{test_db,test_rag_evaluations}.py`.

- [x] 写迁移测试：在 schema 29 放入 Agent/Harness 两种历史记录，升级 schema 30 后保留记录及排序并可插入 `rag`。写评分用例：预期 A、B，实际返回 X、A、A（另有相邻块），应得到文档顺序 X、A，首命中 2，Recall=.5，RR=.5；正常空结果为零。写汇总用例：三模式每项保留有效题数；共同题比较排除仅个别模式有效的题。
- [x] 实现 schema 30 的 RAG suite 表和 `evaluation_runs` 原子迁移（保留 rowid 和活动槽约束）；在 `evaluation/types.py` 添加强类型输入；生产搜索结果在 `rag.py` 去重、评分和汇总，不保存正文。
- [x] 验证 `python -m pytest tests/test_db.py tests/test_rag_evaluations.py -q`。

### Task 2: 运行与 API

**Files:** `backend/app/routes/evaluations.py`, `backend/app/evaluation/rag.py`, `tests/test_rag_evaluations.py`.

- [x] 写端到端 API 测试：保存单库用例集，传 `kind=rag` 启动；用真实 BM25、受控 Embedding 验证三模式得分；无向量时混合降级不计分；非法预期文档、未确认远程、仅全文不调用远程、索引变化后停止受影响检索分别断言。
- [x] 增加 `/api/evaluations/rag-suites` 的 GET/POST 和 `/{id}` 的 PUT/DELETE；增加 `POST /api/evaluations/runs {kind:'rag',suite_id,...}`，复用运行服务；快照保存标签、设置和签名。执行端校验知识库归属、索引与 Embedding 状态；每模式独立超时、错误和计分状态。`GET /runs/{id}` 添加 RAG 汇总，其他类型不变。
- [x] 验证 `python -m pytest tests/test_rag_evaluations.py tests/test_evaluations.py tests/test_kb_retrieval.py -q`。

### Task 3: 第三页签与验收

**Files:** `frontend/src/{evaluations.ts,evaluations.test.ts,pages/EvaluationsPage.tsx,components/RagEvaluation.tsx,styles.css}`, `README.md`.

- [x] 写 TypeScript 测试：整理用例时保留 Top K、三个方式和文档 ID，明确零分与不可评分。增加 RAG 标签、用例编辑器（选库、选文档、模式、Top K、远程提示）、分模式报告与共同样本统计；复用历史控制，不改变现有两个页签。
- [x] 验证 `python -m pytest -q`、`npm --prefix frontend test`、`npm --prefix frontend run build`。独立数据目录进行浏览器验收：导入合成文档、创建用例、运行评测、查看报告与历史；不使用用户实际模型服务。
