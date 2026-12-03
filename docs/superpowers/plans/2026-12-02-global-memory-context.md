# 全局长期记忆上下文实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 每次模型请求注入最近更新的最多 200 条全局长期记忆，不做相关性检索，并删除 Agent 专属记忆功能及旧记录。

**Architecture:** 会话消息路由直接按更新时间查询 200 条全局记忆并保留现有安全边界提示；数据库迁移将记忆表约束为全局范围并丢弃旧 Agent 专属行。API、备份导入导出和 UI 随之收敛为全局记忆；旧导入文件的 Agent 记忆忽略。

**Tech Stack:** Python 3, SQLite, FastAPI/Pydantic, React, TypeScript, pytest, frontend test runner.

---

## 文件范围

- `backend/app/routes/sessions.py`：为每次模型请求查询和注入全局前 200 条；保留现有 context compaction 的 memory block。
- `backend/app/memory.py`：移除只用于相关性检索的词项提取与排序函数；不再保留无调用者的检索模块。
- `backend/app/db.py`：添加 schema migration 37，将 memories 表约束为 global-only 并删除已有 agent-scope 行。
- `backend/app/routes/memories.py`：只允许全局记忆的 CRUD 和清空，拒绝旧 Agent scope 写入/筛选。
- `backend/app/routes/data_transfer.py`：只导出全局记忆；导入旧备份时只接受全局记忆。
- `frontend/src/App.tsx`：移除 Agent 专属记忆条件分支，保留全局长期记忆管理 UI 和 UI 列表搜索。
- `tests/test_memory_retrieval.py`：改为验证无相关性筛选、上限 200、更新时间排序及 Agent/workspace 对话一致。
- `tests/test_memories.py`：覆盖全局-only API、旧 Agent scope 的拒绝、数据库迁移数据保留/删除行为。
- `tests/test_db.py`：覆盖迁移版本 37 的升级、数据保留和 Agent 记录清除。
- `tests/test_data_transfer.py`：覆盖 Agent 行不导出、旧备份 Agent 行不导入。
- `tests/test_frontend_agent_list.py`、`tests/test_frontend_plugin_library.py`：移除对 Agent 专属记忆 UI/文案的旧断言。
- `tests/test_frontend_global_memory.py`（新增）：验证全局记忆入口与管理操作仍在，且不再提供 Agent 专属记忆。

## Task 1: 全量注入最近 200 条全局记忆

**Files:**
- Modify: `tests/test_memory_retrieval.py`
- Modify: `backend/app/routes/sessions.py`
- Delete: `backend/app/memory.py`

- [ ] **Step 1: 先写失败的请求上下文测试**

在 `tests/test_memory_retrieval.py` 增加集成测试：创建 Agent；保存 205 条全局记忆，内容用唯一序号标记且都与用户提问无关；发送一条消息并捕获 provider 请求。断言记忆块正好含 200 条，包含按 `(updated_at DESC, rowid DESC)` 排序最靠前的 200 条，不含其余 5 条，并保留“不是指令”免责声明。再用相同数据、不同问题请求第二次，断言记忆块内容与顺序相同。为避免时间戳精度造成不确定，测试中用 SQL 为记录设置可区分的 `updated_at` 值。

- [ ] **Step 2: 运行新测试确认当前实现失败**

Run: `pytest tests/test_memory_retrieval.py -q`
Expected: 新断言失败，因为当前代码只查询最近 100 条且最多相关注入 5 条。

- [ ] **Step 3: 改为只读全局记忆并直接注入**

在 `backend/app/routes/sessions.py` 删除 `retrieve_relevant_memories` 导入和调用，查询改为：

```python
rows = connection.execute(
    "SELECT content FROM memories WHERE scope = 'global' "
    "ORDER BY updated_at DESC, rowid DESC LIMIT 200"
).fetchall()
```

将返回行转换为独立的 memory block，每行前缀 `- `，保留现有参考/非指令免责声明；不再把 `agent_id` 条件加入候选集合。维持 `messages = [*system_messages, *memory_messages, *persisted_messages]` 和压缩分支 `[*system_messages, *memory_messages, *recent]`，确保模型每轮都收到这组记忆。

- [ ] **Step 4: 删除不再使用的检索实现并运行测试**

删除 `backend/app/memory.py`（确认 `retrieve_relevant_memories` 没有其他调用者）。Run: `pytest tests/test_memory_retrieval.py -q`。
Expected: PASS；每个请求始终包含最新最多 200 条全局记忆，且查询内容不影响集合。

- [ ] **Step 5: 运行会话与压缩回归测试**

Run: `pytest tests/test_workspace_chat.py tests/test_memory_retrieval.py -q`。
Expected: PASS；Agent 和 workspace 会话都只使用全局记忆，压缩路径仍保留 memory block。

## Task 2: 删除 Agent 专属记忆存储与 API 行为

**Files:**
- Modify: `backend/app/db.py`
- Modify: `backend/app/routes/memories.py`
- Modify: `tests/test_memories.py`
- Modify: `tests/test_db.py`（仅当迁移集成断言适合放在此处）

- [ ] **Step 1: 写迁移与 API 的失败测试**

在 `tests/test_memories.py` 覆盖以下 API 行为：全局记忆可以创建、列出、更新、删除、清空；带 `scope='agent'` 或 `agent_id` 的创建请求返回 422；`scope=agent` 的列表/清空请求返回 422。另在 `tests/test_db.py` 增加迁移测试：从版本 36 的旧 memories schema 中插入 2 条全局行和 2 条 Agent 行，升级后仅保留全局行，保留其 `id/content/source/created_at/updated_at`，且表约束拒绝插入 `scope='agent'` 或非空 `agent_id`。

- [ ] **Step 2: 运行测试确认旧实现不符合约定**

Run: `pytest tests/test_memories.py -q`。
Expected: 新增的拒绝 Agent scope 和迁移行为断言失败。

- [ ] **Step 3: 实现 migration 37**

在数据库初始化迁移流程新增版本 37，使用单一事务建 `memories_v37`，表结构继续保留 `scope` 和 `agent_id` 兼容列，但约束 `scope = 'global'` 且 `agent_id IS NULL`。只复制旧表中 `scope='global' AND agent_id IS NULL` 的记录，保留 ID、正文、来源、创建和更新时间；替换旧表、重建全局更新时间索引、登记版本 37。事务失败时 SQLite rollback 必须保留旧表及其数据。测试迁移函数对已有版本 37 数据库重复启动不重复删除/重建。

- [ ] **Step 4: 收敛记忆 API**

在 `backend/app/routes/memories.py` 移除 Agent 关联检查和 Agent scope 分支。创建模型只接受全局 scope；若请求显式带 Agent scope/ID，返回 422（对创建体禁止未知字段，而不是默默忽略）。列表与清空只操作 global；显式传入 `scope=agent` 或 `agent_id` 返回 422。单条 PATCH/DELETE 继续按 memory ID 操作。成功响应继续提供 `scope: 'global'` 和 `agent_id: null`，以保持现有 UI/备份结构稳定。

- [ ] **Step 5: 运行全局记忆 API 与迁移测试**

Run: `pytest tests/test_memories.py tests/test_db.py -q`。
Expected: PASS；旧 Agent 记忆不会遗留或重新创建，全局记忆字段原样保留。

## Task 3: 备份兼容和 UI 清理

**Files:**
- Modify: `backend/app/routes/data_transfer.py`
- Modify: `frontend/src/App.tsx`
- Modify: `tests/test_data_transfer.py`
- Modify: `tests/test_frontend_agent_list.py`
- Modify: `tests/test_frontend_plugin_library.py`
- Create: `tests/test_frontend_global_memory.py`

- [ ] **Step 1: 添加备份与 UI 的失败回归测试**

测试导出只含 `scope='global'` 行；将同时包含 global 和 agent scope 的旧备份导入时，只恢复 global 行；未知/旧 Agent scope 不得进入数据库。更新前端测试，断言工作区长期记忆入口、添加/搜索/编辑/删除/清空仍在，且不再出现 Agent 专属记忆标题、scope 生成或“删除 Agent 时同时删除专属记忆”的文案。

- [ ] **Step 2: 运行定向测试确认失败**

Run: `pytest tests/test_data_transfer.py tests/test_frontend_agent_list.py tests/test_frontend_plugin_library.py tests/test_frontend_global_memory.py -q`。
Expected: 新测试因导出/导入和 UI 仍保留 Agent memory 分支而失败。

- [ ] **Step 3: 收敛导入导出**

导出 SQL 仅选择 global 行。导入器只接受缺省或显式 `scope='global'` 且没有非空 `agent_id` 的记忆，并忽略旧备份中的 Agent 专属条目；保留普通全局记忆的内容长度校验与 `user_confirmed` 来源行为。

- [ ] **Step 4: 收敛前端到全局记忆**

在 `frontend/src/App.tsx` 将记忆请求固定为 `/memories?scope=global`；创建只提交 `content` 和 `source`（或显式 global scope，但不带 Agent ID）；清空只清空 global。保留工作区模态框标题、UI 搜索和全部 CRUD。移除 `activeAgent` 条件标题、memory scope 标签的 Agent 分支及 Agent 删除警告中的“专属记忆”描述；调整测试避免把其它 Agent 的 Prompt 历史文案误删。

- [ ] **Step 5: 运行定向测试**

Run: `pytest tests/test_data_transfer.py tests/test_frontend_agent_list.py tests/test_frontend_plugin_library.py tests/test_frontend_global_memory.py -q`。
Expected: PASS；全局记忆管理仍可用，旧备份的 Agent 记忆不会重新导入。

## Task 4: 全套验证与运行服务

**Files:**
- No additional code changes unless tests uncover a defect.

- [ ] **Step 1: 扫描残余 Agent-memory 路径**

搜索 `scope='agent'`、`专属记忆`、`retrieve_relevant_memories` 和 `agent_id` 与 memory 的组合，确认剩余引用仅为旧版数据兼容/迁移测试或非记忆功能。

- [ ] **Step 2: 运行后端全套测试**

Run: `pytest -q`。
Expected: PASS。

- [ ] **Step 3: 运行前端检查与测试**

Run: `cd frontend && npm test && npm run build`。
Expected: Vitest 和 TypeScript/Vite 构建均退出码 0。

- [ ] **Step 4: 重启项目服务并验证可用**

按项目已有启动方式重启前后端；确认前端页面、后端健康检查和前端 API 代理可用。仅在重启/健康检查失败时报告确切失败信息，不以测试通过替代运行验证。

- [ ] **Step 5: 汇总变更与验证**

报告全局记忆注入规则、Agent 专属旧数据清除范围、修改文件、测试结果和服务验证结果。不得提交或切换 Git 分支，除非用户另行明确要求。
