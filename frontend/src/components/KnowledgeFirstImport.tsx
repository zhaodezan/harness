import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { api, ApiError } from '../api';
import { locatorLabel } from '../knowledgeSearch';
import type { SourceLocator } from '../knowledgeSearch';
import { KnowledgeIndexFields, useKnowledgeIndexDraft } from './KnowledgeIndexSettings';
import type { IndexPolicy, IndexSettingsProps } from './KnowledgeIndexSettings';

export type ImportFailure = { index: number; filename: string; message: string };
type Preview = { unsearchable_pages: number; has_more: boolean; chunks: {
  ordinal: number; token_count: number; locator: SourceLocator; overlap_text: string; text: string; text_truncated: boolean;
}[] };
type PreviewState = { kind: 'idle' | 'stale' | 'loading' } | { kind: 'error'; message: string } | { kind: 'ready'; data: Preview };

type Props = IndexSettingsProps & {
  baseName: string; prefix: string; files: File[]; locked: boolean;
  onDismiss: () => void; onImport: (files: File[], policy: IndexPolicy) => Promise<{ saved: number; failures: ImportFailure[] }>;
};

export function KnowledgeFirstImport({ baseName, prefix, files, locked: externallyLocked, onDismiss, onImport, ...settings }: Props) {
  const draft = useKnowledgeIndexDraft(settings);
  const [entries, setEntries] = useState(() => files.map((file, id) => ({ file, id })));
  const [sampleId, setSampleId] = useState(0);
  const [preview, setPreview] = useState<PreviewState>({ kind: 'idle' });
  const [failures, setFailures] = useState<Record<number, string>>({});
  const [error, setError] = useState('');
  const [outcomeUnknown, setOutcomeUnknown] = useState(false);
  const [lockConflict, setLockConflict] = useState(false);
  const locked = externallyLocked || lockConflict;
  const [submitting, setSubmitting] = useState(false);
  const inflight = useRef(false);
  const previewRequest = useRef<AbortController | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const form = useRef<HTMLFormElement>(null);
  const titleId = useId();
  const noteId = useId();
  const sample = entries.find((entry) => entry.id === sampleId) ?? entries[0];

  useLayoutEffect(() => {
    const node = dialog.current;
    node?.showModal();
    return () => node?.close();
  }, []);
  useEffect(() => () => previewRequest.current?.abort(), []);

  function invalidatePreview() {
    previewRequest.current?.abort();
    setPreview((current) => current.kind === 'idle' ? current : { kind: 'stale' });
  }

  function remove(id: number) {
    setEntries((current) => current.filter((entry) => entry.id !== id));
    if (id === sample?.id) invalidatePreview();
  }

  async function requestPreview() {
    if (!sample || locked || inflight.current || !form.current?.reportValidity()) return;
    previewRequest.current?.abort();
    const controller = new AbortController();
    previewRequest.current = controller;
    setPreview({ kind: 'loading' });
    const body = new FormData();
    body.append('file', sample.file);
    body.append('chunk_settings', JSON.stringify(draft.chunkPolicy));
    try {
      const data = await api<Preview>(`${prefix}/documents/chunk-preview`, { method: 'POST', body, signal: controller.signal });
      if (!controller.signal.aborted) setPreview({ kind: 'ready', data });
    } catch (issue) {
      if (!controller.signal.aborted) setPreview({ kind: 'error', message: (issue as Error).message });
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (inflight.current || locked || outcomeUnknown || preview.kind === 'loading' || !draft.policy || !entries.length) return;
    inflight.current = true;
    setSubmitting(true);
    setError('');
    setFailures({});
    try {
      const result = await onImport(entries.map((entry) => entry.file), draft.policy);
      if (result.saved > 0) onDismiss();
      else setFailures(Object.fromEntries(result.failures.map(({ index, message }) => [entries[index].id, message])));
    } catch (issue) {
      if (issue instanceof ApiError && issue.code === 'knowledge_index_already_locked') setLockConflict(true);
      else if (issue instanceof ApiError && issue.status < 500) setError(issue.message);
      else {
        setOutcomeUnknown(true);
        setError('未能确认导入结果。请关闭窗口查看文件列表，确认哪些文件已保存后再重试。');
      }
    } finally {
      inflight.current = false;
      setSubmitting(false);
    }
  }

  return <dialog ref={dialog} className="knowledge-first-import" aria-labelledby={titleId} aria-describedby={noteId} onCancel={(event) => {
    event.preventDefault();
    if (!inflight.current) onDismiss();
  }}>
    <form ref={form} className="knowledge-settings knowledge-first-import-form" onSubmit={(event) => void submit(event)}>
      <header>
        <h2 id={titleId}>首次导入</h2>
        <p id={noteId}>{baseName} · {entries.length} 个文件。预览可跳过；第一个文件保存后，分块和向量配置将锁定。</p>
      </header>
      {locked && <p className="plugin-message error" role="alert">入库配置已锁定。请关闭窗口，检查文件列表后再继续添加文件。</p>}
      {error && <p className="plugin-message error" role="alert">{error}</p>}
      <div className="knowledge-first-import-columns">
        <section aria-label="入库配置">
          <h3>入库配置</h3>
          <KnowledgeIndexFields draft={draft} busy={submitting || outcomeUnknown} locked={locked} onChunkChange={invalidatePreview}/>
          <h3>选中的文件</h3>
          <ul className="knowledge-first-import-files">
            {entries.map(({ id, file }) => <li key={id}>
              <span>{file.name}{failures[id] && <small className="knowledge-error">{failures[id]}</small>}</span>
              <button type="button" aria-label={`移除 ${file.name}`} disabled={submitting || outcomeUnknown} onClick={() => remove(id)}>移除</button>
            </li>)}
          </ul>
          {!entries.length && <p>未选择文件。请关闭窗口后重新添加。</p>}
        </section>
        <section className="knowledge-first-preview" aria-label="切分预览">
          <h3>切分预览</h3>
          <p>只解析当前文件，不保存原件、不生成向量，也不向远程服务发送内容。</p>
          <label>预览文件<select value={sample?.id ?? ''} disabled={!sample || submitting || locked} onChange={(event) => {
            setSampleId(Number(event.target.value));
            invalidatePreview();
          }}>{entries.map(({ id, file }) => <option key={id} value={id}>{file.name}</option>)}</select></label>
          <button type="button" disabled={!sample || locked || submitting || outcomeUnknown || preview.kind === 'loading'} onClick={() => void requestPreview()}>
            {preview.kind === 'idle' ? '预览切分' : '重新预览'}
          </button>
          {preview.kind === 'loading' && <p role="status">正在解析和切分…</p>}
          {preview.kind === 'stale' && <p role="status">预览已过期</p>}
          {preview.kind === 'error' && <p className="knowledge-error" role="alert">{preview.message}</p>}
          {preview.kind === 'ready' && <>
            {preview.data.unsearchable_pages > 0 && <p>{preview.data.unsearchable_pages} 页没有文字层。扫描页不会进行 OCR。</p>}
            {!preview.data.chunks.length && <p role="status">未找到可切分文本。</p>}
            {!!preview.data.chunks.length && <>
              <p>高亮文字与上一块重叠；token 数按完整块计算。</p>
              <div className="knowledge-preview-chunks">{preview.data.chunks.map((chunk) => <article key={chunk.ordinal}>
                <strong>第 {chunk.ordinal + 1} 块 · {chunk.token_count} tokens{locatorLabel(chunk.locator) && ` · ${locatorLabel(chunk.locator)}`}</strong>
                <p>{chunk.overlap_text && <mark>{chunk.overlap_text}</mark>}{chunk.text}</p>
                {chunk.text_truncated && <small>仅展示本块前 6,000 个字符</small>}
              </article>)}</div>
              {preview.data.has_more && <p>仅展示前 {preview.data.chunks.length} 块。</p>}
            </>}
          </>}
        </section>
      </div>
      <footer className="knowledge-actions">
        <button type="button" disabled={submitting} onClick={onDismiss}>{locked || outcomeUnknown ? '关闭' : '取消'}</button>
        <button className="primary-button" type="submit" disabled={locked || outcomeUnknown || submitting || preview.kind === 'loading' || !draft.policy || !entries.length}>
          {submitting ? '正在导入…' : '确认配置并导入'}
        </button>
      </footer>
    </form>
  </dialog>;
}
