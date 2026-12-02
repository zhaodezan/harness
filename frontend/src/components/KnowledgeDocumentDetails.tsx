import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { api, ApiError } from '../api';
import { locatorLabel, sourceHref } from '../knowledgeSearch';
import type { SourceLocator } from '../knowledgeSearch';
import type { ChunkPolicy } from './KnowledgeIndexSettings';

type Chunk = { id: string; ordinal: number; locator: SourceLocator; start_offset: number; end_offset: number;
  token_count: number; overlap_text: string; text: string };
type ChunkPage = {
  document: { filename: string; extension: string; char_count: number; created_at: string; updated_at: string;
    size_bytes: number | null; unsearchable_pages: number; content_revision: number; original_available: boolean };
  snapshot: string; page: number; page_size: number; total_chunks: number; chunk_settings: ChunkPolicy; chunks: Chunk[];
};
type PageRequest = { page: number; snapshot?: string };
type LoadResult = { request: PageRequest; data: ChunkPage } | { request: PageRequest; error: string; changed: boolean };
const strategies = { fixed: '固定 token', symbols: '按符号切分', auto: '按文档结构自动切分' };

export function KnowledgeDocumentDetails({ documentPath, filename, onClose }: {
  documentPath: string; filename: string; onClose: () => void;
}) {
  const [request, setRequest] = useState<PageRequest>({ page: 1 });
  const [result, setResult] = useState<LoadResult | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const visible = result?.request === request ? result : null;

  useLayoutEffect(() => {
    const node = dialog.current;
    node?.showModal();
    return () => node?.close();
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    const params = new URLSearchParams({ page: String(request.page) });
    if (request.snapshot) params.set('snapshot', request.snapshot);
    void api<ChunkPage>(`${documentPath}/chunks?${params}`, { signal: controller.signal }).then((data) => {
      if (!controller.signal.aborted) setResult({ request, data });
    }).catch((issue: Error) => {
      if (!controller.signal.aborted) setResult({ request, error: issue.message,
        changed: issue instanceof ApiError && issue.code === 'knowledge_document_index_changed' });
    });
    return () => controller.abort();
  }, [documentPath, request]);

  const data = visible && 'data' in visible ? visible.data : null;
  const document = data?.document;
  const settings = data?.chunk_settings;
  const original = document?.original_available ? `/api${documentPath}/original` : undefined;
  const lastPage = data ? Math.ceil(data.total_chunks / data.page_size) : 0;
  function goToPage(page: number, snapshot?: string) {
    dialog.current?.scrollTo({ top: 0 });
    setRequest({ page, snapshot });
  }

  return <dialog ref={dialog} className="knowledge-document-details" aria-labelledby={titleId} onCancel={(event) => {
    event.preventDefault(); onClose();
  }}>
    <header className="knowledge-document-details-header">
      <div><h2 id={titleId}>文件切分与元数据</h2><p>{document?.filename ?? filename}</p></div>
      <button type="button" onClick={onClose}>关闭</button>
    </header>
    {!visible && <p role="status">正在读取分块…</p>}
    {visible && 'error' in visible && <div>
      <p className="knowledge-error" role="alert">{visible.error}</p>
      <button type="button" onClick={() => visible.changed ? goToPage(1) : goToPage(request.page, request.snapshot)}>
        {visible.changed ? '从第一页重新加载' : '重试读取'}
      </button>
    </div>}
    {data && document && settings && <>
      <section aria-label="文件元数据">
        <dl className="knowledge-document-metadata">
          <div><dt>格式</dt><dd>{document.extension.slice(1).toUpperCase()}</dd></div>
          <div><dt>文件大小</dt><dd>{document.size_bytes === null ? '未知' : `${document.size_bytes.toLocaleString()} 字节`}</dd></div>
          <div><dt>提取字符数</dt><dd>{document.char_count.toLocaleString()}</dd></div>
          <div><dt>分块总数</dt><dd>{data.total_chunks.toLocaleString()}</dd></div>
          <div><dt>文档版本</dt><dd>{document.content_revision}</dd></div>
          <div><dt>创建时间</dt><dd>{new Date(document.created_at).toLocaleString()}</dd></div>
          <div><dt>更新时间</dt><dd>{new Date(document.updated_at).toLocaleString()}</dd></div>
          <div><dt>实际分块策略</dt><dd>{strategies[settings.strategy]}</dd></div>
          <div><dt>每块上限</dt><dd>{settings.chunk_tokens} tokens</dd></div>
          <div><dt>配置重叠</dt><dd>{settings.overlap_tokens} tokens</dd></div>
          {settings.strategy === 'symbols' && <div><dt>分隔符</dt><dd>{settings.separators.map((value) => JSON.stringify(value)).join('、')}</dd></div>}
          {document.unsearchable_pages > 0 && <div><dt>无文字层</dt><dd>{document.unsearchable_pages} 页</dd></div>}
        </dl>
        {original && <a href={original} target="_blank" rel="noreferrer">打开原件</a>}
      </section>
      <section className="knowledge-document-chunks" aria-label="已发布分块">
        <h3>已发布分块</h3>
        <p>高亮文字与上一块重叠。字符偏移基于提取文本，从 0 开始，不含结束位置。</p>
        {data.chunks.map((chunk) => {
          const location = locatorLabel(chunk.locator);
          const pageLink = chunk.locator.page ? sourceHref(original, chunk.locator) : undefined;
          return <article key={chunk.id} className="knowledge-document-chunk">
            <div className="knowledge-chunk-meta">
              <strong>第 {chunk.ordinal + 1} 块</strong>
              <span>{chunk.token_count} tokens</span>
              {location && <span>{location}</span>}
              <span>字符 {chunk.start_offset}–{chunk.end_offset}</span>
              {pageLink && <a href={pageLink} target="_blank" rel="noreferrer">打开原件对应页</a>}
            </div>
            <p className="knowledge-chunk-body">{chunk.overlap_text && <mark>{chunk.overlap_text}</mark>}{chunk.text}</p>
            <details><summary>块 ID 与来源元数据</summary><code>{chunk.id}</code>
              {Object.keys(chunk.locator).length > 0 && <pre>{JSON.stringify(chunk.locator, null, 2)}</pre>}
            </details>
          </article>;
        })}
      </section>
      {lastPage > 1 && <nav className="knowledge-actions knowledge-document-pagination" aria-label="分块分页">
        <button type="button" disabled={data.page === 1} onClick={() => goToPage(data.page - 1, data.snapshot)}>上一页</button>
        <span role="status">第 {data.page} / {lastPage} 页</span>
        <button type="button" disabled={data.page >= lastPage} onClick={() => goToPage(data.page + 1, data.snapshot)}>下一页</button>
      </nav>}
    </>}
  </dialog>;
}
