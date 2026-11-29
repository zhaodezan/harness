import { useEffect, useState } from 'react';
import { api } from '../api';
import { KnowledgeModePicker } from '../components/KnowledgeSearchPicker';
import { locatorLabel, sourceHref } from '../knowledgeSearch';
import type { KnowledgeMode, KnowledgeSource } from '../knowledgeSearch';

type Settings = { strategy: 'fixed' | 'symbols' | 'auto'; chunk_tokens: number; overlap_tokens: number; separators: string[]; neighbor_blocks: number; lexical_weight: number };
type KnowledgeBase = { id: string; name: string; document_count: number; ready_count: number; failed_count: number; rebuilding: boolean; index_error?: string | null; settings: Settings };
type Document = { id: string; filename: string; size_bytes: number | null; search_status: string; unsearchable_pages: number; original_available: boolean; error: string | null; created_at: string };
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
  const [settings, setSettings] = useState<Settings | null>(null);
  const [symbols, setSymbols] = useState('');
  const [error, setError] = useState('');
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);
  const selected = bases.find((base) => base.id === selectedId);
  const refresh = async (signal?: AbortSignal) => {
    const items = await api<KnowledgeBase[]>('/knowledge-bases', { signal });
    if (!signal?.aborted) { setBases(items); setSelectedId((current) => items.some((item) => item.id === current) ? current : (items[0]?.id ?? '')); }
  };
  useEffect(() => { const c = new AbortController(); void refresh(c.signal).catch((e: Error) => { if (!c.signal.aborted) setError(e.message); }); return () => c.abort(); }, []);
  useEffect(() => {
    setDocuments([]); setResults(null); setTab('files');
    const c = new AbortController();
    if (!selectedId) return;
    const poll = async () => {
      try {
        const items = await api<Document[]>(`/knowledge-bases/${selectedId}/documents`, { signal: c.signal });
        if (!c.signal.aborted) setDocuments(items);
        await refresh(c.signal);
      } catch (e) { if (!c.signal.aborted) setError((e as Error).message); }
    };
    void poll();
    const timer = window.setInterval(() => void poll(), 1800);
    return () => { c.abort(); window.clearInterval(timer); };
  }, [selectedId]);
  useEffect(() => {
    if (selected) { setSettings(selected.settings); setSymbols(selected.settings.separators.map((s) => s.replace(/\n/g, '\\n')).join('\n')); }
  }, [selected?.id, tab]);
  const operation = async (fn: () => Promise<void>) => {
    setBusy(true); setError(''); setStatus('');
    try { await fn(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };
  const prefix = `/knowledge-bases/${selectedId}`;
  const upload = (files: FileList | null) => {
    if (!files?.length || !selectedId || busy) return;
    void operation(async () => {
      const form = new FormData(); Array.from(files).forEach((file) => form.append('files', file));
      const items = await api<Document[]>(`${prefix}/documents`, { method: 'POST', body: form });
      setDocuments((previous) => [...items, ...previous]); setStatus('原件已保存，正在后台建立索引'); await refresh();
    });
  };
  const search = () => void operation(async () => {
    setResults(await api<SearchResult>(`${prefix}/search`, { method: 'POST', body: JSON.stringify({ query, limit: 5, mode }) }));
  });
  const configured = settings ? { ...settings, separators: symbols.split('\n').filter(Boolean).map((s) => s.replace(/\\n/g, '\n')) } : null;
  const rebuild = !!(selected && configured && (['strategy', 'chunk_tokens', 'overlap_tokens', 'separators'] as const).some((key) => JSON.stringify(selected.settings[key]) !== JSON.stringify(configured[key])));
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
        {tab === 'files' && <><label className="knowledge-upload" onDragOver={(e) => e.preventDefault()} onDrop={(e) => { e.preventDefault(); upload(e.dataTransfer.files); }}><strong>添加文件 / 拖入文件</strong><small>.md、.markdown、.txt、.json、.csv、.pdf、.docx</small><input disabled={busy} type="file" multiple accept=".md,.markdown,.txt,.json,.csv,.pdf,.docx" onChange={(e) => { upload(e.target.files); e.target.value = ''; }}/></label>
          <div className="knowledge-documents">{documents.map((doc) => <article className="knowledge-document" key={doc.id}><div><strong>{doc.filename}</strong><small>{doc.size_bytes === null ? '大小未知' : `${Math.ceil(doc.size_bytes / 1024)} KB`} · {new Date(doc.created_at).toLocaleString()} · {fileStatuses[doc.search_status] ?? doc.search_status}</small>{doc.unsearchable_pages > 0 && <small>{doc.unsearchable_pages} 页无文字层，未参加正文检索</small>}{doc.error && <small className="knowledge-error">{doc.error}</small>}</div><div className="knowledge-actions">{doc.original_available && <a href={`/api${prefix}/documents/${doc.id}/original`} target="_blank" rel="noreferrer">打开原件</a>}{(['failed', 'lexical_only'].includes(doc.search_status) || !!selected.index_error) && <button disabled={busy} onClick={() => void operation(async () => { await api(`${prefix}/documents/${doc.id}/retry`, { method: 'POST' }); })}>重试</button>}<button disabled={busy} onClick={() => void operation(async () => { await api(`${prefix}/documents/${doc.id}`, { method: 'DELETE' }); setDocuments((items) => items.filter((d) => d.id !== doc.id)); await refresh(); })}>删除</button></div></article>)}</div>{!documents.length && <div className="plugin-empty">添加文件后会显示在这里</div>}</>}
        {tab === 'search' && <section className="knowledge-search"><h3>测试搜索</h3><form onSubmit={(e) => { e.preventDefault(); search(); }}><input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="输入问题或关键词"/><KnowledgeModePicker value={mode} onChange={setMode} disabled={busy}/><button disabled={busy || !query.trim()}>搜索</button></form>
          {results && <><p role="status">{results.effective_mode ? `实际使用：${modeNames[results.effective_mode]}` : '检索不可用'}{results.reason && ` · ${results.reason}`}</p>{!results.groups.length && !results.reason && <p>没有找到相关内容</p>}{results.groups.map((group, i) => <article className="knowledge-result" key={i}><strong>{group.source.filename} · {locatorLabel(group.source.locator) || '位置未知'}</strong><div>{group.source.original_available ? <a href={sourceHref(`/api${prefix}/documents/${group.source.document_id}/original`, group.source.locator)} target="_blank" rel="noreferrer">打开原件</a> : '原件不可打开'}</div>{group.segments.filter((s) => s.direct_hit).map((s) => <p key={`${s.chunk_id}:${s.text.length}`}>{s.text}</p>)}{group.segments.some((s) => !s.direct_hit) && <details><summary>相邻上下文</summary>{group.segments.filter((s) => !s.direct_hit).map((s, index) => <p key={index}>{s.text}</p>)}</details>}<details><summary>检索详情</summary>{group.segments.filter((s) => s.direct_hit).map((s, index) => <small key={index}>块 {s.ordinal + 1} · BM25 名次 {s.lexical_rank ?? '—'} · 向量名次 {s.semantic_rank ?? '—'}<br/></small>)}</details></article>)}</>}
        </section>}
        {tab === 'settings' && settings && configured && <form className="knowledge-settings" onSubmit={(e) => { e.preventDefault(); void operation(async () => { const result = await api<KnowledgeBase & { rebuild: boolean }>(`${prefix}/settings`, { method: 'PATCH', body: JSON.stringify(configured) }); setSettings(result.settings); setStatus(result.rebuild ? '已保存，正在后台重建索引' : '已保存，下一次搜索生效'); await refresh(); }); }}><label>分块策略<select value={settings.strategy} onChange={(e) => setSettings({ ...settings, strategy: e.target.value as Settings['strategy'] })}><option value="fixed">固定 token</option><option value="symbols">按符号切</option><option value="auto">按文档结构自动切</option></select></label>
          <label>每块 token 上限<input type="number" min={1} max={8192} required value={settings.chunk_tokens} onChange={(e) => setSettings({ ...settings, chunk_tokens: Number(e.target.value) })}/></label><label>重叠 token 数<input type="number" min={0} max={settings.chunk_tokens - 1} required value={settings.overlap_tokens} onChange={(e) => setSettings({ ...settings, overlap_tokens: Number(e.target.value) })}/></label>
          {settings.strategy === 'symbols' && <label>分隔符（每行一个，用 \n 表示换行）<textarea value={symbols} required onChange={(e) => setSymbols(e.target.value)} placeholder="。\n---"/></label>}
          {settings.strategy === 'fixed' && <label>每侧相邻块数<input type="number" min={0} max={20} required value={settings.neighbor_blocks} onChange={(e) => setSettings({ ...settings, neighbor_blocks: Number(e.target.value) })}/><small>0 只返回命中块，2 向上和向下各补两块。</small></label>}
          <label>混合检索权重：BM25 {settings.lexical_weight}% / 向量 {100-settings.lexical_weight}%<input type="range" min={1} max={99} value={settings.lexical_weight} onChange={(e) => setSettings({ ...settings, lexical_weight: Number(e.target.value) })}/></label>
          <button className="primary-button" disabled={busy}>{rebuild ? '保存并重建索引' : '保存'}</button></form>}
      </>}
      </section>
    </div>
  </section>;
}
