import { Fragment, useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';
import { errorMessage, locatorLines, mapsApi, originalUrl, pathLabel, type BlockView, type Locator, type StoredLink } from './api';
import type { TextRange } from './navigation';
import { codePointSlice, linkSegments, selectedRange } from './selection';

export type SourceSelection = TextRange & { block: BlockView };
type Props = {
  mapId: string; block: BlockView; highlight?: TextRange; restoreScroll?: number; scrollRef?: RefObject<HTMLDivElement | null>;
  onJump: (link: StoredLink) => void; onSelect: (selection: SourceSelection) => void;
};

function locations(locator: Locator): Record<string, unknown>[] {
  if (Array.isArray(locator)) return locator.flatMap(locations);
  return [locator, ...['locators', 'locations', 'spans'].flatMap(key => Array.isArray(locator[key]) ? locations(locator[key] as Locator) : [])];
}

function OriginalLines({ mapId, block, line }: { mapId: string; block: BlockView; line: number }) {
  const [data, setData] = useState<{ text: string }>();
  const [error, setError] = useState('');
  const current = useRef<HTMLLIElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    mapsApi.originalText(mapId, block.document_id, block.version_id, controller.signal)
      .then(value => { if (!controller.signal.aborted) setData(value); })
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)); });
    return () => controller.abort();
  }, [mapId, block.document_id, block.version_id]);
  useLayoutEffect(() => { current.current?.focus({ preventScroll: true }); }, [data, line]);
  if (error) return <p role="alert">{error}</p>;
  if (!data) return <p role="status">正在读取原件文本…</p>;
  const lines = data.text.split(/\r\n|\r|\n/);
  const [start, end] = [Math.max(0, line - 11), Math.min(lines.length, line + 10)];
  return <div className="km-original-lines"><p className="km-muted">原件文本 · 第 {start + 1}–{end} 行，完整文件可下载。</p>
    <ol start={start + 1}>{lines.slice(start, end).map((text, index) => <li key={index} ref={start + index + 1 === line ? current : undefined}
      tabIndex={start + index + 1 === line ? -1 : undefined} aria-current={start + index + 1 === line ? 'true' : undefined}>{text || ' '}</li>)}</ol>
  </div>;
}

export function BlockReader({ mapId, block, highlight, restoreScroll, scrollRef, onJump, onSelect }: Props) {
  const internalScroll = useRef<HTMLDivElement>(null);
  const scroller = scrollRef ?? internalScroll;
  const literal = useRef<HTMLDivElement>(null);
  const mark = useRef<HTMLElement>(null);
  const [showOriginal, setShowOriginal] = useState(false);
  const [selectionError, setSelectionError] = useState('');
  const line = locations(block.locator).find(item => typeof item.line === 'number')?.line as number | undefined;
  const pages = [...new Set(locations(block.locator).flatMap(item => typeof item.page === 'number' ? [item.page] : []))];
  const pdf = /\.pdf$/i.test(block.filename);
  const canShowLines = /\.(md|markdown|txt)$/i.test(block.filename);
  const url = originalUrl(mapId, block.document_id, block.version_id);
  const active = block.links.filter(link => link.status === 'active');
  const segments = linkSegments(block.body, active);

  useLayoutEffect(() => {
    if (restoreScroll !== undefined && scroller.current) scroller.current.scrollTop = restoreScroll;
    else if (mark.current && scroller.current) scroller.current.scrollTop = Math.max(0, mark.current.getBoundingClientRect().top - scroller.current.getBoundingClientRect().top - 24);
    else if (scroller.current) scroller.current.scrollTop = 0;
  }, [block.id, highlight, restoreScroll, scroller]);

  function choose() {
    const range = literal.current && selectedRange(literal.current, block.body);
    if (!range || !codePointSlice(block.body, range.start, range.end).trim()) {
      setSelectionError('请先在原文内选中一次出现的短语。'); return;
    }
    if (range.end - range.start > 300) { setSelectionError('短语最多 300 个字符。'); return; }
    setSelectionError(''); onSelect({ block, ...range });
  }

  return <section className="km-reader" aria-label="原文阅读">
    <header>
      <span className="km-kicker">原文阅读</span><h2>{block.path.at(-1)?.label ?? block.filename}</h2>
      <p>{block.filename}</p><p className="km-muted">{pathLabel(block.path)}</p>
      <p className="km-muted">来源：{locatorLines(block.locator).join('、') || '见原始文件'}</p>
      <div className="km-row">
        {pdf && pages.length > 0 ? pages.map(page => <a key={page} href={`${url}#page=${page}`} target="_blank" rel="noreferrer">打开原件第 {page} 页</a>)
          : <a href={url} download={block.filename}>下载原件</a>}
        {canShowLines && <button type="button" aria-expanded={showOriginal} onClick={() => setShowOriginal(!showOriginal)}>{showOriginal ? '收起原件行' : '查看原件行'}</button>}
      </div>
    </header>
    <div className="km-reader-scroll" ref={scroller} tabIndex={0} aria-label="原文内容">
      <div className="km-literal" ref={literal}>{segments.map(segment => {
        const from = highlight ? Math.max(segment.start, highlight.start) : 0;
        const to = highlight ? Math.min(segment.end, highlight.end) : 0;
        const text = from < to ? <>{codePointSlice(segment.text, 0, from - segment.start)}<mark ref={from === highlight?.start ? mark : undefined}>
          {codePointSlice(segment.text, from - segment.start, to - segment.start)}</mark>{codePointSlice(segment.text, to - segment.start, segment.end - segment.start)}</> : segment.text;
        return segment.link ? <button type="button" className="km-inline-link" key={segment.start} title="跳转到已链接原文"
          onClick={() => { if (!literal.current || !selectedRange(literal.current, block.body)) onJump(segment.link!); }}>{text}</button> : <Fragment key={segment.start}>{text}</Fragment>;
      })}</div>
      {showOriginal && <OriginalLines mapId={mapId} block={block} line={line ?? 1} />}
    </div>
    <footer>
      <button type="button" onMouseDown={event => event.preventDefault()} onClick={choose}>使用所选短语</button>
      <p className="km-muted">选中原文中要链接的一处短语，再使用选区。</p>
      {selectionError && <p role="alert">{selectionError}</p>}
      {block.links.some(link => link.status === 'needs_repair') && <p role="status">此块有待修复的链接，请在链接管理中处理。</p>}
    </footer>
  </section>;
}
