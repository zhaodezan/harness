import { useEffect, useReducer, useState } from 'react';
import { api, ApiError } from '../api';
import { KnowledgeModePicker } from '../components/KnowledgeSearchPicker';
import { KnowledgeIndexSettings } from '../components/KnowledgeIndexSettings';
import type { ChunkSettings, IndexPolicy, RemoteProfile, VectorMode } from '../components/KnowledgeIndexSettings';
import { KnowledgeFirstImport } from '../components/KnowledgeFirstImport';
import { KnowledgeDocumentDetails } from '../components/KnowledgeDocumentDetails';
import type { ImportFailure } from '../components/KnowledgeFirstImport';
import { indexProgressLabel, summarizeKnowledgeImport } from '../knowledgeImportProgress';
import type { IndexProgress } from '../knowledgeImportProgress';
import { locatorLabel, sourceHref } from '../knowledgeSearch';
import type { KnowledgeMode, KnowledgeSource } from '../knowledgeSearch';

type KnowledgeBase = { id: string; name: string; document_count: number; ready_count: number; failed_count: number; rebuilding: boolean; index_error?: string | null; settings: ChunkSettings;
  settings_configured: boolean; index_settings_locked: boolean; vector_mode: VectorMode; remote_embedding: RemoteProfile | null; search_modes: KnowledgeMode[] };
type Document = { id: string; filename: string; size_bytes: number | null; search_status: string; index_progress?: IndexProgress | null; index_error?: string | null; unsearchable_pages: number; original_available: boolean; error: string | null; created_at: string };
type PendingImport = { base: KnowledgeBase; files: File[] };
type RejectedUpload = ImportFailure & { file: File; outcomeUnknown?: boolean };
type FirstImportResult = { documents: Document[]; failures: ImportFailure[] };
type Segment = { chunk_id: string; ordinal: number; text: string; direct_hit: boolean; lexical_rank: number | null; semantic_rank: number | null };
type SearchResult = { requested_mode: KnowledgeMode; effective_mode: KnowledgeMode | null; status: string; reason: string | null; groups: { source: KnowledgeSource; segments: Segment[] }[] };
const fileStatuses: Record<string, string> = { indexing: '正在建立索引', searchable: '可搜索', lexical_only: '暂仅关键词搜索', no_text: '未找到可搜索文本', failed: '处理失败' };
const modeNames = { lexical: '全文检索', semantic: '语义检索', hybrid: '混合检索' };

export function KnowledgeBasePage() {
  const [bases, setBases] = useState<KnowledgeBase[]>([]);
  const [selectedId, setSelectedId] = useState('');
  const [documents, setDocuments] = useState<Document[]>([]);
  const [name, setName] = useState('');
  const [tab, setTab] = useState<'files' | 'search' | 'settings'>('files');
  const [query, setQuery] = useState('');
  const [mode, setMode] = useState<KnowledgeMode>('hybrid');
  const [results, setResults] = useState<SearchResult | null>(null);
  const [error, setError] = useState('');
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);
  const [uploadingCount, setUploadingCount] = useState(0);
  const [importBatch, setImportBatch] = useState<{ baseId: string; ids: string[] } | null>(null);
  const [pendingImport, setPendingImport] = useState<PendingImport | null>(null);
  const [documentDetails, setDocumentDetails] = useState<{ path: string; filename: string } | null>(null);
  const [rejectedUploads, setRejectedUploads] = useState<Record<string, RejectedUpload[]>>({});
  const rejected = rejectedUploads[selectedId] ?? [];
  const [documentRefresh, refreshDocuments] = useReducer((revision: number) => revision + 1, 0);
  const selected = bases.find((base) => base.id === selectedId);
  const batch = importBatch?.baseId === selectedId ? summarizeKnowledgeImport(importBatch.ids, documents) : null;
  const refresh = async (signal?: AbortSignal) => {
    const items = await api<KnowledgeBase[]>('/knowledge-bases', { signal });
    if (!signal?.aborted) { setBases(items); setSelectedId((current) => items.some((item) => item.id === current) ? current : (items[0]?.id ?? '')); }
  };
  useEffect(() => { const c = new AbortController(); void refresh(c.signal).catch((e: Error) => { if (!c.signal.aborted) setError(e.message); }); return () => c.abort(); }, []);
  useEffect(() => { setDocuments([]); setResults(null); setMode('hybrid'); setTab('files'); }, [selectedId]);
  useEffect(() => {
    if (!selectedId) return;
    const c = new AbortController();
    let timer: number | undefined;
    let refreshingBases = false;
    const poll = async () => {
      try {
        const items = await api<Document[]>(`/knowledge-bases/${selectedId}/documents`, { signal: c.signal });
        if (c.signal.aborted) return;
        setDocuments(items);
        if (!refreshingBases) {
          refreshingBases = true;
          void refresh(c.signal).catch((e: Error) => { if (!c.signal.aborted) setError(e.message); })
            .finally(() => { refreshingBases = false; });
        }
      } catch (e) {
        if (!c.signal.aborted) setError((e as Error).message);
      } finally {
        if (!c.signal.aborted) timer = window.setTimeout(() => void poll(), 1800);
      }
    };
    void poll();
    return () => { c.abort(); window.clearTimeout(timer); };
  }, [selectedId, documentRefresh]);
  const operation = async (fn: () => Promise<void>) => {
    setBusy(true); setError(''); setStatus('');
    try { await fn(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };
  const prefix = `/knowledge-bases/${selectedId}`;
  const recordUpload = (baseId: string, items: Document[]) => {
    setDocuments((previous) => {
      const existing = new Set(previous.map((doc) => doc.id));
      return [...items.filter((item) => !existing.has(item.id)), ...previous];
    });
    setImportBatch({ baseId, ids: items.map((item) => item.id) });
  };
  const dismissRejected = (item: RejectedUpload) => {
    setRejectedUploads((previous) => ({ ...previous, [selectedId]: (previous[selectedId] ?? []).filter((entry) => entry !== item) }));
  };
  const uploadDirect = (files: File[], retry?: RejectedUpload) => {
    setUploadingCount(files.length);
    void operation(async () => {
      try {
        const form = new FormData(); files.forEach((file) => form.append('files', file));
        recordUpload(selectedId, await api<Document[]>(`${prefix}/documents`, { method: 'POST', body: form }));
        if (retry) dismissRejected(retry);
      } catch (issue) {
        if (!retry || (issue instanceof ApiError && issue.status < 500 && issue.status !== 408)) throw issue;
        setRejectedUploads((previous) => ({ ...previous, [selectedId]: (previous[selectedId] ?? []).map((entry) =>
          entry === retry ? { ...entry, outcomeUnknown: true, message: '无法确认保存结果。请先在文件列表中核对，避免重复导入。' } : entry) }));
      } finally {
        setUploadingCount(0);
        refreshDocuments();
      }
    });
  };
  const upload = (files: FileList | null) => {
    if (!files?.length || !selected || busy || pendingImport) return;
    const picked = Array.from(files);
    if (selected.index_settings_locked) uploadDirect(picked);
    else setPendingImport({ base: selected, files: picked });
  };
  const submitFirstImport = async (baseId: string, files: File[], policy: IndexPolicy) => {
    setBusy(true);
    setError('');
    setStatus('');
    setUploadingCount(files.length);
    try {
      const form = new FormData(); files.forEach((file) => form.append('files', file));
      form.append('index_settings', JSON.stringify(policy));
      const result = await api<FirstImportResult>(`/knowledge-bases/${baseId}/documents/first-import`, { method: 'POST', body: form });
      if (result.documents.length) {
        recordUpload(baseId, result.documents);
        setBases((bases) => bases.map((base) => base.id === baseId ? { ...base, index_settings_locked: true } : base));
        setRejectedUploads((previous) => ({ ...previous, [baseId]: result.failures.map((entry) => ({ ...entry, file: files[entry.index] })) }));
      }
      return { saved: result.documents.length, failures: result.failures };
    } finally {
      refreshDocuments();
      setUploadingCount(0);
      setBusy(false);
    }
  };
  const searchMode = selected?.search_modes?.includes(mode) === false ? 'lexical' : mode;
  const search = () => void operation(async () => {
    setResults(await api<SearchResult>(`${prefix}/search`, { method: 'POST', body: JSON.stringify({ query, limit: 5, mode: searchMode }) }));
  });
  return <section className="knowledge-base-page">
    <div className="knowledge-page-heading"><div><div className="eyebrow">LOCAL DOCUMENTS</div><h1>知识库</h1><p>创建知识库并添加文件，索引在后台建立。</p></div></div>
    {error && <div className="plugin-message error" role="alert">{error}<button onClick={() => setError('')}>×</button></div>}
    {status && <div className="plugin-message" role="status">{status}<button onClick={() => setStatus('')}>×</button></div>}
    <div className="knowledge-layout">
      <section className="plugin-list knowledge-base-list"><div className="plugin-list-head"><h2>知识库</h2></div><form className="knowledge-create" onSubmit={(e) => { e.preventDefault(); void operation(async () => { const base = await api<KnowledgeBase>('/knowledge-bases', { method: 'POST', body: JSON.stringify({ name: name.trim() }) }); setName(''); await refresh(); setSelectedId(base.id); }); }}><input value={name} onChange={(e) => setName(e.target.value)} placeholder="新知识库名称"/><button disabled={busy || !name.trim()} className="primary-button">创建</button></form>
        {bases.map((base) => <button disabled={busy} className={`knowledge-base-item ${base.id === selectedId ? 'active' : ''}`} key={base.id} onClick={() => setSelectedId(base.id)}><strong>{base.name}</strong><small>{base.document_count} 个文件{base.rebuilding ? ' · 重建中' : ''}</small></button>)}
      </section>
      <section className="plugin-list knowledge-detail"><div className="plugin-list-head"><h2>{selected?.name ?? '选择一个知识库'}</h2>{selected && <div className="knowledge-actions">
        <button disabled={busy} onClick={() => { const next = window.prompt('输入新的知识库名称', selected.name); if (next?.trim()) void operation(async () => { await api(prefix, { method: 'PATCH', body: JSON.stringify({ name: next.trim() }) }); await refresh(); }); }}>重命名</button>
        <button disabled={busy} onClick={() => { if (window.confirm('删除此知识库及其文件？')) void operation(async () => { await api(prefix, { method: 'DELETE' }); await refresh(); }); }}>删除</button></div>}</div>
      {selected && <>
        <nav className="knowledge-tabs" aria-label="知识库详情">{([['files', '文件'], ['search', '测试搜索'], ['settings', '高级设置']] as const).map(([key, label]) => <button disabled={busy} className={tab === key ? 'active' : ''} key={key} onClick={() => setTab(key)}>{label}</button>)}</nav>
        {selected.rebuilding && <p className="plugin-helper">{selected.index_error ? `重建未完成：${selected.index_error}。当前仍使用已有索引，请到文件列表重试。` : '正在重建索引，当前仍使用已有索引。'}</p>}
        {tab === 'files' && <>
          {!selected.index_settings_locked && <p className="plugin-helper">首次添加文件时，可以设置入库配置并预览切分。</p>}
          <label className="knowledge-upload" onDragOver={(e) => e.preventDefault()} onDrop={(e) => { e.preventDefault(); upload(e.dataTransfer.files); }}>
            <strong>添加文件 / 拖入文件</strong><small>.md、.markdown、.txt、.json、.csv、.pdf、.docx</small>
            <input disabled={busy} type="file" multiple accept=".md,.markdown,.txt,.json,.csv,.pdf,.docx" onChange={(e) => { upload(e.target.files); e.target.value = ''; }}/>
          </label>
          <div role="status" aria-atomic="true">
            {uploadingCount > 0 ? <p className="plugin-helper">正在上传 {uploadingCount} 个文件…</p> : batch && batch.total > 0 &&
              <p className="plugin-helper">已处理 {batch.processed} / {batch.total} 个文件
                {batch.searchable > 0 && ` · 可搜索 ${batch.searchable}`}
                {batch.lexical_only > 0 && ` · 仅关键词搜索 ${batch.lexical_only}`}
                {batch.no_text > 0 && ` · 无可搜索文本 ${batch.no_text}`}
                {batch.failed > 0 && ` · 失败 ${batch.failed}`}
              </p>}
          </div>
          {!!rejected.length && <section className="knowledge-rejected-uploads" aria-label="导入异常的文件">
            <h3>导入异常的文件</h3>
            <ul className="knowledge-first-import-files">{rejected.map((item) => <li key={item.index}>
              <span>{item.filename}<small className="knowledge-error">{item.message}</small></span>
              <div className="knowledge-actions">
                <button type="button" disabled={busy || !selected.index_settings_locked || item.outcomeUnknown} aria-label={`重试 ${item.filename}`} onClick={() => uploadDirect([item.file], item)}>重试</button>
                <button type="button" disabled={busy} aria-label={`移除 ${item.filename}`} onClick={() => dismissRejected(item)}>移除</button>
              </div>
            </li>)}</ul>
          </section>}
          <div className="knowledge-documents">{documents.map((doc) => {
            const progress = doc.index_progress;
            const label = progress ? indexProgressLabel(progress) : doc.search_status === 'lexical_only' && selected.vector_mode === 'off' ? '仅关键词搜索' : (fileStatuses[doc.search_status] ?? doc.search_status);
            return <article className="knowledge-document" key={doc.id}>
              <div>
                {doc.search_status === 'searchable' || doc.search_status === 'lexical_only'
                  ? <button type="button" className="knowledge-document-name" aria-haspopup="dialog"
                      aria-label={`查看 ${doc.filename} 的切分与元数据`} disabled={busy}
                      onClick={() => setDocumentDetails({ path: `${prefix}/documents/${doc.id}`, filename: doc.filename })}>{doc.filename}</button>
                  : <strong>{doc.filename}</strong>}
                <small>{doc.size_bytes === null ? '大小未知' : `${Math.ceil(doc.size_bytes / 1024)} KB`} · {new Date(doc.created_at).toLocaleString()} · {label}</small>
                {progress?.stage === 'vectorizing' && progress.total_chunks > 0 &&
                  <progress className="knowledge-index-progress" max={progress.total_chunks} value={progress.completed_chunks} aria-label={`${doc.filename} 向量索引进度`}/>}
                {doc.unsearchable_pages > 0 && <small>{doc.unsearchable_pages} 页无文字层，未参加正文检索</small>}
                {doc.error && <small className="knowledge-error">{doc.error}</small>}
                {doc.index_error && <small className="knowledge-error">向量索引失败：{doc.index_error}</small>}
              </div>
              <div className="knowledge-actions">
                {doc.original_available && <a href={`/api${prefix}/documents/${doc.id}/original`} target="_blank" rel="noreferrer">打开原件</a>}
                {!progress && (doc.search_status === 'failed' || !!doc.index_error || (selected.rebuilding && !!selected.index_error)) &&
                  <button disabled={busy} onClick={() => void operation(async () => { await api(`${prefix}/documents/${doc.id}/retry`, { method: 'POST' }); refreshDocuments(); })}>重试</button>}
                <button disabled={busy} onClick={() => void operation(async () => {
                  await api(`${prefix}/documents/${doc.id}`, { method: 'DELETE' });
                  setDocuments((items) => items.filter((d) => d.id !== doc.id));
                  setImportBatch((current) => current?.baseId === selectedId ? { ...current, ids: current.ids.filter((id) => id !== doc.id) } : current);
                  refreshDocuments();
                })}>删除</button>
              </div>
            </article>;
          })}</div>
          {!documents.length && !uploadingCount && <div className="plugin-empty">添加文件后会显示在这里</div>}
        </>}
        {tab === 'search' && <section className="knowledge-search"><h3>测试搜索</h3><form onSubmit={(e) => { e.preventDefault(); search(); }}><input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="输入问题或关键词"/><KnowledgeModePicker value={searchMode} modes={selected.search_modes} onChange={setMode} disabled={busy}/><button disabled={busy || !query.trim()}>搜索</button></form>
          {results && <><p role="status">{results.effective_mode ? `实际使用：${modeNames[results.effective_mode]}` : '检索不可用'}{results.reason && ` · ${results.reason}`}</p>{!results.groups.length && !results.reason && <p>没有找到相关内容</p>}{results.groups.map((group, i) => <article className="knowledge-result" key={i}><strong>{group.source.filename} · {locatorLabel(group.source.locator) || '位置未知'}</strong><div>{group.source.original_available ? <a href={sourceHref(`/api${prefix}/documents/${group.source.document_id}/original`, group.source.locator)} target="_blank" rel="noreferrer">打开原件</a> : '原件不可打开'}</div>{group.segments.filter((s) => s.direct_hit).map((s) => <p key={`${s.chunk_id}:${s.text.length}`}>{s.text}</p>)}{group.segments.some((s) => !s.direct_hit) && <details><summary>相邻上下文</summary>{group.segments.filter((s) => !s.direct_hit).map((s, index) => <p key={index}>{s.text}</p>)}</details>}<details><summary>检索详情</summary>{group.segments.filter((s) => s.direct_hit).map((s, index) => <small key={index}>块 {s.ordinal + 1} · BM25 名次 {s.lexical_rank ?? '—'} · 向量名次 {s.semantic_rank ?? '—'}<br/></small>)}</details></article>)}</>}
        </section>}
        {tab === 'settings' && <KnowledgeIndexSettings key={selectedId} settings={selected.settings} vectorMode={selected.vector_mode}
          remote={selected.remote_embedding} locked={selected.index_settings_locked} busy={busy}
          onSave={(payload, kind) => void operation(async () => {
            const result = await api<KnowledgeBase>(`${prefix}/settings`, { method: 'PATCH', body: JSON.stringify(payload) });
            setBases((items) => items.map((base) => base.id === result.id ? result : base));
            refreshDocuments();
            if (kind === 'index') { setStatus('入库配置已确认，可以添加文件'); setTab('files'); }
            else setStatus(kind === 'recall' ? '召回设置已保存，下一次检索生效' : '已确认原远程服务，将在后台建立向量索引');
          })}/>}
      </>}
      </section>
    </div>
    {documentDetails && <KnowledgeDocumentDetails key={documentDetails.path} documentPath={documentDetails.path}
      filename={documentDetails.filename} onClose={() => setDocumentDetails(null)}/>}
    {pendingImport && <KnowledgeFirstImport key={pendingImport.base.id} baseName={pendingImport.base.name}
      prefix={`/knowledge-bases/${pendingImport.base.id}`} files={pendingImport.files} settings={pendingImport.base.settings}
      vectorMode={pendingImport.base.vector_mode} remote={pendingImport.base.remote_embedding}
      locked={!!bases.find((base) => base.id === pendingImport.base.id)?.index_settings_locked}
      onDismiss={() => setPendingImport(null)} onImport={(files, policy) => submitFirstImport(pendingImport.base.id, files, policy)}/>}
  </section>;
}
