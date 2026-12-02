import { useEffect, useRef, useState } from 'react';
import { errorMessage, locatorLines, mapsApi, pathLabel, type BlockView, type Candidate, type ModelOption, type RecommendationConsent, type Scope, type StoredLink } from './api';
import type { SourceSelection } from './BlockReader';
import { codePointSlice } from './selection';

type Props = {
  mapId: string; source: SourceSelection; viewed?: BlockView; targetSelection?: SourceSelection; models?: ModelOption[]; repair?: StoredLink;
  onView: (id: string) => void; onClose: () => void; onSaved: () => void;
};

export function LinkEditor({ mapId, source, viewed, targetSelection, models = [], repair, onView, onClose, onSaved }: Props) {
  const [scope, setScope] = useState<Scope>('all');
  const [query, setQuery] = useState('');
  const [modelId, setModelId] = useState('');
  const [consent, setConsent] = useState<RecommendationConsent>();
  const [items, setItems] = useState<Candidate[]>();
  const [target, setTarget] = useState<BlockView>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [resultsLabel, setResultsLabel] = useState('候选');
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const request = { source_block_id: source.block.id, source_start: source.start, source_end: source.end, scope };
  const eligible = (candidate?: BlockView) => !!candidate && candidate.id !== source.block.id &&
    (scope === 'all' || (scope === 'document') === (candidate.document_id === source.block.document_id));
  const range = targetSelection?.block.id === target?.id ? targetSelection : undefined;
  const run = async (callback: () => Promise<void>) => {
    setBusy(true); setError('');
    try { await callback(); } catch (err) { if (alive.current) setError(errorMessage(err)); }
    finally { if (alive.current) setBusy(false); }
  };
  const search = (browse: boolean) => void run(async () => {
    setConsent(undefined); setTarget(undefined); setItems(undefined);
    const result = await mapsApi.candidates(mapId, { ...request, query: browse ? undefined : query.trim() || undefined, browse: browse || undefined });
    setItems(result.items); setResultsLabel(browse ? '可选目标' : '本地候选');
  });

  return <section className="km-card km-link-editor" aria-label={repair ? '修复链接' : '创建链接'}>
    <header className="km-row km-spread"><h2>{repair ? '修复链接' : '创建短语链接'}</h2><button type="button" onClick={onClose}>关闭</button></header>
    <p>来源：{source.block.filename} · {pathLabel(source.block.path)} · 第 {source.start + 1}–{source.end} 个字符</p>
    <blockquote className="km-literal">{codePointSlice(source.block.body, source.start, source.end)}</blockquote>
    <label>候选范围 <select value={scope} disabled={busy} onChange={event => {
      setScope(event.target.value as Scope); setTarget(undefined); setItems(undefined); setConsent(undefined); setError('');
    }}><option value="all">全部</option><option value="document">本文档</option><option value="other">其他文档</option></select></label>
    <form className="km-row" onSubmit={event => { event.preventDefault(); search(false); }}>
      <label>关键词 <input value={query} onChange={event => setQuery(event.target.value)} placeholder="留空时使用所选短语" disabled={busy} /></label>
      <button type="submit" disabled={busy}>本地搜索</button>
      <button type="button" disabled={busy} onClick={() => search(true)}>浏览候选</button>
    </form>
    <p className="km-muted">也可继续浏览地图，打开任何符合范围的已发布原文块。</p>
    <button type="button" disabled={busy || !eligible(viewed)} onClick={() => setTarget(viewed)}>选用当前阅读的块</button>
    {!consent && <div className="km-row">
      <label>推荐模型 <select disabled={busy} value={modelId} onChange={event => setModelId(event.target.value)}>
        <option value="">请选择模型</option>{models.map(model => <option key={model.id} value={model.id}>{model.name} · {model.model}</option>)}
      </select></label>
      <button type="button" disabled={busy || !modelId} onClick={() => void run(async () => {
        setConsent(await mapsApi.recommendationConsent(mapId, { ...request, model_id: modelId }));
      })}>查看推荐发送范围</button>
    </div>}
    {consent && <div className="km-notice">
      <h3>确认模型推荐发送范围</h3><p>服务：{consent.service} · 模型：{consent.model}</p><p>{consent.scope}</p>
      {consent.selection && <details><summary>查看将发送的短语及上下文</summary><p className="km-literal">{consent.selection.before}<mark>{consent.selection.text}</mark>{consent.selection.after}</p></details>}
      {!!consent.items?.length && <details><summary>查看将发送的候选摘录（{consent.items.length}）</summary>
        {consent.items.map(item => <div key={item.block_id}><strong>{item.filename}</strong><p className="km-literal">{item.body}</p></div>)}</details>}
      <div className="km-row"><button type="button" disabled={busy} onClick={() => void run(async () => {
        const token = consent.token; setConsent(undefined); setItems(undefined); setTarget(undefined);
        const result = await mapsApi.recommend(mapId, token);
        setItems(result.items); setResultsLabel('模型推荐');
      })}>同意并发送</button><button type="button" disabled={busy} onClick={() => setConsent(undefined)}>不发送</button></div>
    </div>}
    {items && <div><h3>{resultsLabel}（{items.length}）</h3>{items.length === 0 && <p role="status">没有匹配项。可调整范围、关键词，或从地图手动选取。</p>}
      {items.map(item => <article className="km-candidate" key={item.block_id}>
        <strong>{item.filename}</strong><p>{pathLabel(item.path)}</p><p className="km-muted">{locatorLines(item.locator).join('、')}</p>
        <p className="km-literal">{item.body}</p>{item.reason && <p>推荐理由：{item.reason}</p>}
        <button type="button" disabled={busy} onClick={() => void run(async () => {
          const candidate = await mapsApi.block(mapId, item.block_id);
          if (!eligible(candidate)) { setError('这个目标不在所选范围内。'); return; }
          setTarget(candidate);
        })}>预览并选为目标</button>
      </article>)}</div>}
    {target && <div className="km-notice"><h3>确认目标</h3><p>{target.filename} · {pathLabel(target.path)}</p>
      <p className="km-muted">来源：{locatorLines(target.locator).join('、') || '见原始文件'}</p>
      <p className="km-literal km-target-preview" tabIndex={0}>{target.body}</p>
      {range ? <p>目标高亮：{codePointSlice(target.body, range.start, range.end)}</p> : <p className="km-muted">将跳至整块。如需高亮，可打开目标后选中其中的短语。</p>}
      <div className="km-row"><button type="button" disabled={busy} onClick={() => onView(target.id)}>在地图中打开目标</button>
        <button type="button" className="km-primary" disabled={busy} onClick={() => void run(async () => {
          await mapsApi.saveLink(mapId, { source_block_id: source.block.id, source_start: source.start, source_end: source.end,
            target_block_id: target.id, target_start: range?.start, target_end: range?.end }, repair?.id);
          if (alive.current) onSaved();
        })}>{repair ? '确认修复' : '保存链接'}</button></div>
    </div>}
    {busy && <p role="status">正在处理…</p>}{error && <p role="alert">{error}</p>}
  </section>;
}

export function LinkManager({ links, onRepair, onDelete, onView }: { links: StoredLink[]; onRepair: (link: StoredLink) => void; onDelete: (id: string) => void; onView: (id: string) => void }) {
  return <div>{!links.length && <p className="km-muted">还没有保存的链接。</p>}
    {links.map(link => <article className="km-candidate" key={link.id}>
      <strong>{link.status === 'active' ? '已启用' : '待修复'}</strong>
      {(['source', 'target'] as const).map(side => {
        const anchor = link.anchor_json?.[side];
        return <p key={side}>{side === 'source' ? '原来源' : '原目标'}：{[anchor?.text, ...locatorLines(anchor?.locator)].filter(Boolean).join(' · ') || '无旧位置描述'}</p>;
      })}
      <div className="km-row">
        {link.status === 'active' ? <button type="button" onClick={() => onView(link.source_block_id)}>查看来源</button>
          : <button type="button" onClick={() => onRepair(link)}>重选来源和目标</button>}
        <button type="button" onClick={() => { if (window.confirm('删除这条链接？')) onDelete(link.id); }}>删除链接</button>
      </div>
    </article>)}
  </div>;
}
