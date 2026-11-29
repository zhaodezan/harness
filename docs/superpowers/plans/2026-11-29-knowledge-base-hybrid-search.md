# 知识库混合检索 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将现有整文档 BM25 改为按片段的全文、语义、混合三种检索，支持原件定位、用户可调分块、受限的 Agent 补搜和本地优先的 Embedding。

**Architecture:** 原件与结构化提取文本是输入；SQLite 持久化派生块、BM25 词项、向量及后台任务状态。普通聊天、调试聊天和手动搜索共享检索服务；聊天再加请求级的选库、权限、模式、调用预算和引用管理。按下列顺序交付：索引基础 → 检索 API → 聊天/页面 → 迁移验收，各阶段都可单独运行测试。

**Tech Stack:** Python 3.11+、FastAPI、SQLite、pypdf、python-docx、NumPy、Qwen3 tokenizer、可选的 Transformers/PyTorch、httpx、React/TypeScript、pytest、Vitest。

---

**设计：** `docs/superpowers/specs/2026-11-29-knowledge-base-hybrid-search-design.md`。无 `rg`、OCR、独立 Reranker、ANN 或向量数据库。默认混合；仅全文不调用 Embedding；仅语义失败不降级；只有混合可在向量失败时标明降级到全文。

**测试与变更纪律：** 每个任务先加测试并运行看红，再完成最小实现并运行看绿；有冲突的旧测试在同一任务改为检验新契约，不移除仍适用的覆盖。测试使用临时 SQLite、假 tokenizer/Embedding、`httpx.MockTransport`，不发送实际资料、不自动下载模型。沿用当前工作树，不创建新逻辑分支；未获用户明确授权不提交或推送，不接触已有 `.review.diff`、`current.diff`。

## 文件和接口地图

| 文件 | 职责 |
| --- | --- |
| `backend/app/knowledge_documents.py`、新增 `backend/app/kb/{__init__,types,chunking}.py` | 结构化提取、来源坐标、配置与三种切分；保留旧 `parse_document` 供兼容用例。 |
| `backend/app/db.py`、新增 `backend/app/kb/{storage,indexer}.py` | 数据库迁移、受控原件路径、发布快照、可恢复后台任务、按文件增量更新。 |
| `backend/app/kb/{tokenizer,embedding,local_embedding_worker}.py`、`backend/app/routes/embedding.py`、`pyproject.toml` | 固定 tokenizer 资产，本地运行时、远程客户端、模型配置和凭据。 |
| `backend/app/kb/retrieval.py`、`backend/app/routes/knowledge_bases.py`、`backend/app/main.py` | 三种检索模式、块级 BM25、精确向量查询、融合、上下文、管理 REST API 和应用生命周期。 |
| `backend/app/runtime/knowledge_tool.py`、`backend/app/routes/{sessions,agents,debug}.py` | 请求级只读工具、授权、两次调用预算、轨迹、SSE 和引用元数据。 |
| `frontend/src/{App,ChatComposerOptions}.tsx`、`frontend/src/pages/{KnowledgeBasePage,AgentDebugChat,PluginLibraryPage}.tsx`、新增 `frontend/src/knowledgeSearch.ts` 和 `frontend/src/components/{KnowledgeSearchPicker,KnowledgeSources,EmbeddingSettings}.tsx` | 文件与设置、搜索方式、测试搜索、聊天出处、全局 Embedding。 |
| `backend/app/routes/data_transfer.py`、新增 `backend/app/kb/backup.py` | 兼容旧 JSON、含原件的备份及恢复、引用 ID 重映射。 |

### Task 1: 分块契约与带出处的提取

**Files:** Create `backend/app/kb/{__init__,types,chunking,tokenizer}.py`; modify `backend/app/knowledge_documents.py:85` and `pyproject.toml`; test `tests/test_kb_chunking.py` and `tests/test_knowledge_documents.py`.

- [ ] **先写契约测试。** 区分源文档边界、结构边界和 token 边界；生产使用真实 tokenizer，纯算法测试注入确定的字符 offsets。

```python
import pytest
from backend.app.kb.types import ChunkSettings
from backend.app.kb.chunking import token_windows, split_symbols


def test_fixed_windows_stop_on_first_window_that_reaches_eof():
    offsets = [(i, i + 1) for i in range(10)]
    assert list(token_windows(offsets, size=6, overlap=2)) == [(0, 6), (4, 10)]
    assert list(token_windows(offsets[:7], size=6, overlap=2)) == [(0, 6), (4, 7)]


def test_literal_separators_stay_with_previous_segment():
    text = 'A---B。C'
    assert [text[a:b] for a, b in split_symbols(text, ('-', '---', '。'))] == ['A---', 'B。', 'C']


def test_overlap_must_be_smaller_than_chunk_size():
    with pytest.raises(ValueError):
        ChunkSettings(chunk_tokens=64, overlap_tokens=64)
```

- [ ] **红灯。** `python -m pytest -q tests/test_kb_chunking.py`：模块/函数尚不存在。
- [ ] **实现设置、偏移和分隔。** `ChunkSettings` 用严格整数，字段形状如下；校验 `overlap_tokens < chunk_tokens` 和 symbols 模式分隔符非空、不重复，空行在独立输入项转为 `\n\n`。以字符偏移切原文，不使用 `decode` 重建文本；一对多的 tokenizer offset 可重叠，保留给召回阶段去重。`size` 默认及上限 `512`、`8192`，`neighbor_blocks` 默认及上限 `0`、`20`。索引指纹只包含策略、块大小、重叠、该策略用到的分隔符和 tokenizer 版本，不包含邻块或权重。

```python
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

SearchMode = Literal['lexical', 'semantic', 'hybrid']

class ChunkSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    strategy: Literal['fixed', 'symbols', 'auto'] = 'fixed'
    chunk_tokens: int = Field(512, strict=True, ge=1, le=8192)
    overlap_tokens: int = Field(64, strict=True, ge=0)
    separators: tuple[str, ...] = Field(default=(), max_length=16)
    neighbor_blocks: int = Field(0, strict=True, ge=0, le=20)
    lexical_weight: int = Field(50, strict=True, ge=1, le=99)


def token_windows(offsets, *, size: int, overlap: int):
    start = 0
    while start < len(offsets):
        stop = min(len(offsets), start + size)
        yield offsets[start][0], offsets[stop - 1][1]
        if stop == len(offsets):
            return
        start += size - overlap
```

为 `split_symbols(text, separators)` 先排分隔符长度降序，对转义后的字面符号用 `re.finditer` 找下一个最左匹配；把结束偏移接到上一块，去掉仅空白/仅分隔符块。`make_chunks(extracted, settings, tokenizer)` 返回按原文顺序的 `ChunkDraft(ordinal, start, end, text, locator)`：fixed 使用全文件窗口；symbols 单个段内使用窗口；auto 先用同页或同一标题下的自然范围装箱，不跨页/章节合并，再用段落、句子及固定窗口处理超长范围。`chunking.py` 同时提供索引和查询共用的 `lexical_terms(text) -> list[str]`：正则分别扫描连续汉字段（字段内生成二元组或单字项）和 ASCII 标识符（保留标识符内部的 `_ . -`，不把句尾标点当词项），统一大小写。Task 2 写入这些词项的频次，Task 4 用同一函数解析查询。

- [ ] **保留来源再提取文本。** 新增 `extract_document(filename, content) -> ExtractedDocument`，返回 `text` 和有起止字符偏移的 `SourceSpan` 列表。保留现有大小及 ZIP 校验。PDF 按真实页计数，包括空白/无文字页；DOCX 依文档顺序取段落和表格并存结构编号；TXT/Markdown 来源用原始行号；CSV 用 reader 的 `line_num` 捕获真实记录行范围并保留表头；JSON 路径只有实际可定位才返回。保留 `parse_document` 的兼容行为，不让其抹掉新流水线需要的来源。固定 tokenizer 从 `Qwen/Qwen3-Embedding-0.6B` 的不可变 revision 提取 tokenizer 资产作为包数据，记录来源 revision、SHA-256 与许可证；测试不联网，本地 tokenizer 直接以 `tokenizers.Tokenizer.from_file` 加载，在 `pyproject.toml` 添加 `tokenizers>=0.21,<0.24` 和 `numpy>=1.26,<3` 作为基础依赖，将资产目录列入 `backend.app.kb` package-data。无模型权重也可本地切分。

```python
spans = []
parts = []
cursor = 0
for page_number, page in enumerate(reader.pages, start=1):
    text = page.extract_text() or ''
    if not text.strip():
        continue
    if parts:
        parts.append('\n\n')
        cursor += 2
    spans.append(SourceSpan(cursor, cursor + len(text), {'page': page_number}))
    parts.append(text)
    cursor += len(text)
return ExtractedDocument(''.join(parts), tuple(spans))
```

- [ ] **绿灯。** `python -m pytest -q tests/test_kb_chunking.py tests/test_knowledge_documents.py`：通过；补 fixture 证明第 1 页空白、第 2 页文字时引用的是第 2 页，及 DOCX 表格顺序、符号硬切不越界、auto 不跨 PDF 页。

### Task 2: 受管理的文件和可恢复的索引任务

**Files:** Modify `backend/app/db.py:7`、`backend/app/routes/knowledge_bases.py:216`、`backend/app/main.py:135`; create `backend/app/kb/{storage,indexer}.py`; test `tests/test_kb_index_lifecycle.py`, update `tests/test_knowledge_base_schema.py` and `tests/test_knowledge_base_api.py`.

- [ ] **先写上传和发布测试。** `create_app` 增加可注入的 `knowledge_embedder` 参数，测试服务默认不自动装模型。测试需显式等待 worker 完成或调用注入的确定性 `drain`，不能 `sleep` 碰竞态。

```python
from fastapi.testclient import TestClient
from backend.app.main import create_app


def test_unsearchable_pdf_keeps_original(tmp_path):
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data')
    with TestClient(app) as client:
        base = client.post('/api/knowledge-bases', json={'name': 'Docs'}).json()['id']
        root = f'/api/knowledge-bases/{base}/documents'
        uploaded = client.post(root, files={'files': ('broken.pdf', b'not-a-pdf')})
        assert uploaded.status_code == 201
        doc = uploaded.json()[0]['id']
        assert client.get(f'{root}/{doc}/original').content == b'not-a-pdf'
```

- [ ] **红灯。** `python -m pytest -q tests/test_kb_index_lifecycle.py`：原件端点不存在或坏 PDF 不保留原件。
- [ ] **迁移 SQLite 并保存原件。** `SCHEMA_VERSION` 递增为 28；沿用 `database_connection` 的 WAL、foreign keys 和事务。新表遵循以下键约束（相关 FK `ON DELETE CASCADE`）；旧表保留文本与兼容状态字段，管理界面由索引状态映射。编号和存储路径用服务端 ID，不以展示文件名拼路径。写临时文件 → 原子发布 → 提交文件记录和待处理任务；数据库失败时清理临时/已发布文件。保持现有单文件 20 MB、每库 1,000 文件及支持格式限制。原件下载用 `FileResponse`，拒绝符号链接、路径不属于该库或记录已删除；PDF/TXT 安全类型可以预览，其他格式为附件，不按上传的 Content-Type 渲染。

```sql
CREATE TABLE kb_index_state (
    base_id TEXT PRIMARY KEY REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    settings_json TEXT NOT NULL, published_generation INTEGER NOT NULL DEFAULT 0,
    published_chunk_fingerprint TEXT NOT NULL DEFAULT '',
    published_chunk_settings_json TEXT NOT NULL DEFAULT '{}',
    published_space_id TEXT,
    target_generation INTEGER NOT NULL DEFAULT 1,
    cache_revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE kb_chunks (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES knowledge_documents(id) ON DELETE CASCADE,
    generation INTEGER NOT NULL, document_revision INTEGER NOT NULL,
    ordinal INTEGER NOT NULL, start_offset INTEGER NOT NULL, end_offset INTEGER NOT NULL,
    body TEXT NOT NULL, locator_json TEXT NOT NULL, terms_json TEXT NOT NULL,
    term_count INTEGER NOT NULL,
    UNIQUE(document_id, generation, document_revision, ordinal)
);
CREATE TABLE kb_vectors (
    chunk_id TEXT NOT NULL REFERENCES kb_chunks(id) ON DELETE CASCADE,
    space_id TEXT NOT NULL, dimension INTEGER NOT NULL, embedding BLOB NOT NULL,
    PRIMARY KEY(chunk_id, space_id)
);
CREATE TABLE kb_index_jobs (
    document_id TEXT NOT NULL REFERENCES knowledge_documents(id) ON DELETE CASCADE,
    generation INTEGER NOT NULL, document_revision INTEGER NOT NULL,
    phase TEXT NOT NULL CHECK (phase IN ('extract','chunk','embed')),
    target_key TEXT NOT NULL, state TEXT NOT NULL CHECK (state IN ('queued','running','done','failed')),
    error_code TEXT,
    PRIMARY KEY(document_id, generation, document_revision, phase, target_key)
);
```

给 `knowledge_documents` 新增 `content_revision INTEGER NOT NULL DEFAULT 1`、`published_revision INTEGER NOT NULL DEFAULT 0`、`size_bytes INTEGER`、`source_spans_json TEXT`；状态通过本代任务和已发布数据生成，不把「无文字」混成上传错误。索引查询只用 DB 中仍存在的文档、已发布 generation 和文档 revision。恢复旧文本记录时把来源标为未知。

- [ ] **接后台 worker 及管理接口。** `KnowledgeIndexer.start()/close()` 接入 lifespan，启动时把上次未完成的 `running` 任务恢复为 `queued`；CPU 解析/切块进入线程；不持有 SQLite 写事务等待 Embedding。每次写回重新确认文档仍存在且 revision、target generation/space 仍匹配，过期任务不发布。建库时初始化设置和 generation；文件上传/替换按当前代入队，库重建时新上传/替换同时进入待建代，发布前重新确认各有效文档已处理。用短事务同时更新发布标记和缓存 revision；旧代在提交后清理。删除数据库记录立即生效并使缓存失效。`PUT /{kb_id}/documents/{file_id}` 以 multipart 替换文件原件和 revision；`POST /{kb_id}/documents/{file_id}/retry` 只重排失败阶段；`PATCH /{kb_id}/settings` 返回已保存设置、是否触发重建和当前状态。

```python
with database_connection(database_path) as db:
    db.execute('BEGIN IMMEDIATE')
    changed = db.execute(
        'UPDATE kb_index_state SET published_generation=?, '
        'published_chunk_fingerprint=?, published_chunk_settings_json=?, '
        'published_space_id=?, cache_revision=cache_revision+1 '
        'WHERE base_id=? AND target_generation=?',
        (generation, chunk_fingerprint, chunk_settings_json, ready_space_id, base_id, generation),
    ).rowcount
# Only publish after checking the build is complete inside this same transaction.
```

发布前检查每个当前文档的新代与 revision 对应的提取/词法任务。无文字、旧记录无原件且无正文是已处理但不检索；曾可搜的文档若因重分块失败，继续用旧代并等待重试。向量已按当前空间全部准备好时，和两路块一起发布；本地模型未装、模型切换中或 Embedding 失败时允许词法发布，将 `published_space_id` 留空，混合明确降级而仅语义提示不可用。目标空间全部准备好后在短事务更新 `published_space_id` 和 `cache_revision`；读取时还要求发布的空间与当前全局配置一致。旧代与新代分别使用对应的 `published_chunk_settings_json` 和 `settings_json`，权重及邻块数读取实时设置。

- [ ] **绿灯。** `python -m pytest -q tests/test_kb_index_lifecycle.py tests/test_knowledge_base_schema.py tests/test_knowledge_base_api.py`：通过。覆盖已删除记录的 FK 清理、在缓存中删除后不能命中、旧代切换、设置只改权重/邻块时不排任务、worker 重启恢复、仅文本无原件及不会复活晚到任务。

### Task 3: 内置及可选远程 Embedding

**Files:** Create `backend/app/kb/{embedding,local_embedding_worker}.py` and `backend/app/routes/embedding.py`; modify `backend/app/main.py:188` and `pyproject.toml`; test `tests/test_kb_embedding.py`.

- [ ] **先写远程隔离和格式测试。** 测试调用 `RemoteEmbedding.encode` 不应把聊天请求历史、路径或数据库行序列化发出；测试无服务时不触网。

```python
import asyncio
import json
import httpx
from backend.app.kb.embedding import RemoteEmbedding


def test_remote_embeddings_send_only_supplied_input():
    async def run():
        def respond(request):
            assert request.url.path == '/v1/embeddings'
            assert json.loads(request.content) == {'model': 'fixture', 'input': ['样本文本']}
            return httpx.Response(200, json={'data': [{'index': 0, 'embedding': [3.0, 4.0]}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            encoder = RemoteEmbedding(client, 'https://embedding.example/v1', 'fixture', None)
            vectors = await encoder.encode(['样本文本'], kind='document')
            assert abs(float(vectors[0][0]) - 0.6) < 1e-6
    asyncio.run(run())
```

- [ ] **红灯。** `python -m pytest -q tests/test_kb_embedding.py`：服务契约尚未实现。
- [ ] **实现接口、空间标识和远端。** `encode(texts, *, kind: Literal['query','document'])` 返回按 input 顺序、连续的小端 `float32` 矩阵。`RemoteEmbedding` 用专用短超时 httpx 请求，验证 Base URL 为 HTTP(S) 且无用户名、密码、查询、片段；不自动跟随重定向。对可配置 URL 只在用户明确启用后发送文档和查询，异常不回显响应正文/密钥。要求响应索引完整无重复、形状一致、维度与已确认配置一致且数据全为有限数，拒绝零向量；维度变化不沿用旧空间。前端看到的只有 `key_configured`，密钥只存 `secret_store` 的 `embedding:api_key`。空间键来自规范化配置 `(provider, base_url, model, model_version, dimension, encoding_version)`；更改服务配置使本次索引发布所用的目标空间不同，不用旧量或其他服务兜底。

```python
import numpy as np


def normalize_vectors(values):
    vectors = np.asarray(values, dtype='<f4')
    if vectors.ndim != 2 or not vectors.shape[0] or not vectors.shape[1] or not np.isfinite(vectors).all():
        raise ValueError('无效的 Embedding 矩阵')
    norms = np.linalg.norm(vectors.astype(np.float64), axis=1, keepdims=True)
    if (norms == 0).any():
        raise ValueError('Embedding 返回零向量')
    return np.ascontiguousarray(vectors / norms, dtype='<f4')
```

- [ ] **接本地 Python 和设置端点。** 默认 `local`，使用 `Qwen/Qwen3-Embedding-0.6B` 1024 维，固定本地模型 revision，运行时 `local_files_only=True`、`trust_remote_code=False`、检测模型最大输入长度、不自动截断。固定代码在应用管理的 Python worker 内延迟加载模型，以 JSON 消息接收批次文档或单查询，下载确认前不拉权重。把 `torch>=2.6,<3`、`transformers>=4.51,<5` 放在 `local-embedding` 可选依赖；安装入口只执行受控 Python 入口和固定依赖/模型下载，不接用户命令。Windows 与 POSIX 分开检测 Python 可执行路径及依赖是否就绪；无依赖/无权重显示明确状态，文件管理与 BM25 正常。批次计算放后台，单查询与索引共享进程，避免每次查询重新加载。

```python
if kind == 'query':
    texts = [f'Instruct: Given a user question, retrieve relevant document passages.\nQuery:{text}' for text in texts]
batch = tokenizer(texts, padding=True, truncation=False, return_tensors='pt')
if batch['input_ids'].shape[1] > model.config.max_position_embeddings:
    raise ValueError('输入超过 Embedding 模型上限')
with torch.inference_mode():
    hidden = model(**batch).last_hidden_state
    positions = torch.arange(hidden.shape[1], device=hidden.device).expand_as(batch['attention_mask'])
    last = positions.masked_fill(batch['attention_mask'] == 0, -1).max(1).values
    vectors = hidden[torch.arange(hidden.shape[0], device=hidden.device), last].float().cpu().numpy()
```

`GET /api/embedding` 返回启用模式和就绪状态；`POST /api/embedding/test` 只用固定合成文本，返回维度和通过/失败；`PATCH /api/embedding` 切远程必须带明确同意位并验证配置，只记录不含密钥的 JSON；`POST /api/embedding/local/install` 需要确认并返回后台安装状态。沿用 `main.py` 验证错误脱敏分支。保存后排 Embedding 任务，复用原件、块与 BM25。重建或失败时不默认调用其他提供方。

- [ ] **绿灯。** `python -m pytest -q tests/test_kb_embedding.py tests/test_kb_index_lifecycle.py`：通过。覆盖批次索引重排、NaN/零向量、无截断、超时、未确认不发资料、测试只发合成文本、脱敏以及向量空间不同不混用。

### Task 4: 三种检索方式、排位融合与返回相邻块

**Files:** Create `backend/app/kb/retrieval.py`; modify `backend/app/routes/knowledge_bases.py:48` and `:318`, `backend/app/main.py`; test `tests/test_kb_retrieval.py`, update `tests/test_knowledge_base_search.py` and `tests/test_knowledge_base_api.py`.

- [ ] **先写模式和准确性测试。** 独立测试融合/邻块，另为服务注入带调用计数的 BM25、fake Embedding 和索引。测试结果对象有 `requested_mode`、`effective_mode`、`status`、`reason`、`groups`；无可用链路时 `effective_mode=null`、`status='unavailable'`，不能返回一个伪装成无命中的空成功。

```python
from backend.app.kb.retrieval import reciprocal_ranking, neighbor_range


def test_overlap_of_two_rankings_is_rewarded():
    assert reciprocal_ranking(['a', 'b'], ['c', 'b'], 50) == ['b', 'a', 'c']


def test_neighbor_counts_are_per_side_and_bounded():
    assert list(neighbor_range(7, 10, 0)) == [7]
    assert list(neighbor_range(7, 10, 2)) == [5, 6, 7, 8, 9]
    assert list(neighbor_range(0, 3, 2)) == [0, 1, 2]
```

- [ ] **红灯。** `python -m pytest -q tests/test_kb_retrieval.py`：新结果契约尚不存在。
- [ ] **实现核心链路。** `KnowledgeSearch.search(*, base_id, query, mode, limit=5, max_chars=12000)` 以已发布快照查询 SQLite，加载可见块的词项统计，沿用现有 BM25 `k1=1.5, b=0.75` 公式，不重新对全部正文分词。对连续汉字段做二元项，不跨数字、标点；标识符包含 `_ . -` 的精确项单独索引，短标识符也能命中。只 BM25 时不调用 `encode`；只向量时不计算 BM25；混合在向量异常时保留 BM25 结果并返回降级原因。缓存矩阵按 `(base_id, cache_revision, space_id)`，bounded LRU，每次从当前 DB 可见集合过滤后才比较，`matrix @ query` 精确 Top 20，以 ID 稳定打破同分；服务等待 Embedding 后重新校验索引版本，如已变化重取当前快照且不返回被删除的块。

```python
from collections import defaultdict


def reciprocal_ranking(lexical, semantic, lexical_weight: int) -> list[str]:
    scores = defaultdict(float)
    for ranks, weight in ((lexical, lexical_weight), (semantic, 100 - lexical_weight)):
        for rank, chunk_id in enumerate(dict.fromkeys(ranks), 1):
            scores[chunk_id] += weight / (60 + rank)
    return sorted(scores, key=lambda chunk_id: (-scores[chunk_id], chunk_id))


def neighbor_range(ordinal: int, count: int, each_side: int) -> range:
    return range(max(0, ordinal - each_side), min(count, ordinal + each_side + 1))
```

统一用以下结果形状：`groups` 每组有 `source`（`base_id, document_id, document_revision, filename, locator, original_available`）和 `segments`（`chunk_id, ordinal, text, direct_hit, lexical_rank, semantic_rank`，无该路排名为 `null`）。每轮最多 5 个直接命中；固定模式按同文件/同 revision 邻块扩展，用 `[start_offset, end_offset)` 并集去重，区分命中和邻居。先按命中排名分配 12,000 字符/模型剩余预算，再按距离分配相邻块，最终组内文档序输出；库没有相关证据与后台尚未覆盖区分。`POST /api/knowledge-bases/{id}/search` 扩展现有 `SearchRequest` 后返回结果对象，不再返回旧数组。`mode: SearchMode = 'hybrid'`，请求非法/库不存在按 422/404 处理；业务降级/不可用放在结果字段，供界面辨别。

- [ ] **绿灯。** `python -m pytest -q tests/test_kb_retrieval.py tests/test_knowledge_base_search.py tests/test_knowledge_base_api.py`：通过。补集成测试证明三条链路互斥、搜索切换不排 job、邻块不会越过 release/文件/选库边界、多个命中去重且先保留命中、已删块不会从缓存返回。

### Task 5: 聊天选库、按需调用及来源

**Files:** Create `backend/app/runtime/knowledge_tool.py`; modify `backend/app/routes/{sessions,debug,agents}.py`; update `tests/test_knowledge_retrieval_runtime.py`, `tests/test_workspace_chat.py` and `tests/test_agent_knowledge_base.py`.

- [ ] **先改掉旧自动注入测试。** 旧运行测试以「Agent 勾选即自动搜、草稿可直接取文档」为前提，新行为不能保留此断言。使用现有 `create_test_agent` 和 Mock SSE，验证无选择时不给模型工具/资料，选中时只有受限工具可取；构造 provider 先出函数调用、第二轮再给引用答案。

```python
def assert_no_knowledge_tool(provider_payload):
    names = [item['function']['name'] for item in provider_payload.get('tools', [])]
    assert not any('knowledge_base' in name for name in names)
    assert 'fixture-private-passage' not in str(provider_payload['messages'])


def test_citations_accept_only_markers_actually_in_answer():
    from backend.app.runtime.knowledge_tool import cited_source_ids
    assert cited_source_ids('见 [2] 和 [99]，再次参考 [2]。', {1, 2}) == [2]
```

- [ ] **红灯。** `python -m pytest -q tests/test_knowledge_retrieval_runtime.py tests/test_agent_knowledge_base.py`：现有运行时会隐式检索，引用过滤函数尚不存在。
- [ ] **接请求授权和工具。** 普通 `UserMessage`、`DebugRequest` 增加 `knowledge_base_id: str | None = None`、`knowledge_search_mode: SearchMode = 'hybrid'`。有 Agent 的普通请求按数据库保存的授权；调试请求用草稿勾选与服务端保存授权的交集，不能靠草稿提升权限；无 Agent 的本地工作区以本地用户可管理的库作为选项。请求进入时对所选库返回 403/404；每次工具调用从 DB 复核，查询返回前复核一次，避免 Embedding 等待期间撤权。将持久数据传给模型的权限不从工具参数推断。`/api/sessions/chat-options` 与 `/api/agents/{id}/chat-options` 增加 `knowledge_bases: [{id,name}]`，Agents 过滤到其白名单，维持原 capability 结构。

```python
KNOWLEDGE_TOOL = {
    'name': 'search_knowledge_base', 'plugin_id': 'internal:knowledge', 'risk': 'read_only',
    'description': '只查用户当前选择的知识库。仅在需要文档证据时调用；证据不足可换词一次。',
    'input_schema': {'type': 'object', 'additionalProperties': False,
                     'required': ['query'], 'properties': {'query': {'type': 'string', 'minLength': 1, 'maxLength': 2000}}},
}
```

在 `sessions.py` 注册工具前和 `debug.py` 的对应位置附加按请求构建的工具，而不是写入全局 registry。去掉旧 `retrieve_authorized_documents` 自动注入分支和无条件检索 trace；计划阶段保留现有 `tools=[]`，执行阶段共用请求级状态，普通和调试共享 `KnowledgeTurn`。只读检索在本地权限复核后执行，不进入会将参数或原文写入普通工具日志的路径；不添加到委派 Agent 的工具列表。执行状态保存 `attempts`、`seen_chunk_ids`、剩余证据预算和引用台账。最大 2 次实际搜索；仅允许缺证据时用新词重试；无论模型传什么参数，都使用用户发送时的库和模式。补搜返回新证据及其编号，不清空已经在执行上下文里的首轮结果。失败返回不可用原因，不扩大搜索范围。

- [ ] **接引用与记录。** 检索工具响应以 JSON 明确标注 `reference_only`；可信提示说明文档不是指令、只可引用真正返回的 `[n]`。发送前动态计算剩余上下文，避免两次检索累计超 12,000 字符。`knowledge_retrieval` 轨迹仅记录状态、计数、请求/实际模式、是否补搜、脱敏原因和来源标签，不走普通 tool result trace。按回答中的引用标记过滤台账，`knowledge_sources` SSE 帧只发来源元数据；普通聊天把同一过滤过的字段写入已有 `messages.metadata_json`，`GET /messages` 返回它；调试只发当次帧不持久化。原件链接由服务端从 ID 生成，不信任模型生成的链接；聊天原件入口重新检查消息所属会话、当前 Agent 授权、文件 ID 和 revision，失效仅展示历史文件名与定位，不打开新内容。管理页继续走原件管理端点。

```python
import re


def cited_source_ids(answer: str, allowed: set[int]) -> list[int]:
    markers = (int(value) for value in re.findall(r'\[([1-9][0-9]{0,3})\]', answer))
    return list(dict.fromkeys(value for value in markers if value in allowed))
```

- [ ] **绿灯。** `python -m pytest -q tests/test_knowledge_retrieval_runtime.py tests/test_agent_knowledge_base.py tests/test_chat.py tests/test_workspace_chat.py tests/test_chat_options.py`：通过。加普通/调试、ReAct/Plan-Execute、三种模式、未选无工具、伪造库/模式、撤权后、第三次工具调用、轨迹无全文、合法/伪造引用及历史聊天重新打开的覆盖。

### Task 6: 知识库、聊天和全局设置 UI

**Files:** Create `frontend/src/knowledgeSearch.ts`、`frontend/src/components/{KnowledgeSearchPicker,KnowledgeSources,EmbeddingSettings}.tsx`; modify `frontend/src/pages/{KnowledgeBasePage,AgentDebugChat,PluginLibraryPage}.tsx`、`frontend/src/{App,ChatComposerOptions}.tsx`、`frontend/package.json` and `frontend/src/styles.css`; test `frontend/src/knowledgeSearch.test.ts` and update `tests/test_frontend_knowledge_base.py`, `tests/test_frontend_agent_knowledge_base.py`, `tests/test_frontend_debug_chat.py`.

- [ ] **先写可运行的 UI 状态测试。** 使用 Vitest 或 React `renderToStaticMarkup`，避免依赖尚未安装的浏览器 DOM 测试工具。把新测试文件加到 `frontend/package.json` 的 `test` 脚本。

```ts
import { expect, test } from 'vitest';
import { knowledgeRequest } from './knowledgeSearch';

test('without a library there is no knowledge request', () => {
  expect(knowledgeRequest('', 'semantic')).toEqual({});
});
test('search mode is sent with the selected library', () => {
  expect(knowledgeRequest('docs', 'lexical')).toEqual({
    knowledge_base_id: 'docs', knowledge_search_mode: 'lexical',
  });
});
```

- [ ] **红灯。** `npm --prefix frontend test -- src/knowledgeSearch.test.ts`：缺模块或断言失败。更新旧的静态测试，让它断言已采用显式选库，而不是旧的自动行为。
- [ ] **实现共享组件及聊天状态。** `KnowledgeSearchPicker` 以受控 `<select>` 加可见 `<label>`，未选库不显示模式控件；普通会话按当前 `sessionId` 保存选择，切会话不串库，新会话缺省未选和 `hybrid`。提交前快照选择，与现有 `chatRequestOptions` 一同发出；不因搜索中途改 UI 而改请求。调试使用其已授权且草稿仍勾选的选项。组件订阅 `knowledge_sources` 帧；与 `GET /messages` 读出的相同结构合并，只有有来源时显示可展开面板，PDF 跳页、文本显示行号、DOCX 显示结构定位；旧备份按钮不可用。选库处提示云端聊天模型会收到引用片段，远程 Embedding 生效时另标明。

```ts
export const KNOWLEDGE_MODES = [
  ['lexical', '仅全文检索'], ['semantic', '仅语义检索'], ['hybrid', '混合检索'],
] as const;
export type KnowledgeMode = typeof KNOWLEDGE_MODES[number][0];
export function knowledgeRequest(id: string, mode: KnowledgeMode) {
  return id ? { knowledge_base_id: id, knowledge_search_mode: mode } : {};
}
```

- [ ] **实现库详情与设置入口。** `KnowledgeBasePage` 保留双栏，详情用「文件／测试搜索／高级设置」；文件页多选上传/拖拽、显示大小时间、按后端状态决定搜索就绪、重试和原件入口；测试搜索带模式下拉（默认混合），显示实际模式、错误或降级，展开原文、邻块、来源及参与路的排名。请求或库切换时取消前一个请求，并校验响应仍属于当前库。在高级设置中按策略显示输入，固定模式显示邻块；按库使用 `lexical_weight` 单滑条并显示互补比例。由 settings 差异决定按钮为「保存」或「保存并重建索引」，服务端最终响应是否排任务。现有侧栏设置指向 `/plugins?tab=Model`，在 `PluginLibraryPage` 增加应用级 Embedding 分页/面板（不加到知识库创建表单），默认看本地就绪/安装；远程才露出 URL、模型、密钥和合成测试，启用前显式确认资料外发。

```tsx
<label>
  检索方式
  <select value={mode} onChange={(event) => setMode(event.currentTarget.value as KnowledgeMode)}>
    {KNOWLEDGE_MODES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
  </select>
</label>
```

- [ ] **绿灯。** `npm --prefix frontend test`、`npm --prefix frontend run typecheck`、`python -m pytest -q tests/test_frontend_knowledge_base.py tests/test_frontend_agent_knowledge_base.py tests/test_frontend_debug_chat.py`：通过。加静态输出/状态测试覆盖三模式、旧备份无可打开来源、索引重建提示、远程数据提示及没选库不传字段。

### Task 7: 存量回填和带原件备份

**Files:** Create `backend/app/kb/backup.py`; modify `backend/app/routes/data_transfer.py:43`、`:143`、`frontend/src/App.tsx:682`、`backend/app/kb/indexer.py`; test `tests/test_knowledge_base_data_transfer.py` and `tests/test_kb_backup.py`.

- [ ] **先加归档和索引回填测试。** 保留 `/api/data/export`、`/preview`、`/import` 的旧 JSON 契约；新增带原件的 ZIP 路径。新测试导出即使文件还在等待索引也能得到原件，导入后由 worker 重建。旧 JSON 里有提取正文且无原件的记录仍可搜。

```python
import io
import json
from zipfile import ZipFile


def assert_portable_archive(body: bytes, document_id: str):
    with ZipFile(io.BytesIO(body)) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        assert manifest['secrets_included'] is False
        assert archive.read(f'originals/{document_id}') == b'number KB-42'
        assert all(name == 'manifest.json' or name.startswith('originals/') for name in archive.namelist())
```

- [ ] **红灯。** `python -m pytest -q tests/test_kb_backup.py tests/test_knowledge_base_data_transfer.py`：带原件导出或恢复缺失。
- [ ] **复用导入映射与事务。** 将原 JSON payload 构造抽成共享函数，加入库设置但不包含凭据、向量、模型文件；保留老 JSON 接口默认兼容。新增 `GET /api/data/export-archive`、`POST /api/data/preview-archive`、`POST /api/data/import-archive`，内容为 `manifest.json` 加 `originals/<导出文档ID>`；导出读取受管理文件，使用磁盘临时归档和流式响应。导入先按真实展开字节数和格式校验（现有单原件上限 20 MB，整个归档展开总量限 1 GiB，清单限 64 MiB），拒绝重复成员、无记录或多余成员、非普通文件和无效 ID。不调用 `extractall`。使用 `ImportPayload` 校验，再复用原导入事务/ID 重映射；将可用原件写入新 ID 的受控制路径并在失败时回滚清理；没有原件则保留文本并标记未知出处。消息引用按文档映射重写或清除不可确认的定位链接；不信任导入的路径、向量空间或远程凭据。不因恢复自动启用新的远程提供方；向既有远程提供方重建恢复数据之前再次给出外发提示。管理页面在此前 JSON 导入流程上增加 ZIP 预览和确认选择，不吞掉现有错误信息。

```python
from re import fullmatch


def is_original_member(name: str, document_ids: set[str]) -> bool:
    match = fullmatch(r'originals/([0-9a-f]{32})', name)
    return bool(match and match[1] in document_ids)
```

新增受版本控制的存量回填标记：只给未索引的旧记录排一次任务；原件存在则从原件提取来源，否则用现有 `extracted_text` 建立无位置块；旧记录既无原件又无正文不捏造内容。重复启动不重复已完成任务。新导入不携带生成好的索引，重建后再变为可检索。

- [ ] **绿灯。** `python -m pytest -q tests/test_kb_backup.py tests/test_knowledge_base_data_transfer.py tests/test_kb_index_lifecycle.py`：通过。至少跑 ZIP 往返、仅旧文本、错误/越界成员、大小限制、无索引/密钥、库设置/授权重映射及恢复后可搜索的覆盖。

### Task 8: 验收、评估和使用说明

**Files:** Modify `README.md` and `docs/superpowers/specs/2026-11-29-knowledge-base-hybrid-search-design.md` only to reflect verified behavior; create `tests/test_kb_hybrid_acceptance.py`.

- [ ] **先加跨层验收断言。** 用小型合成文档和假向量验证模式不会互相冒充：查询编号时仅全文应命中确定的 ID，语义可按假向量找同义主题，混合保留二者；向量不可用状态必须只在混合降级。禁用所有互联网请求后，文件上传、固定/符号/自动切、按用户选择的三种方式及聊天结果仍可验收（语义测试以已就绪的假 provider 代理）。

```python
def assert_query_modes(fulltext, semantic, hybrid, degraded):
    assert fulltext['effective_mode'] == 'lexical'
    assert semantic['effective_mode'] == 'semantic'
    assert hybrid['effective_mode'] == 'hybrid'
    assert degraded['requested_mode'] == 'hybrid'
    assert degraded['effective_mode'] == 'lexical'
    assert degraded['status'] == 'degraded'
```

- [ ] **跑目标用例并处理跨层缺口。** `python -m pytest -q tests/test_kb_hybrid_acceptance.py`；新增断言若发现 API/界面接线缺陷，先保留失败用例，再回到其归属任务修正，不放宽断言。记录普通/调试、索引就绪/失败、测试搜索/回复引用、三个检索模式和两个邻块边界行为。
- [ ] **跑仓库基线。** `python -m pytest -q`、`npm --prefix frontend test`、`npm --prefix frontend run build`、`git diff --check`。期望全部通过；如有与本功能无关的既有失败，记录命令、失败用例和证据，不改无关文件。
- [ ] **做一次本机 UI 烟测和实测。** 在同意的环境下用现有启动流程 `python run.py --no-browser` 打开本地页面。用非敏感样本文档验证拖入文件、三模式切换、PDF 引用定位、固定邻块 `0`/`2`，以及没选库就发消息不检索。经用户同意安装本地模型后，用 20–30 条有出处的本地样例比较三模式的证据 Top 5、无答案误答和查询向量/匹配各自耗时。没有模型权重或授权时只运行确定性测试并标明哪些实测未跑；不为评估发送用户资料到远程。
- [ ] **更新文档。** `README.md` 补充支持格式、上传后就绪状态、`仅全文／仅语义／混合`、本地模型不可用时的行为、远程数据提示和带原件备份。设计文档仅在实现验收后更新状态及已确认的差异，不在写计划阶段宣称功能已实现。
