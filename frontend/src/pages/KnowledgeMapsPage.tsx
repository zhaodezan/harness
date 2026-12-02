import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { ApiError } from '../api';
import { errorMessage, kindLabels, mapPath, mapsApi, type BlockView, type Layer, type MapSummary, type ModelOption, type NodeSummary, type StoredLink } from '../knowledgeMaps/api';
import { BlockReader, type SourceSelection } from '../knowledgeMaps/BlockReader';
import { ImportPanel } from '../knowledgeMaps/ImportPanel';
import { LinkEditor, LinkManager } from '../knowledgeMaps/LinkEditor';
import { MapTransfer } from '../knowledgeMaps/MapTransfer';
import { MapViewport } from '../knowledgeMaps/MapViewport';
import { initialView, latestRequest, parentOfBlock, pushReaderLocation, returnToSource, type ReaderLocation, type TextRange, type View } from '../knowledgeMaps/navigation';
import '../knowledgeMaps/KnowledgeMap.css';

const missing = (error: unknown) => error instanceof ApiError && error.status === 404;
type Visible = { layer: Layer; block?: BlockView; nodeId: string | null; requestKey: string; highlight?: TextRange; restoreScroll?: number };
type Intent = { id: string | null; view?: View; scrollTop?: number; highlight?: TextRange; ancestors?: string[] };

function MapDetail({ map, onRestored }: { map: MapSummary; onRestored: (map: MapSummary) => void }) {
  const [params, setParams] = useSearchParams();
  const requested = params.get('node');
  const expectBlock = params.get('view') === 'block';
  const urlKey = `${requested ?? ''}:${expectBlock}`;
  const [visible, setVisible] = useState<Visible>();
  const [view, setView] = useState<View>(initialView);
  const [stack, setStack] = useState<ReaderLocation[]>([]);
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(true);
  const [status, setStatus] = useState('');
  const [error, setError] = useState('');
  const [models, setModels] = useState<ModelOption[]>([]);
  const [modelError, setModelError] = useState('');
  const [source, setSource] = useState<SourceSelection>();
  const [targetSelection, setTargetSelection] = useState<SourceSelection>();
  const [repair, setRepair] = useState<StoredLink>();
  const [manageLinks, setManageLinks] = useState(false);
  const [links, setLinks] = useState<StoredLink[]>();
  const [linkError, setLinkError] = useState('');
  const [deleting, setDeleting] = useState(false);
  const scroll = useRef<HTMLDivElement>(null);
  const focusHeading = useRef<HTMLHeadingElement>(null);
  const pendingFocus = useRef(false);
  const intent = useRef<Intent | undefined>(undefined);
  const visibleRef = useRef(visible);
  visibleRef.current = visible;
  const requestSlot = useRef(latestRequest());

  const revise = () => setRevision(value => value + 1);
  const updateUrl = (id: string | null, block: boolean, replace = false) => {
    const next = new URLSearchParams();
    if (id) next.set('node', id);
    if (block) next.set('view', 'block');
    setParams(next, { replace });
  };
  const go = (id: string | null, block = false, next?: Omit<Intent, 'id'>) => {
    if (id === requested && block === expectBlock && !next) return;
    intent.current = { id, ...next };
    setStatus('');
    if (id === requested && block === expectBlock) revise();
    else updateUrl(id, block);
  };

  useEffect(() => {
    const request = requestSlot.current.start();
    const previous = visibleRef.current;
    const pending = intent.current?.id === requested ? intent.current : undefined;
    intent.current = undefined;
    const refreshed = previous?.requestKey === urlKey;
    setLoading(true); setError('');
    async function showBlock(id: string) {
      const block = await mapsApi.block(map.id, id, request.signal);
      const nodeId = parentOfBlock(block.path);
      const layer = await mapsApi.layer(map.id, nodeId, request.signal);
      return { block, layer, nodeId };
    }
    async function read(): Promise<Pick<Visible, 'layer' | 'block' | 'nodeId'>> {
      if (requested && expectBlock) return showBlock(requested);
      try {
        const layer = await mapsApi.layer(map.id, requested, request.signal);
        if (requested && layer.path.at(-1)?.kind === 'block') return showBlock(requested);
        return { layer, nodeId: requested };
      } catch (err) {
        if (!requested || !missing(err)) throw err;
        return showBlock(requested);
      }
    }
    void (async () => {
      try {
        const data = await read();
        if (!request.current()) return;
        const sameParent = previous?.nodeId === data.nodeId;
        const sameBlock = refreshed && previous.block?.id === data.block?.id;
        setVisible({ ...data, requestKey: urlKey, highlight: pending?.highlight ?? (sameBlock ? previous?.highlight : undefined),
          restoreScroll: pending?.scrollTop ?? (sameBlock ? scroll.current?.scrollTop : undefined) });
        if (pending?.view) setView(pending.view);
        else if (!sameParent) setView(initialView);
        if (pendingFocus.current) { pendingFocus.current = false; window.requestAnimationFrame(() => focusHeading.current?.focus({ preventScroll: true })); }
      } catch (err) {
        if (!request.current()) return;
        if (!missing(err) || !requested) { setError(errorMessage(err)); return; }
        const candidates = [...new Set([...(pending?.ancestors ?? []), ...[...(previous?.layer.path ?? [])].reverse().map(node => node.id), null])];
        for (const id of candidates) {
          if (!request.current()) return;
          try {
            const layer = await mapsApi.layer(map.id, id, request.signal);
            if (!request.current()) return;
            setStatus('所选位置已不可用，已返回最近可用的区域。');
            setVisible({ layer, nodeId: id, requestKey: `${id ?? ''}:false` });
            setView(initialView);
            updateUrl(id, false, true);
            return;
          } catch (fallbackError) {
            if (!request.current()) return;
            if (!missing(fallbackError) || !id) { setError(errorMessage(fallbackError)); return; }
          }
        }
      } finally { if (request.current()) setLoading(false); }
    })();
    return () => requestSlot.current.cancel();
  }, [map.id, requested, expectBlock, revision, urlKey]);

  useEffect(() => {
    const controller = new AbortController();
    mapsApi.models(controller.signal).then(items => { if (!controller.signal.aborted) setModels(items); })
      .catch(err => { if (!controller.signal.aborted) setModelError(errorMessage(err)); });
    return () => controller.abort();
  }, []);
  useEffect(() => {
    if (!manageLinks) return;
    const controller = new AbortController();
    setLinkError('');
    mapsApi.links(map.id, controller.signal).then(items => { if (!controller.signal.aborted) setLinks(items); })
      .catch(err => { if (!controller.signal.aborted) setLinkError(errorMessage(err)); });
    return () => controller.abort();
  }, [manageLinks, map.id, revision]);

  const current = visible?.requestKey === urlKey ? visible : undefined;
  const block = current?.block;
  const layerPath = current?.layer.path ?? [];
  const focused = layerPath.at(-1) ?? null;
  const crumbs = block?.path ?? layerPath;
  const up = () => { if (block) go(current?.nodeId ?? null); else if (focused) go(focused.parent_id); };
  const clearEditor = () => { setSource(undefined); setTargetSelection(undefined); setRepair(undefined); };
  const select = (selection: SourceSelection) => {
    if (source && source.block.id !== selection.block.id) setTargetSelection(selection);
    else { setSource(selection); setTargetSelection(undefined); }
  };
  const jump = (link: StoredLink) => {
    if (!block || !current || link.status !== 'active') return;
    setStack(values => pushReaderLocation(values, {
      nodeId: current.nodeId, blockId: block.id, view, scrollTop: scroll.current?.scrollTop ?? 0, highlight: current.highlight,
    }));
    const highlight = typeof link.target_start === 'number' && typeof link.target_end === 'number' ? { start: link.target_start, end: link.target_end } : undefined;
    go(link.target_block_id, true, { highlight });
  };
  const back = () => {
    const { location, remaining } = returnToSource(stack);
    if (!location) return;
    setStack(remaining);
    go(location.blockId, true, { ...location, ancestors: location.nodeId ? [location.nodeId] : [] });
  };
  const open = (node: NodeSummary) => {
    pendingFocus.current = document.activeElement?.matches(':focus-visible') ?? false;
    go(node.id, node.kind === 'block');
  };

  return <div className="km-page" onKeyDown={event => {
    if (event.key === 'Escape' && (block || focused) && !(event.target instanceof Element && event.target.closest('input, select, textarea'))) {
      event.preventDefault(); up();
    }
  }}>
    <header className="km-heading"><Link to="/knowledge-maps">‹ 知识地图库</Link><span className="km-kicker">工作区 / 独立地图</span><h1>{map.name}</h1></header>
    <nav className="km-crumbs" aria-label="地图路径">
      <button type="button" aria-current={crumbs.length === 0 && current ? 'location' : undefined} onClick={() => go(null)}>全图</button>
      {crumbs.map((node, index) => <span key={node.id}><span aria-hidden="true"> / </span><button type="button" aria-current={index === crumbs.length - 1 ? 'location' : undefined}
        onClick={() => go(node.id, node.kind === 'block')}>{node.label}</button></span>)}
    </nav>
    {stack.length > 0 && <button className="km-source-back" type="button" onClick={back}>↶ 返回来源</button>}
    {status && <p className="km-notice" role="status">{status}</p>}
    {loading && <p className="km-muted" role="status">正在读取地图…</p>}
    {error && <p role="alert">{error} <button type="button" onClick={revise}>重试</button> <button type="button" onClick={() => go(null)}>返回全图</button></p>}
    <div className="km-layout">
      <main className="km-main">
        {current && <><h2 className="km-region-title" ref={focusHeading} tabIndex={-1}>{focused ? `${kindLabels[focused.kind]} · ${focused.label}` : '全图'}</h2>
          <MapViewport layer={current.layer} view={view} selected={block?.id} onView={setView} onOpen={open} onUp={up} />
          {block && <BlockReader key={block.id} mapId={map.id} block={block} highlight={current.highlight} restoreScroll={current.restoreScroll}
            scrollRef={scroll} onJump={jump} onSelect={select} />}</>}
        {repair && !source && <p className="km-notice" role="status">正在修复链接。请打开一个已发布原文块，选中新的来源短语。 <button type="button" onClick={clearEditor}>取消修复</button></p>}
        {source && <LinkEditor key={`${source.block.id}:${source.start}:${source.end}:${repair?.id ?? ''}`} mapId={map.id} models={models}
          source={source} viewed={block} targetSelection={targetSelection} repair={repair} onView={id => go(id, true)} onClose={clearEditor}
          onSaved={() => { clearEditor(); revise(); setStatus('链接已保存。'); }} />}
      </main>
      <aside className="km-side" aria-label="地图工具">
        <section className="km-card"><h2>地图工作台</h2>
          {modelError && <p role="alert">无法读取建图模型：{modelError}</p>}
          <ImportPanel mapId={map.id} focused={focused} models={models} onChanged={revise} />
        </section>
        <details className="km-card" onToggle={event => setManageLinks(event.currentTarget.open)}><summary>链接管理</summary>
          {linkError && <p role="alert">{linkError} <button type="button" onClick={revise}>重试</button></p>}
          {manageLinks && !links && !linkError && <p role="status">正在读取链接…</p>}
          {links && <LinkManager links={links} onView={id => go(id, true)} onRepair={link => {
            clearEditor(); setRepair(link);
          }} onDelete={id => {
            if (deleting) return;
            setDeleting(true); setLinkError('');
            void mapsApi.deleteLink(map.id, id).then(() => { if (repair?.id === id) clearEditor(); revise(); })
              .catch(err => setLinkError(errorMessage(err))).finally(() => setDeleting(false));
          }} />}
        </details>
        <MapTransfer map={map} onRestored={onRestored} />
      </aside>
    </div>
  </div>;
}

export function KnowledgeMapsPage() {
  const { mapId } = useParams<{ mapId: string }>();
  const navigate = useNavigate();
  const [maps, setMaps] = useState<MapSummary[]>();
  const [name, setName] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setError('');
    mapsApi.list(controller.signal).then(items => { if (!controller.signal.aborted) setMaps(items); })
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)); });
    return () => controller.abort();
  }, [reload]);
  const enter = (map: MapSummary) => {
    setMaps(values => [...(values ?? []).filter(item => item.id !== map.id), map]);
    navigate(mapPath(map.id));
  };
  const create = async (event: FormEvent) => {
    event.preventDefault(); if (busy || !name.trim()) return;
    setBusy(true); setError('');
    try { const map = await mapsApi.create(name.trim()); setName(''); enter(map); }
    catch (err) { setError(errorMessage(err)); } finally { setBusy(false); }
  };
  const map = maps?.find(item => item.id === mapId);
  if (map) return <MapDetail key={map.id} map={map} onRestored={enter} />;
  return <section className="km-page km-library">
    <header className="km-heading"><span className="km-kicker">工作区</span><h1>知识地图库</h1>
      <p>由你选择文件，为每份文档保留独立区域和可核对的原文。</p></header>
    {error && <p role="alert">{error} <button type="button" onClick={() => setReload(value => value + 1)}>刷新列表</button></p>}
    {!maps && !error && <p role="status">正在读取地图列表…</p>}
    {mapId ? <><p>{maps ? '未找到该地图。' : ''}</p><Link to="/knowledge-maps">返回地图列表</Link></> : <>
      <form className="km-card km-row" onSubmit={create}><label>地图名称 <input placeholder="例如：运维手册" maxLength={120} required value={name} onChange={event => setName(event.target.value)} /></label>
        <button type="submit" className="km-primary" disabled={!name.trim() || busy || !maps}>{busy ? '创建中…' : '创建地图'}</button></form>
      {maps?.length === 0 && <p className="km-notice">还没有地图。创建一张地图，然后在地图的工作台导入文档。</p>}
      {!!maps?.length && <ul className="km-library-grid">{maps.map(item => <li key={item.id}>
        <Link className="km-card km-library-link" to={mapPath(item.id)}><span className="km-kicker">独立地图</span><strong>{item.name}</strong><span>打开地图 →</span></Link>
      </li>)}</ul>}
      <MapTransfer onRestored={enter} />
    </>}
  </section>;
}
