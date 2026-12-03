import { useEffect, useLayoutEffect, useRef, useState, type ClipboardEvent, type KeyboardEvent } from 'react';
import { api } from '../api';
import { parseDatasetClipboard } from '../evaluationDatasetClipboard';

type DatasetCase = { input: string; reference_output: string };
type DatasetSummary = { id: string; name: string };
type DatasetDetail = DatasetSummary & { cases: DatasetCase[] };
type EditorCase = DatasetCase & { key: number };
type Selection = { mode: 'create' } | { mode: 'view' | 'edit'; id: string };
const ROOT = '/evaluations/datasets';
const MAX_CASES = 100;
const MAX_NAME_LENGTH = 120;
const MAX_CASE_TEXT_LENGTH = 8000;
const itemPath = (id: string) => `${ROOT}/${encodeURIComponent(id)}`;
const blankCase = (key: number): EditorCase => ({ key, input: '', reference_output: '' });
const fields = ['input', 'reference_output'] as const;

function DatasetDialog({ selection, onClose, onSave }: {
  selection: Selection; onClose: () => void; onSave: (saved: DatasetSummary, created: boolean) => void;
}) {
  const id = selection.mode === 'create' ? undefined : selection.id;
  const readOnly = selection.mode === 'view';
  const title = readOnly ? '查看测评集' : id ? '编辑测评集' : '新建测评集';
  const dialogRef = useRef<HTMLDialogElement>(null);
  const nextKey = useRef(1);
  const pendingFocus = useRef<number | null>(null);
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

  const focusCell = (key: number, field: keyof DatasetCase) => {
    const cell = dialogRef.current?.querySelector<HTMLTextAreaElement>(`textarea[data-case-key="${key}"][data-case-field="${field}"]`);
    cell?.focus({ preventScroll: true });
    cell?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  };

  useLayoutEffect(() => {
    const key = pendingFocus.current;
    if (key === null) return;
    pendingFocus.current = null;
    focusCell(key, 'input');
  }, [cases]);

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
  const moveCell = (event: KeyboardEvent<HTMLTextAreaElement>, row: number, column: number) => {
    if (event.key !== 'Enter' || event.nativeEvent.isComposing || event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return;
    event.preventDefault();
    if (cases[row + 1]) focusCell(cases[row + 1].key, fields[column]);
  };
  const pasteCells = (event: ClipboardEvent<HTMLTextAreaElement>, row: number, column: number) => {
    const table = parseDatasetClipboard(event.clipboardData.getData('text/plain'));
    if (!table) return;
    event.preventDefault();
    if ('malformed' in table) {
      setError('无法识别表格内容，请从 Excel 重新复制两列用例。');
      return;
    }
    const { rows } = table;
    if (column !== 0 || rows.some((cells) => cells.length !== fields.length)) {
      setError('请从第一列「用户输入」开始粘贴，且每行包含两列。');
      return;
    }
    if (row + rows.length > MAX_CASES) {
      setError(`粘贴后不能超过 ${MAX_CASES} 组用例，未更改表格。`);
      return;
    }
    const wouldOverwrite = rows.some((cells, offset) => fields.some((field, col) => {
      const value = cases[row + offset]?.[field];
      return value && value !== cells[col];
    }));
    if (wouldOverwrite && !window.confirm('粘贴会覆盖已有用例内容，是否继续？')) return;
    const updated = [...cases];
    rows.forEach(([input, reference_output], offset) => {
      const index = row + offset;
      updated[index] = { key: updated[index]?.key ?? nextKey.current++, input, reference_output };
    });
    setCases(updated);
    setError('');
  };
  const save = async () => {
    const normalized = name.trim();
    if (!normalized || !cases.length || cases.some((item) => !item.input.trim() || !item.reference_output.trim())) {
      setError('请填写测评集名称以及每组用例的用户输入和期望输出，不能只输入空白。');
      return;
    }
    if ([...normalized].length > MAX_NAME_LENGTH) {
      setError(`测评集名称不能超过 ${MAX_NAME_LENGTH} 个字符。`);
      return;
    }
    for (const [index, item] of cases.entries()) {
      const field = [...item.input].length > MAX_CASE_TEXT_LENGTH ? '用户输入'
        : [...item.reference_output].length > MAX_CASE_TEXT_LENGTH ? '期望输出' : null;
      if (field) {
        setError(`用例 ${index + 1} 的${field}不能超过 ${MAX_CASE_TEXT_LENGTH} 个字符。`);
        return;
      }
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
        <div className="eval-dataset-case-scroll" role="region" aria-label="用例表格滚动区" tabIndex={0}>
          <table className="eval-dataset-case-table eval-dataset-preview-table" aria-label="测评用例列表">
            <thead><tr>
              <th scope="col">序号</th><th scope="col">用户输入（input）</th>
              <th scope="col">期望输出（reference_output）</th>
            </tr></thead>
            <tbody>{cases.map((item, index) => <tr key={item.key}>
              <th scope="row">{index + 1}</th><td>{item.input}</td><td>{item.reference_output}</td>
            </tr>)}</tbody>
          </table>
        </div>
      </> : <form onSubmit={(event) => { event.preventDefault(); if (!saving) void save(); }}>
        <fieldset className="eval-dataset-fields" disabled={saving}>
          <label>测评集名称<input required value={name} onChange={(event) => setName(event.target.value)}/></label>
          <p className="eval-dataset-entry-hint" id="dataset-entry-hint">Tab 切换单元格，Enter 移到下一行，Shift+Enter 在格内换行。可从 Excel 复制两列，从「用户输入」格粘贴。</p>
          <div className="eval-dataset-case-scroll">
            <table className="eval-dataset-case-table eval-dataset-entry-table" aria-label="用例录入表" aria-describedby="dataset-entry-hint">
              <thead><tr>
                <th scope="col">序号</th><th scope="col">用户输入（input）</th>
                <th scope="col">期望输出（reference_output）</th><th scope="col">操作</th>
              </tr></thead>
              <tbody>{cases.map((item, index) => <tr key={item.key}>
                <th scope="row">{index + 1}</th>
                <td><textarea required rows={3} aria-label={`用例 ${index + 1} 用户输入`} data-case-key={item.key} data-case-field="input"
                  value={item.input} onChange={(event) => change(item.key, 'input', event.target.value)}
                  onKeyDown={(event) => moveCell(event, index, 0)} onPaste={(event) => pasteCells(event, index, 0)}/></td>
                <td><textarea required rows={3} aria-label={`用例 ${index + 1} 期望输出`} data-case-key={item.key} data-case-field="reference_output"
                  value={item.reference_output} onChange={(event) => change(item.key, 'reference_output', event.target.value)}
                  onKeyDown={(event) => moveCell(event, index, 1)} onPaste={(event) => pasteCells(event, index, 1)}/></td>
                <td><button type="button" aria-label={`移除用例 ${index + 1}`} disabled={cases.length === 1}
                  onClick={() => setCases((items) => items.length > 1 ? items.filter((entry) => entry.key !== item.key) : items)}>移除</button></td>
              </tr>)}</tbody>
            </table>
          </div>
          <button type="button" disabled={cases.length >= MAX_CASES} onClick={() => {
            const item = blankCase(nextKey.current++);
            pendingFocus.current = item.key;
            setCases((items) => items.length < MAX_CASES ? [...items, item] : items);
          }}><span aria-hidden="true">＋ </span>添加用例</button>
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
