# 测评集管理 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在「评测」新增独立的「测评集管理」标签，让用户本地新建、查看、修改和删除包含多组输入和期望输出的测评集。

**Architecture:** SQLite 存储按录入顺序排列的用例数组；独立 API 列表返回摘要，按 ID 加载详情。React 管理标签独立于运行类别，使用原生模态弹窗查看或编辑，不调用模型，也不修改现有评测数据和备份格式。

**Tech Stack:** Python、FastAPI、Pydantic v2、SQLite、React、TypeScript、Vite、pytest、Playwright。

---

**参照规格：** `docs/superpowers/specs/2026-12-02-evaluation-datasets-design.md`。

**工作区约束：** 在现有 `main` 工作区实现，不建分支或 worktree。保留尚未提交的测评维度管理；此计划不提交、不推送。应用修改验收后重启前后端。

**文件职责：**

| 文件 | 职责 |
| --- | --- |
| `backend/app/db.py` | 增量迁移 35，新增独立表 |
| `backend/app/routes/evaluation_datasets.py` | 校验、摘要 / 详情响应、CRUD |
| `backend/app/main.py` | 仅在评测启用时注册新路由 |
| `tests/test_evaluation_datasets.py`, `tests/test_db.py` | 验证写入、格式、顺序、迁移及与旧数据隔离 |
| `frontend/src/components/EvaluationDatasets.tsx` | 加载列表、弹窗、校验、保存与删除 |
| `frontend/src/pages/EvaluationsPage.tsx`, `frontend/src/styles.css` | 注册管理标签、为表格和弹窗提供可滚动布局 |
| `tests/test_frontend_evaluation_dimensions.py` | 复用已有 Vite 和浏览器启动方式，保留维度回归并增加测评集验收 |
| `README.md` | 说明入口、数据与范围 |

## Task 1: 独立存储和 HTTP API

**Files:** `backend/app/db.py`, `backend/app/routes/evaluation_datasets.py`, `backend/app/main.py`, `tests/test_db.py`, `tests/test_evaluation_datasets.py`。

- [x] **Step 1: 写 API 及迁移测试。** 新建 `tests/test_evaluation_datasets.py`：

```python
import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app
from tests.test_evaluations import MemorySecrets

ROOT = '/api/evaluations/datasets'
CASES = [
    {'input': '退货条件是什么？\n  已拆封。', 'reference_output': '\n先核实商品类别。\n  再说明条件。\n'},
    {'input': '在哪里查看订单？', 'reference_output': '打开「我的订单」。'},
]


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path / 'app.db', data_dir=tmp_path / 'data', secret_store=MemorySecrets())


def test_dataset_crud_preserves_text_order_and_existing_dimensions(app):
    with TestClient(app) as client:
        assert client.get(ROOT).raise_for_status().json() == []
        dimensions = client.get('/api/evaluations/dimensions').raise_for_status().json()
        response = client.post(ROOT, json={'name': '  售后 ', 'cases': CASES})
        assert response.status_code == 201, response.text
        first = response.json()
        assert first == {'id': first['id'], 'name': '售后', 'cases': CASES}
        first_url = f'{ROOT}/{first["id"]}'
        second = client.post(ROOT, json={'name': '订单', 'cases': CASES[:1]}).raise_for_status().json()
        update = {'name': '售后新版', 'cases': [CASES[1], {**CASES[0], 'input': '\n  已签收。\n'}]}
        assert client.put(first_url, json=update).raise_for_status().json() == {'id': first['id'], **update}
        assert client.get(ROOT).raise_for_status().json() == [
            {'id': second['id'], 'name': '订单'}, {'id': first['id'], 'name': '售后新版'},
        ]
    with TestClient(app) as client:
        assert client.get(first_url).raise_for_status().json() == {'id': first['id'], **update}
        assert client.get('/api/evaluations/dimensions').raise_for_status().json() == dimensions
        assert client.delete(first_url).status_code == 204
    with TestClient(app) as client:
        assert client.get(ROOT).raise_for_status().json() == [{'id': second['id'], 'name': '订单'}]
        assert client.get(first_url).status_code == 404
        assert client.put(first_url, json=update).status_code == 404
        assert client.delete(first_url).status_code == 404


@pytest.mark.parametrize('override', [
    {'name': ' \n '}, {'name': 42}, {'name': '字' * 121}, {'cases': []}, {'cases': CASES[:1] * 101},
    {'cases': [{'input': '\t ', 'reference_output': '答'}]},
    {'cases': [{'input': '问', 'reference_output': '\n  '}]},
    {'cases': [{'input': '字' * 8001, 'reference_output': '答'}]},
    {'cases': [{'input': '问', 'reference_output': '答', 'extra': True}]},
    {'id': 'client-supplied'},
])
def test_invalid_payload_does_not_create_or_overwrite_dataset(app, override):
    valid = {'name': '测评集', 'cases': CASES}
    with TestClient(app) as client:
        created = client.post(ROOT, json=valid).raise_for_status().json()
        path = f'{ROOT}/{created["id"]}'
        assert client.post(ROOT, json={**valid, **override}).status_code == 422
        assert client.put(path, json={**valid, **override}).status_code == 422
        assert client.get(path).raise_for_status().json() == created
        assert client.get(ROOT).raise_for_status().json() == [{'id': created['id'], 'name': created['name']}]
```

在 `tests/test_db.py` 中将 `test_initialize_database_creates_core_tables` 的断言改为 `assert {"agents", "sessions", "messages", "schema_migrations", "evaluation_datasets"} <= tables`，并在幂等测试的预期迁移列表结尾将 `(33,), (34,)]` 换为 `(33,), (34,), (35,)]`。

- [x] **Step 2: 验证 RED。** `PYTHONIOENCODING=utf-8 python -m pytest -q tests/test_evaluation_datasets.py tests/test_db.py`。预期失败：新 API 404，数据库缺表和版本 35。

- [x] **Step 3: 加迁移和路由。** `backend/app/db.py` 将 `SCHEMA_VERSION` 改为 35。在版本 34 的迁移块之后加入：

```python
        if 35 not in applied:
            connection.execute('BEGIN IMMEDIATE')
            if connection.execute('SELECT 1 FROM schema_migrations WHERE version=35').fetchone() is None:
                connection.execute('''CREATE TABLE IF NOT EXISTS evaluation_datasets (
                    creation_order INTEGER PRIMARY KEY,
                    id TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    cases_json TEXT NOT NULL
                )''')
                connection.execute('INSERT INTO schema_migrations(version) VALUES (35)')
            connection.commit()
```

创建 `backend/app/routes/evaluation_datasets.py`：

```python
import json
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from backend.app.db import database_connection

router = APIRouter(prefix='/api/evaluations/datasets', tags=['evaluations'])
Text = Annotated[str, StringConstraints(min_length=1, max_length=8000)]


class DatasetCaseInput(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')

    input: Text
    reference_output: Text

    @field_validator('input', 'reference_output')
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError('不能只输入空白')
        return value


class DatasetInput(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    cases: Annotated[list[DatasetCaseInput], Field(min_length=1, max_length=100)]


def _not_found() -> HTTPException:
    return HTTPException(404, '测评集不存在')


@router.get('')
def list_datasets(request: Request):
    with database_connection(request.app.state.database_path) as db:
        return [dict(row) for row in db.execute('SELECT id,name FROM evaluation_datasets ORDER BY creation_order DESC')]


@router.get('/{dataset_id}')
def read_dataset(dataset_id: str, request: Request):
    with database_connection(request.app.state.database_path) as db:
        row = db.execute('SELECT id,name,cases_json FROM evaluation_datasets WHERE id=?', (dataset_id,)).fetchone()
        if row is None:
            raise _not_found()
        return {'id': row['id'], 'name': row['name'], 'cases': json.loads(row['cases_json'])}


@router.post('', status_code=201)
def create_dataset(payload: DatasetInput, request: Request):
    dataset = {'id': uuid4().hex, **payload.model_dump()}
    with database_connection(request.app.state.database_path) as db:
        db.execute('INSERT INTO evaluation_datasets(id,name,cases_json) VALUES(?,?,?)',
                   (dataset['id'], dataset['name'], json.dumps(dataset['cases'])))
    return dataset


@router.put('/{dataset_id}')
def update_dataset(dataset_id: str, payload: DatasetInput, request: Request):
    dataset = {'id': dataset_id, **payload.model_dump()}
    with database_connection(request.app.state.database_path) as db:
        if not db.execute('UPDATE evaluation_datasets SET name=?,cases_json=? WHERE id=?',
                          (dataset['name'], json.dumps(dataset['cases']), dataset_id)).rowcount:
            raise _not_found()
    return dataset


@router.delete('/{dataset_id}', status_code=204)
def delete_dataset(dataset_id: str, request: Request):
    with database_connection(request.app.state.database_path) as db:
        if not db.execute('DELETE FROM evaluation_datasets WHERE id=?', (dataset_id,)).rowcount:
            raise _not_found()
    return Response(status_code=204)
```

在 `backend/app/main.py` 的 `if enable_evaluations:` 路由注册块加入：

```python
        from backend.app.routes.evaluation_datasets import router as evaluation_datasets_router
        from backend.app.routes.evaluations import router as evaluations_router

        application.include_router(evaluations_router)
        application.include_router(evaluation_datasets_router)
```

- [x] **Step 4: 验证 GREEN。** `PYTHONIOENCODING=utf-8 python -m pytest -q tests/test_evaluation_datasets.py tests/test_db.py tests/test_evaluation_dimensions.py tests/test_evaluations.py`。预期全部通过；不连接实际模型。

## Task 2: 管理标签、列表与弹窗

**Files:** `frontend/src/components/EvaluationDatasets.tsx`, `frontend/src/pages/EvaluationsPage.tsx`, `frontend/src/styles.css`, `tests/test_frontend_evaluation_dimensions.py`。

- [x] **Step 1: 先写浏览器流程。** 将下面的用例追加到 `tests/test_frontend_evaluation_dimensions.py`。沿用 `vite_url`，以合成样本模拟 HTTP，不写入用户数据库。

```python
def test_dataset_tab_manages_ordered_multiline_cases(vite_url):
    pw = pytest.importorskip('playwright.sync_api')
    edge = Path(os.environ.get('PROGRAMFILES(X86)', r'C:\Program Files (x86)')) / 'Microsoft/Edge/Application/msedge.exe'
    root = '**/api/evaluations/datasets'
    records = {}
    rejected_once = False
    writes = []

    def mock_api(route):
        nonlocal rejected_once
        request = route.request
        suffix = request.url.split('/api/evaluations/datasets', 1)[1]
        dataset_id = suffix.removeprefix('/')
        if request.method == 'GET':
            route.fulfill(json=records[dataset_id] if dataset_id else [
                {'id': item['id'], 'name': item['name']} for item in reversed(records.values())
            ])
        elif request.method == 'DELETE':
            writes.append('DELETE')
            del records[dataset_id]
            route.fulfill(status=204)
        else:
            writes.append(request.method)
            if not rejected_once:
                rejected_once = True
                route.fulfill(status=503, json={'detail': '暂时无法保存'})
                return
            dataset_id = dataset_id or str(len(records) + 1)
            records[dataset_id] = {'id': dataset_id, **request.post_data_json}
            route.fulfill(status=201 if request.method == 'POST' else 200, json=records[dataset_id])

    with pw.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(executable_path=str(edge) if edge.is_file() else None)
        except pw.Error as error:
            pytest.skip(f'No usable browser for Playwright: {error}')
        with browser:
            page = browser.new_page(viewport={'width': 600, 'height': 600})
            page.route(root, mock_api)
            page.route(root + '/*', mock_api)
            page.route('**/api/evaluations/dimensions', lambda route: route.fulfill(json=[]))
            page.goto(vite_url + '/evaluations')
            tab = page.get_by_role('button', name='测评集管理', exact=True)
            tab.click(timeout=4000)
            create = page.get_by_role('button', name='新建测评集')
            table = page.get_by_role('table', name='测评集列表')
            create.click()
            dialog = page.get_by_role('dialog', name='新建测评集')
            dialog.get_by_label('测评集名称').fill('售后问答')
            first_input = '  如何退货？\n订单已签收。\n'
            first_output = '查看退货条件。\n  核实商品类别。'
            first = dialog.get_by_role('group', name='用例 1', exact=True)
            first.get_by_label('用户输入', exact=False).fill(first_input)
            first.get_by_label('期望输出', exact=False).fill(first_output)
            dialog.get_by_role('button', name='添加用例').click()
            second = dialog.get_by_role('group', name='用例 2', exact=True)
            second.get_by_label('用户输入', exact=False).fill('如何查订单？')
            second.get_by_label('期望输出', exact=False).fill('打开「订单」')
            save = dialog.get_by_role('button', name='保存测评集')
            save.click()
            pw.expect(dialog.get_by_role('alert')).to_have_text('暂时无法保存')
            pw.expect(second.get_by_label('用户输入', exact=False)).to_have_value('如何查订单？')
            pw.expect(dialog.get_by_role('button', name='返回列表')).to_be_in_viewport()
            save.click()
            pw.expect(dialog).to_be_hidden()
            pw.expect(create).to_be_focused()
            pw.expect(table.get_by_role('row').nth(1)).to_contain_text('售后问答')

            page.reload()
            tab.click()
            row = table.get_by_role('row').filter(has_text='售后问答')
            row.get_by_role('button', name='查看').click()
            view = page.get_by_role('dialog', name='查看测评集')
            pw.expect(view.get_by_role('heading', name='用例 2')).to_be_attached()
            assert view.locator('pre').all_text_contents() == [first_input, first_output, '如何查订单？', '打开「订单」']
            page.keyboard.press('Escape')
            pw.expect(view).to_be_hidden()

            edit_button = row.get_by_role('button', name='编辑')
            edit_button.click()
            editor = page.get_by_role('dialog', name='编辑测评集')
            pw.expect(editor.get_by_role('group', name='用例 1', exact=True).get_by_label('用户输入', exact=False)).to_have_value(first_input)
            editor.get_by_label('测评集名称').fill('不保存')
            page.keyboard.press('Escape')
            pw.expect(editor).to_be_hidden()
            pw.expect(edit_button).to_be_focused()
            assert writes == ['POST', 'POST']

            edit_button.click()
            editor.get_by_label('测评集名称').fill('售后新版')
            editor.get_by_role('group', name='用例 1', exact=True).get_by_role('button', name='移除用例').click()
            pw.expect(editor.get_by_role('group', name='用例 1', exact=True).get_by_role('button', name='移除用例')).to_be_disabled()
            editor.get_by_role('button', name='保存测评集').click()
            pw.expect(editor).to_be_hidden()
            updated = table.get_by_role('row').filter(has_text='售后新版')
            pw.expect(updated).to_be_visible()
            assert records['1']['cases'] == [{'input': '如何查订单？', 'reference_output': '打开「订单」'}]

            delete = updated.get_by_role('button', name='删除')
            page.once('dialog', lambda event: event.dismiss())
            delete.click()
            pw.expect(updated).to_be_visible()
            page.once('dialog', lambda event: event.accept())
            delete.click()
            pw.expect(updated).to_have_count(0)
            page.reload()
            tab.click()
            pw.expect(page.get_by_text('还没有测评集，可以点击「新建测评集」。')).to_be_visible()
            page.get_by_role('button', name='测评维度管理', exact=True).click()
            pw.expect(page.get_by_role('heading', name='测评维度管理')).to_be_visible()
            page.get_by_role('button', name='Harness 评测', exact=True).click()
            pw.expect(page.get_by_role('heading', name='Harness 内置回归')).to_be_visible()
```

- [x] **Step 2: 验证 RED。** `PYTHONIOENCODING=utf-8 python -m pytest -q tests/test_frontend_evaluation_dimensions.py::test_dataset_tab_manages_ordered_multiline_cases`。预期在找不到「测评集管理」标签处失败。

- [x] **Step 3: 实现管理组件。** 创建 `frontend/src/components/EvaluationDatasets.tsx`：

```tsx
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { api } from '../api';

type DatasetCase = { input: string; reference_output: string };
type DatasetSummary = { id: string; name: string };
type DatasetDetail = DatasetSummary & { cases: DatasetCase[] };
type EditorCase = DatasetCase & { key: number };
type Selection = { mode: 'create' } | { mode: 'view' | 'edit'; id: string };
const ROOT = '/evaluations/datasets';
const MAX_CASES = 100;
const itemPath = (id: string) => `${ROOT}/${encodeURIComponent(id)}`;
const blankCase = (key: number): EditorCase => ({ key, input: '', reference_output: '' });

function DatasetDialog({ selection, onClose, onSave }: {
  selection: Selection; onClose: () => void; onSave: (saved: DatasetSummary, created: boolean) => void;
}) {
  const id = selection.mode === 'create' ? undefined : selection.id;
  const readOnly = selection.mode === 'view';
  const title = readOnly ? '查看测评集' : id ? '编辑测评集' : '新建测评集';
  const dialogRef = useRef<HTMLDialogElement>(null);
  const nextKey = useRef(1);
  const [name, setName] = useState('');
  const [cases, setCases] = useState<EditorCase[]>(() => id ? [] : [blankCase(0)]);
  const [loadError, setLoadError] = useState('');
  const [retry, setRetry] = useState(0);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);

  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);

  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    setLoadError('');
    void api<DatasetDetail>(itemPath(id), { signal: controller.signal }).then((detail) => {
      if (controller.signal.aborted) return;
      nextKey.current = detail.cases.length;
      setName(detail.name);
      setCases(detail.cases.map((item, key) => ({ ...item, key })));
    }).catch((err: Error) => { if (!controller.signal.aborted) setLoadError(err.message); });
    return () => controller.abort();
  }, [id, retry]);

  const close = () => { if (!saving) onClose(); };
  const change = (key: number, field: keyof DatasetCase, value: string) => {
    setCases((items) => items.map((item) => item.key === key ? { ...item, [field]: value } : item));
  };
  const save = async () => {
    const normalized = name.trim();
    if (!normalized || !cases.length || cases.some((item) => !item.input.trim() || !item.reference_output.trim())) {
      setError('请填写测评集名称以及每组用例的用户输入和期望输出，不能只输入空白。');
      return;
    }
    setSaving(true);
    setError('');
    try {
      const payload = { name: normalized, cases: cases.map(({ input, reference_output }) => ({ input, reference_output })) };
      const saved = await api<DatasetDetail>(id ? itemPath(id) : ROOT, { method: id ? 'PUT' : 'POST', body: JSON.stringify(payload) });
      onSave({ id: saved.id, name: saved.name }, !id);
    } catch (err) {
      setError((err as Error).message);
      setSaving(false);
    }
  };

  return <dialog ref={dialogRef} className="eval-dataset-dialog" aria-labelledby="dataset-dialog-title"
    onCancel={(event) => { event.preventDefault(); close(); }}>
    <header><h3 id="dataset-dialog-title">{title}</h3><button type="button" disabled={saving} onClick={close}>返回列表</button></header>
    {loadError ? <p className="eval-warning" role="alert">{loadError} <button type="button" onClick={() => setRetry((value) => value + 1)}>重试</button></p>
      : !cases.length ? <p role="status">正在加载测评集…</p>
      : readOnly ? <>
        <h4>{name}</h4>
        {cases.map((item, index) => <section className="eval-case" key={item.key}>
          <h4>用例 {index + 1}</h4>
          <strong>用户输入（input）</strong><pre className="eval-answer">{item.input}</pre>
          <strong>期望输出（reference_output）</strong><pre className="eval-answer">{item.reference_output}</pre>
        </section>)}
      </> : <form onSubmit={(event) => { event.preventDefault(); if (!saving) void save(); }}>
        <fieldset className="eval-dataset-fields" disabled={saving}>
          <label>测评集名称<input required maxLength={120} value={name} onChange={(event) => setName(event.target.value)}/></label>
          {cases.map((item, index) => <fieldset className="eval-case" key={item.key}>
            <legend>用例 {index + 1}</legend>
            <label>用户输入（input）<textarea required rows={4} maxLength={8000} value={item.input} onChange={(event) => change(item.key, 'input', event.target.value)}/></label>
            <label>期望输出（reference_output）<textarea required rows={4} maxLength={8000} value={item.reference_output} onChange={(event) => change(item.key, 'reference_output', event.target.value)}/></label>
            <div className="eval-row"><button type="button" disabled={cases.length === 1}
              onClick={() => setCases((items) => items.length > 1 ? items.filter((entry) => entry.key !== item.key) : items)}>移除用例</button></div>
          </fieldset>)}
          <button type="button" disabled={cases.length >= MAX_CASES} onClick={() => {
            const item = blankCase(nextKey.current++);
            setCases((items) => items.length < MAX_CASES ? [...items, item] : items);
          }}>添加用例</button>
          {cases.length >= MAX_CASES && <p>一个测评集最多可保存 {MAX_CASES} 组用例。</p>}
        </fieldset>
        {error && <p className="eval-warning" role="alert">{error}</p>}
        <footer className="eval-row"><button type="submit" disabled={saving}>{saving ? '正在保存…' : '保存测评集'}</button>
          <button type="button" disabled={saving} onClick={close}>取消</button></footer>
      </form>}
  </dialog>;
}

export function EvaluationDatasets() {
  const [items, setItems] = useState<DatasetSummary[] | null>(null);
  const [selection, setSelection] = useState<Selection | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [retry, setRetry] = useState(0);
  const trigger = useRef<HTMLButtonElement | null>(null);
  const createButton = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    setError('');
    void api<DatasetSummary[]>(ROOT, { signal: controller.signal })
      .then((value) => { if (!controller.signal.aborted) setItems(value); })
      .catch((err: Error) => { if (!controller.signal.aborted) setError(err.message); });
    return () => controller.abort();
  }, [retry]);

  useLayoutEffect(() => {
    if (selection || !trigger.current) return;
    (trigger.current.isConnected ? trigger.current : createButton.current)?.focus({ preventScroll: true });
    trigger.current = null;
  }, [selection]);

  const open = (next: Selection, button: HTMLButtonElement) => {
    setError('');
    setNotice('');
    trigger.current = button;
    setSelection(next);
  };
  const remove = async (item: DatasetSummary) => {
    if (!window.confirm(`删除「${item.name}」及其中所有用例？此操作无法撤销。`)) return;
    setDeleting(true);
    setNotice('');
    setError('');
    try {
      await api(itemPath(item.id), { method: 'DELETE' });
      setItems((prior) => (prior ?? []).filter((entry) => entry.id !== item.id));
      setNotice('测评集已删除。');
    } catch (err) { setError((err as Error).message); }
    finally { setDeleting(false); }
  };

  return <section className="plugin-list eval-panel" aria-labelledby="dataset-heading">
    <h2 id="dataset-heading">测评集管理</h2>
    <p>在本地维护成组的用户输入和期望输出。此处不会运行评测。</p>
    <button ref={createButton} className="primary-button" type="button" disabled={!items || deleting}
      onClick={(event) => open({ mode: 'create' }, event.currentTarget)}>新建测评集</button>
    {error && <p className="eval-warning" role="alert">{error}{!items && <> <button type="button" onClick={() => setRetry((value) => value + 1)}>重试</button></>}</p>}
    {notice && <p role="status">{notice}</p>}
    {!items && !error && <p role="status">正在加载测评集列表…</p>}
    {items && (items.length ? <table className="eval-dataset-table" aria-label="测评集列表">
      <thead><tr><th scope="col">序号</th><th scope="col">测评集名称</th><th scope="col">操作</th></tr></thead>
      <tbody>{items.map((item, index) => <tr key={item.id}><td>{index + 1}</td><th scope="row">{item.name}</th>
        <td><div className="eval-row">
          <button type="button" disabled={deleting} onClick={(event) => open({ mode: 'view', id: item.id }, event.currentTarget)}>查看</button>
          <button type="button" disabled={deleting} onClick={(event) => open({ mode: 'edit', id: item.id }, event.currentTarget)}>编辑</button>
          <button type="button" disabled={deleting} onClick={() => void remove(item)}>删除</button>
        </div></td></tr>)}</tbody>
    </table> : <p className="plugin-empty">还没有测评集，可以点击「新建测评集」。</p>)}
    {selection && <DatasetDialog selection={selection} onClose={() => setSelection(null)} onSave={(saved, created) => {
      setItems((prior) => created ? [saved, ...(prior ?? [])] : (prior ?? []).map((entry) => entry.id === saved.id ? saved : entry));
      setSelection(null);
      setNotice(created ? '测评集已新建。' : '测评集已更新。');
    }}/>}
  </section>;
}
```

- [x] **Step 4: 注册标签与样式。** 在 `frontend/src/pages/EvaluationsPage.tsx` 加入 `import { EvaluationDatasets } from '../components/EvaluationDatasets';`，将 `showDimensions` 状态替换为 `const [management, setManagement] = useState<'dimensions' | 'datasets' | null>(null);`。只替换现有运行历史 effect 的 `if (showDimensions) return;` 为 `if (management) return;`，依赖数组中的 `showDimensions` 也改为 `management`。替换导航及内容条件开头，保留原有报告、运行和其他分支：

```tsx
    <nav className="knowledge-tabs" aria-label="评测类别">
      {(['agent', 'harness', 'rag'] as const).map((item) => <button key={item} className={!management && kind === item ? 'active' : ''} aria-pressed={!management && kind === item} onClick={() => {
        setManagement(null); setKind(item); setRunId(''); setReport(null); setError('');
      }}>{names[item]}</button>)}
      <button className={management === 'dimensions' ? 'active' : ''} aria-pressed={management === 'dimensions'} onClick={() => setManagement('dimensions')}>测评维度管理</button>
      <button className={management === 'datasets' ? 'active' : ''} aria-pressed={management === 'datasets'} onClick={() => setManagement('datasets')}>测评集管理</button>
    </nav>
    {management === 'datasets' ? <EvaluationDatasets/> : management === 'dimensions' ? <EvaluationDimensions/> : <>
```

在 `frontend/src/styles.css` 现有评测区末尾追加：

```css
.eval-dataset-table{width:100%;border-collapse:collapse;margin-top:12px}
.eval-dataset-table :is(th,td){padding:8px;text-align:left;vertical-align:top;border-bottom:1px solid #8b8b8b44}
.eval-dataset-table thead{background:#8b8b8b14}
.eval-dataset-table th:first-child{width:3.5em}
.eval-dataset-table th:last-child{width:11em}
.eval-dataset-table .eval-row{margin:0}
.eval-dataset-dialog{box-sizing:border-box;width:min(680px,calc(100% - 24px));max-height:calc(100dvh - 24px);margin:auto;padding:0 18px 14px;border:1px solid var(--line);border-radius:12px;color:var(--ink);background:var(--paper);overflow:auto;overflow-wrap:anywhere}
.eval-dataset-dialog::backdrop{background:#24322a66}
.eval-dataset-dialog>header{position:sticky;top:0;z-index:1;display:flex;align-items:center;justify-content:space-between;gap:12px;padding:12px 0;margin-bottom:12px;background:var(--paper);border-bottom:1px solid var(--line)}
.eval-dataset-dialog>header h3{margin:0}
.eval-dataset-dialog>header button{flex-shrink:0}
.eval-dataset-fields{min-width:0;padding:0;margin:0;border:0}
.eval-dataset-dialog footer{justify-content:flex-end;margin-bottom:0}
```

- [x] **Step 5: 验证 GREEN。** `PYTHONIOENCODING=utf-8 python -m pytest -q tests/test_frontend_evaluation_dimensions.py`。预期测评集和既有维度弹窗、列表滚动测试全部通过，本机必须实际运行浏览器而不是跳过。`npm --prefix frontend run build` 预期 TypeScript 和 Vite 构建成功。

## Task 3: 长列表验收、说明与本地交付

**Files:** `tests/test_frontend_evaluation_dimensions.py`, `README.md`。

- [x] **Step 1: 增加长列表及最新排序检查。** 在 Task 2 浏览器测试的 `records = {}` 处用已有样本替换初始化；创建、重载、编辑和删除后仍需使用真实渲染与鼠标滚动来检查：

```python
    records = {str(index): {'id': str(index), 'name': f'已有测评集 {index}', 'cases': [
        {'input': '已有输入', 'reference_output': '已有输出'},
    ]} for index in range(1, 31)}
```

把新增项修改后 API 校验改为 `assert records['31']['cases'] == [{'input': '如何查订单？', 'reference_output': '打开「订单」'}]`。在删除后重载并 `tab.click()` 处替换空列表断言，验证序号和实际纵向滚动：

```python
            first_row = table.get_by_role('row').nth(1)
            pw.expect(first_row.get_by_role('cell', name='1', exact=True)).to_be_visible()
            pw.expect(first_row.get_by_role('rowheader')).to_have_text('已有测评集 30')
            pw.expect(table.get_by_role('rowheader', name='售后新版')).to_have_count(0)
            first_row.get_by_role('rowheader').hover()
            page.mouse.wheel(0, 10000)
            pw.expect(table.get_by_role('rowheader', name='已有测评集 1', exact=True)).to_be_in_viewport()
```

空列表仍由 Task 1 验证；可在浏览器用例末尾用只返回 `[]` 的列表路由验证空态，无需清空数据库：

```python
            page.unroute(root, mock_api)
            page.route(root, lambda route: route.fulfill(json=[]))
            tab.click()
            pw.expect(page.get_by_text('还没有测评集，可以点击「新建测评集」。')).to_be_visible()
```

- [x] **Step 2: 更新用户说明。** 在 `README.md` 的「测评维度管理」介绍之后加：

```markdown
- **测评集管理**：一个测评集可维护多组用户输入（`input`）和期望输出（`reference_output`），支持多行原文，可查看、编辑和删除。列表按创建顺序倒序排列。测评集只保存在本机，不纳入现有备份，不会触发模型或自动评分。
```

- [x] **Step 3: 运行交付检查。** 执行：

```bash
PYTHONIOENCODING=utf-8 python -m pytest -q tests/test_db.py tests/test_evaluation_datasets.py tests/test_evaluation_dimensions.py tests/test_evaluations.py tests/test_rag_evaluations.py tests/test_frontend_evaluation_dimensions.py
npm --prefix frontend run test
npm --prefix frontend run build
git diff --check
```

预期 pytest、Vitest、生产构建和 diff 检查成功。浏览器用例必须执行；如环境缺浏览器，报告原因与未验收的范围。

- [x] **Step 4: 重启并验证实际应用。** 先确认当前 8765 / 5173 监听进程属于本项目；优先停止已核对的后台任务，避免杀其他项目进程。如果 Windows 残留 Vite 子进程，只在核对命令行和路径后停止。用常规命令启动，再检查前后端和真实 API：

```bash
PYTHONIOENCODING=utf-8 python run.py --no-browser --port 8765
npm --prefix frontend run dev -- --strictPort
```

```bash
curl -fsS http://127.0.0.1:8765/api/health
curl -fsS http://127.0.0.1:5173/api/health
curl -fsS -o /dev/null -w 'Evaluations page: HTTP %{http_code}\n' http://127.0.0.1:5173/evaluations
curl -fsS -o /dev/null -w 'Dataset API: HTTP %{http_code}\n' http://127.0.0.1:5173/api/evaluations/datasets
```

预期两次健康检查均为 `{"status":"ok"}`，两个路由均为 HTTP 200。实际页面点开「测评集管理」并打开、关闭新建弹窗；完整写入流程由隔离测试验证，不在用户数据库写入样本。汇报页面入口和真实验收结果。
