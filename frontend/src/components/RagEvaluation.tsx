import { useEffect, useState } from 'react';
import { api } from '../api';
import type { RunDetail } from '../evaluations';
import type { KnowledgeChoice, KnowledgeMode } from '../knowledgeSearch';
import { emptyRagCase, emptyRagSuite, formatRagScore, serializeRagSuite } from '../ragEvaluation';
import type { RagAggregate, RagCase, RagDocument, RagModeResult, RagSuite, RagSuiteDraft } from '../ragEvaluation';

const SUITES = '/evaluations/rag-suites';
const modes: Record<KnowledgeMode, string> = { lexical: '全文（BM25）', semantic: '语义（向量）', hybrid: '混合' };
const outcomeNames: Record<string, string> = { completed: '已检索', empty: '未命中', degraded: '降级', partial: '索引不完整', unavailable: '不可用', index_changed: '评测条件已变更', timeout: '超时', error: '运行错误' };
type Document = { id: string; filename: string };

function RagCaseEditor({ item, index, documents, onChange, remove }: {
  item: RagCase; index: number; documents: Document[]; onChange: (item: RagCase) => void; remove?: () => void;
}) {
  return <fieldset className="eval-case">
    <legend>查询 {index + 1}</legend>
    <label>查询文本<textarea rows={2} maxLength={2000} required value={item.query} onChange={(e) => onChange({ ...item, query: e.target.value })}/></label>
    <label>添加相关文档<select aria-label={`查询 ${index + 1} 的相关文档`} value="" onChange={(e) => {
      if (e.target.value) onChange({ ...item, expected_document_ids: [...item.expected_document_ids, e.target.value] });
    }} disabled={item.expected_document_ids.length >= 50}>
      <option value="">{documents.length ? '从所选知识库添加，可选多篇' : '请先选择包含文件的知识库'}</option>
      {documents.filter((doc) => !item.expected_document_ids.includes(doc.id)).map((doc) => <option key={doc.id} value={doc.id}>{doc.filename}</option>)}
    </select></label>
    {item.expected_document_ids.length > 0 ? <ul className="eval-rag-documents">{item.expected_document_ids.map((id) => <li key={id}>
      {documents.find((doc) => doc.id === id)?.filename ?? '文档已删除或未加载'}
      <button type="button" aria-label={`移除相关文档 ${documents.find((doc) => doc.id === id)?.filename ?? id}`} onClick={() => onChange({ ...item, expected_document_ids: item.expected_document_ids.filter((value) => value !== id) })}>移除</button>
    </li>)}</ul> : <small>至少标注一篇相关文档。</small>}
    {remove && <div className="eval-row"><button type="button" onClick={remove}>移除查询</button></div>}
  </fieldset>;
}

export function RagSuiteEditor({ active, onStarted }: { active: boolean; onStarted: (id: string) => void }) {
  const [suites, setSuites] = useState<RagSuite[]>([]);
  const [libraries, setLibraries] = useState<KnowledgeChoice[]>([]);
  const [documents, setDocuments] = useState<Document[]>([]);
  const [suiteId, setSuiteId] = useState('');
  const [draft, setDraft] = useState<RagSuiteDraft>(emptyRagSuite);
  const [acknowledged, setAcknowledged] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [loadedBase, setLoadedBase] = useState('');
  const saved = suites.find((item) => item.id === suiteId);
  const payload = serializeRagSuite(draft);
  const dirty = !saved || JSON.stringify(serializeRagSuite(saved)) !== JSON.stringify(payload);
  const currentDocuments = loadedBase === draft.base_id ? documents : [];
  const library = libraries.find((item) => item.id === draft.base_id);
  const needsConsent = draft.modes.some((mode) => mode !== 'lexical') && typeof library?.remote_embedding === 'object' && !!library.remote_embedding?.authorized;
  const canSave = !!(payload.base_id && payload.name && payload.modes.length && (!library?.search_modes || payload.modes.every((mode) => library.search_modes?.includes(mode))) && payload.cases.every((item) =>
    item.query && item.expected_document_ids.length && item.expected_document_ids.every((id) => currentDocuments.some((doc) => doc.id === id))));

  useEffect(() => {
    const controller = new AbortController();
    const init = { signal: controller.signal };
    void Promise.all([api<RagSuite[]>(SUITES, init), api<KnowledgeChoice[]>('/knowledge-bases', init)])
      .then(([nextSuites, nextLibraries]) => { if (!controller.signal.aborted) { setSuites(nextSuites); setLibraries(nextLibraries); } })
      .catch((err: Error) => { if (!controller.signal.aborted) setError(err.message); });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!draft.base_id) return;
    const base = draft.base_id;
    const controller = new AbortController();
    void api<Document[]>(`/knowledge-bases/${encodeURIComponent(base)}/documents`, { signal: controller.signal })
      .then((next) => { if (!controller.signal.aborted) { setDocuments(next); setLoadedBase(base); } })
      .catch((err: Error) => { if (!controller.signal.aborted) setError(err.message); });
    return () => controller.abort();
  }, [draft.base_id]);

  const operation = async (callback: () => Promise<void>) => {
    setBusy(true); setError('');
    try { await callback(); } catch (err) { setError((err as Error).message); } finally { setBusy(false); }
  };
  const selectSuite = (id: string) => {
    setSuiteId(id); setDraft(suites.find((item) => item.id === id) ?? emptyRagSuite()); setAcknowledged(false);
  };
  const save = () => void operation(async () => {
    const suite = await api<RagSuite>(suiteId ? `${SUITES}/${suiteId}` : SUITES, { method: suiteId ? 'PUT' : 'POST', body: JSON.stringify(payload) });
    setSuites((items) => [suite, ...items.filter((item) => item.id !== suite.id)]);
    setSuiteId(suite.id); setDraft(suite); setAcknowledged(false);
  });
  const start = () => void operation(async () => {
    try {
      const { id } = await api<{ id: string }>('/evaluations/runs', { method: 'POST', body: JSON.stringify({ kind: 'rag', suite_id: suiteId, acknowledged }) });
      onStarted(id);
    } finally { setAcknowledged(false); }
  });

  return <section className="plugin-list eval-panel"><h2>RAG 检索用例集</h2>
    <p>为每条查询标注相关文档，用同一批用例对比不同检索方式。只评检索，不调用聊天模型。</p>
    {error && <p role="alert" className="eval-warning">{error}</p>}
    <div className="eval-row"><label>已保存的 RAG 用例集<select value={suiteId} onChange={(e) => selectSuite(e.target.value)} disabled={busy}>
      <option value="">新建 RAG 用例集</option>{suites.map((suite) => <option key={suite.id} value={suite.id}>{suite.name}</option>)}
    </select></label>{saved && <button type="button" disabled={busy} onClick={() => {
      if (window.confirm('删除此 RAG 用例集？历史报告会保留。')) void operation(async () => {
        await api(`${SUITES}/${suiteId}`, { method: 'DELETE' }); setSuites((items) => items.filter((item) => item.id !== suiteId)); selectSuite('');
      });
    }}>删除用例集</button>}</div>
    <form onSubmit={(event) => { event.preventDefault(); save(); }}>
      <fieldset className="eval-rag-form" disabled={busy}>
        <div className="eval-row">
          <label>目标知识库<select aria-label="目标知识库" required value={draft.base_id} onChange={(e) => {
            setAcknowledged(false); const choices = libraries.find((item) => item.id === e.target.value)?.search_modes;
            const nextModes = choices ? draft.modes.filter((mode) => choices.includes(mode)) : draft.modes;
            setDraft({ ...draft, base_id: e.target.value, modes: nextModes.length ? nextModes : ['lexical'], cases: draft.cases.map((item) => ({ ...item, expected_document_ids: [] })) });
          }}><option value="">请选择</option>{draft.base_id && !libraries.some((item) => item.id === draft.base_id) && <option value={draft.base_id}>知识库已不存在</option>}
            {libraries.map((library) => <option key={library.id} value={library.id}>{library.name}</option>)}
          </select></label>
          <label>RAG 用例集名称<input required maxLength={120} value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })}/></label>
          <label>Top K<select aria-label="Top K" value={draft.top_k} onChange={(e) => setDraft({ ...draft, top_k: Number(e.target.value) })}>
            {[1, 2, 3, 4, 5].map((value) => <option key={value} value={value}>{value}</option>)}</select></label>
        </div>
        <div className="eval-row" role="group" aria-label="比较的检索方式">{(Object.entries(modes) as [KnowledgeMode, string][]).filter(([mode]) => !library?.search_modes || library.search_modes.includes(mode)).map(([mode, label]) =>
          <label className="eval-consent" key={mode}><input type="checkbox" checked={draft.modes.includes(mode)} onChange={(e) => {
            setAcknowledged(false); setDraft({ ...draft, modes: e.target.checked ? [...draft.modes, mode] : draft.modes.filter((value) => value !== mode) });
          }}/>{label}</label>)}</div>
        {!draft.modes.length && <small className="eval-warning">至少选择一种检索方式。</small>}
        {draft.cases.map((item, index) => <RagCaseEditor key={index} item={item} index={index} documents={currentDocuments}
          onChange={(next) => setDraft((prior) => ({ ...prior, cases: prior.cases.map((entry, i) => index === i ? next : entry) }))}
          remove={draft.cases.length > 1 ? () => setDraft({ ...draft, cases: draft.cases.filter((_, i) => i !== index) }) : undefined}/>)}
        <div className="eval-row"><button type="button" disabled={draft.cases.length >= 30} onClick={() => setDraft({ ...draft, cases: [...draft.cases, emptyRagCase()] })}>添加查询</button>
          <button type="submit" disabled={!canSave || !dirty}>保存 RAG 用例集</button></div>
      </fieldset>
    </form>
    <div className="eval-callout">
      <p>前 K 个直接命中块按文档去重；不把相邻上下文计作命中。仅全文不调用 Embedding。</p>
      {needsConsent && <label className="eval-consent"><input type="checkbox" checked={acknowledged} onChange={(e) => setAcknowledged(e.target.checked)}/>
        我确认：若启用了远程 Embedding，允许将本次评测的查询发送给该服务。</label>}
      <button className="primary-button" type="button" disabled={busy || active || !canSave || dirty || (needsConsent && !acknowledged)} onClick={start}>运行 RAG 评测</button>
    </div>
  </section>;
}

function MetricsTable({ label, entries, k }: { label: string; entries: Partial<Record<KnowledgeMode, RagAggregate>>; k?: number }) {
  return <div className="eval-rag-table"><table aria-label={label}>
    <thead><tr><th scope="col">模式</th><th scope="col">有效 / 总数</th><th scope="col">命中率@{k}</th><th scope="col">召回率@{k}</th>
      <th scope="col">MRR@{k}</th><th scope="col">中位耗时</th></tr></thead>
    <tbody>{(Object.entries(entries) as [KnowledgeMode, RagAggregate][]).map(([mode, item]) => <tr key={mode}><th scope="row">{modes[mode]}</th>
      <td>{item.valid} / {item.total}</td><td>{formatRagScore(item.hit_rate, true)}</td><td>{formatRagScore(item.recall, true)}</td>
      <td>{formatRagScore(item.mrr)}</td><td>{item.median_ms === null ? '—' : `${item.median_ms.toFixed(1)} ms`}</td></tr>)}</tbody>
  </table></div>;
}

function RagModeOutcome({ entry, expected }: { entry: RagModeResult; expected: RagDocument[] }) {
  return <section className="eval-rag-outcome">
    <strong>{modes[entry.mode]} · {outcomeNames[entry.status] ?? entry.status}</strong> <small>{entry.duration_ms.toFixed(1)} ms</small>
    {entry.effective_mode && entry.effective_mode !== entry.mode && <p>实际使用：{modes[entry.effective_mode]}</p>}
    {entry.metrics ? <p>首命中：{entry.metrics.first_rank === null ? '未命中' : `第 ${entry.metrics.first_rank} 名`} · 召回率 {formatRagScore(entry.metrics.recall, true)}</p>
      : <p className="eval-warning">不计入得分{entry.reason && `：${entry.reason}`}</p>}
    {entry.documents.length ? <ol>{entry.documents.map((doc) => <li key={doc.document_id}>{doc.filename}{expected.some((target) => target.document_id === doc.document_id) && ' · 相关'}</li>)}</ol>
      : <p>未返回文档。</p>}
    {!!entry.missing_document_ids.length && <p>漏召回：{entry.missing_document_ids.map((id) => expected.find((doc) => doc.document_id === id)?.filename ?? id).join('、')}</p>}
  </section>;
}

export function RagReport({ report }: { report: RunDetail }) {
  const summary = report.rag_summary;
  if (!summary) return null;
  const snapshot = report.snapshot;
  return <section aria-label="RAG 检索报告">
    <p>知识库：{snapshot.base_name} · Top K = {snapshot.top_k}。耗时会受模型加载、索引缓存和远程服务影响。</p>
    <h4>各模式全部有效查询</h4>
    <MetricsTable label="各模式得分" entries={summary.modes} k={snapshot.top_k}/>
    {(snapshot.modes?.length ?? 0) > 1 && <><h4>共同有效查询对比</h4>
      {summary.common_count ? <MetricsTable label="共同有效查询得分" entries={summary.common} k={snapshot.top_k}/>
        : <p>暂无共同有效查询，暂不可直接比较这些模式。</p>}</>}
    <p><small>未命中计零；降级、不可用和索引变更不计分。展开查询可看实际排名与漏召回文档。</small></p>
    {report.results.map((result) => {
      const item = snapshot.cases.find((value) => value.id === result.id);
      return <details key={result.id} className="eval-result"><summary>{result.name} · {item?.query}</summary>
        <p>标注相关文档：{item?.expected_documents?.map((doc) => doc.filename).join('、')}</p>
        {result.reason && <p className="eval-warning">{result.reason}</p>}
        {result.modes?.map((entry) => <RagModeOutcome key={entry.mode} entry={entry} expected={item?.expected_documents ?? []}/>)}
      </details>;
    })}
  </section>;
}
