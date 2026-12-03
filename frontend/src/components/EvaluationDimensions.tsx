import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { api } from '../api';
import { evaluationDimensionRows, serializeDimension, type DimensionDraft, type EvaluationDimension } from '../evaluations';

const ROOT = '/evaluations/dimensions';
const itemPath = (id: string) => `${ROOT}/${encodeURIComponent(id)}`;
const emptyDraft = (scenario_type: string): DimensionDraft => ({ name: '', scenario_type, description: '', prompt: '' });

type Editor = { id?: string; draft: DimensionDraft };

export function EvaluationDimensions() {
  const [dimensions, setDimensions] = useState<EvaluationDimension[] | null>(null);
  const [scenario, setScenario] = useState('');
  const [editor, setEditor] = useState<Editor | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [reload, setReload] = useState(0);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const filterRef = useRef<HTMLSelectElement>(null);
  const editing = editor !== null;
  const scenarios = [...new Set(dimensions?.map((item) => item.scenario_type))];
  const filterOptions = scenario && !scenarios.includes(scenario) ? [...scenarios, scenario] : scenarios;
  const rows = evaluationDimensionRows(dimensions ?? [], scenario);

  useLayoutEffect(() => {
    if (editing) {
      const dialog = dialogRef.current;
      dialog?.showModal();
      return () => dialog?.close();
    }
    const trigger = triggerRef.current;
    if (trigger) {
      (trigger.isConnected && !trigger.disabled ? trigger : filterRef.current)?.focus({ preventScroll: true });
      triggerRef.current = null;
    }
  }, [editing]);

  useEffect(() => {
    const controller = new AbortController();
    setError('');
    void api<EvaluationDimension[]>(ROOT, { signal: controller.signal })
      .then((items) => { if (!controller.signal.aborted) setDimensions(items); })
      .catch((err: Error) => { if (!controller.signal.aborted) setError(err.message); });
    return () => controller.abort();
  }, [reload]);

  const operation = async (action: () => Promise<void>) => {
    setBusy(true);
    setError('');
    setNotice('');
    try { await action(); } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  };
  const openEditor = (next: Editor, trigger: HTMLButtonElement) => {
    triggerRef.current = trigger;
    setError('');
    setNotice('');
    setEditor(next);
  };
  const closeEditor = () => {
    if (busy) return;
    setEditor(null);
    setError('');
  };
  const editField = (field: keyof DimensionDraft, value: string) => {
    setEditor((prior) => prior && { ...prior, draft: { ...prior.draft, [field]: value } });
  };
  const save = (current: Editor) => void operation(async () => {
    const draft = serializeDimension(current.draft);
    if (Object.values(draft).some((value) => !value.trim())) throw new Error('请填写所有字段，不能只输入空白。');
    const saved = await api<EvaluationDimension>(current.id ? itemPath(current.id) : ROOT, {
      method: current.id ? 'PUT' : 'POST', body: JSON.stringify(draft),
    });
    setDimensions((items) => current.id
      ? (items ?? []).map((item) => item.id === current.id ? saved : item)
      : [...(items ?? []), saved]);
    if (!current.id && scenario && saved.scenario_type !== scenario) setScenario(saved.scenario_type);
    setEditor(null);
    setNotice(current.id ? '维度已更新。' : '维度已新增。');
  });
  const remove = (dimension: EvaluationDimension) => {
    if (!window.confirm(`删除「${dimension.name}」？此操作无法撤销。`)) return;
    void operation(async () => {
      await api(itemPath(dimension.id), { method: 'DELETE' });
      setDimensions((items) => (items ?? []).filter((item) => item.id !== dimension.id));
      if (editor?.id === dimension.id) setEditor(null);
      setNotice('维度已删除。');
    });
  };
  const copy = async (prompt: string) => {
    setNotice('');
    setError('');
    try {
      await navigator.clipboard.writeText(prompt);
      setNotice('完整 Prompt 已复制。');
    } catch {
      setError('无法写入剪贴板，请手动选中完整 Prompt 后复制。');
    }
  };

  return <section className="plugin-list eval-panel" aria-labelledby="dimension-heading">
    <h2 id="dimension-heading">测评维度管理</h2>
    <p>在本地维护场景评分标准。这里不会运行模型或更改现有评测。</p>
    <div className="eval-row eval-dimension-toolbar">
      <label>按场景类型筛选<select ref={filterRef} value={scenario} disabled={busy || !dimensions} onChange={(event) => setScenario(event.target.value)}>
        <option value="">全部场景</option>
        {filterOptions.map((item) => <option key={item} value={item}>{item}</option>)}
      </select></label>
      <button type="button" className="primary-button" disabled={busy || !dimensions || editing}
        onClick={(event) => openEditor({ draft: emptyDraft(scenario) }, event.currentTarget)}>新增维度</button>
    </div>
    {error && !editor && <p className="eval-warning" role="alert">{error}{!dimensions && <> <button type="button" onClick={() => setReload((value) => value + 1)}>重试</button></>}</p>}
    {notice && <p role="status">{notice}</p>}
    {!dimensions && !error && <p role="status">正在加载测评维度…</p>}
    {editor && <dialog ref={dialogRef} className="eval-dimension-editor" aria-labelledby="dimension-editor-title"
      onCancel={(event) => { event.preventDefault(); closeEditor(); }}>
      <header className="eval-dimension-editor-header">
        <h3 id="dimension-editor-title">{editor.id ? '编辑维度' : '新增维度'}</h3>
        <button type="button" disabled={busy} onClick={closeEditor}>返回列表</button>
      </header>
      <form onSubmit={(event) => { event.preventDefault(); if (!busy) save(editor); }}>
        <fieldset className="eval-dimension-editor-fields" disabled={busy}>
          <div className="eval-row">
            <label>维度名称<input autoFocus required maxLength={120} value={editor.draft.name} onChange={(e) => editField('name', e.target.value)}/></label>
            <label>场景类型<input required maxLength={120} list="evaluation-dimension-scenarios" value={editor.draft.scenario_type}
              placeholder="例如：智能客服-产品问答" onChange={(e) => editField('scenario_type', e.target.value)}/></label>
            <datalist id="evaluation-dimension-scenarios">{scenarios.map((item) => <option key={item} value={item}/>)}</datalist>
          </div>
          <label>维度描述<textarea required rows={3} maxLength={2000} value={editor.draft.description} onChange={(e) => editField('description', e.target.value)}/></label>
          <label>Prompt<textarea required rows={7} maxLength={8000} value={editor.draft.prompt}
            placeholder={'例如：5 分：…\n3 分：…\n1 分：…'} onChange={(e) => editField('prompt', e.target.value)}/></label>
        </fieldset>
        {error && <p className="eval-warning" role="alert">{error}</p>}
        <footer className="eval-row">
          <button type="submit" disabled={busy}>{busy ? '正在保存…' : '保存维度'}</button>
          <button type="button" disabled={busy} onClick={closeEditor}>取消</button>
        </footer>
      </form>
    </dialog>}
    {dimensions && (rows.length > 0
      ? <div className="eval-dimension-table" role="region" aria-label="测评维度表格" tabIndex={0}>
          <table>
            <colgroup><col className="eval-dimension-number"/><col className="eval-dimension-name"/><col className="eval-dimension-scenario"/><col/><col className="eval-dimension-rubric"/><col className="eval-dimension-actions"/></colgroup>
            <thead><tr>{['序号', '维度名称', '场景类型', '维度描述', 'Prompt 预览', '操作'].map((label) => <th key={label} scope="col">{label}</th>)}</tr></thead>
            <tbody>{rows.map(({ dimension, number }) => <tr key={dimension.id}>
              <td>{number}</td><th scope="row">{dimension.name}</th><td>{dimension.scenario_type}</td>
              <td className="eval-dimension-description">{dimension.description}</td>
              <td><details className="eval-dimension-prompt">
                <summary>查看完整 Prompt</summary>
                <pre className="eval-answer">{dimension.prompt}</pre>
                <button type="button" onClick={() => void copy(dimension.prompt)}>复制 Prompt</button>
              </details><p className="eval-dimension-excerpt" aria-hidden="true">{dimension.prompt}</p></td>
              <td><div className="eval-dimension-buttons">
                <button type="button" disabled={busy || editing}
                  onClick={(event) => openEditor({ id: dimension.id, draft: serializeDimension(dimension) }, event.currentTarget)}>编辑</button>
                <button type="button" disabled={busy || !!editor} onClick={() => remove(dimension)}>删除</button>
              </div></td>
            </tr>)}</tbody>
          </table>
        </div>
      : <p className="plugin-empty">{scenario ? '该场景没有测评维度。' : '还没有测评维度，可以点击「新增维度」。'}</p>)}
  </section>;
}
