import { useEffect, useRef, useState, type FormEvent } from 'react';
import { errorMessage, kindLabels, locatorLines, mapsApi, originalUrl, type Consent, type Draft, type JobStatus, type JobView, type ModelOption, type NodeSummary, type Theme } from './api';

const statusLabels: Record<JobStatus, string> = {
  awaiting_confirmation: '待发送确认', queued: '排队', extracting: '提取原文', chunking: '语义分块', organizing: '生成区域',
  ready: '待确认发布', published: '已发布', failed: '失败', canceled: '已取消',
};
const failureLabels: Record<string, string> = {
  timeout: '模型响应超时', rate_limit: '模型服务限流', provider_error: '模型服务不可用',
  invalid_model_output: '模型返回的结构未通过校验', empty_source: '没有可提取的正文', parse_failed: '无法解析原件',
  interrupted: '任务中断', model_changed: '模型配置发生变化，请重新确认',
};
const isActive = (status: JobStatus) => ['queued', 'extracting', 'chunking', 'organizing'].includes(status);

type ThemeChoice = NodeSummary & { caption: string; ancestorIds: string[] };
function useThemes(mapId: string, revision: number, enabled: boolean) {
  const [state, setState] = useState<{ choices: ThemeChoice[]; error?: string; loading: boolean }>({ choices: [], loading: true });
  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    setState({ choices: [], loading: true });
    const children = async (parent: string | null, path: ThemeChoice[]): Promise<ThemeChoice[]> => {
      const layer = await mapsApi.layer(mapId, parent, controller.signal);
      const choices: ThemeChoice[] = [];
      for (const node of layer.children) {
        if (node.kind !== 'theme' || path.some(item => item.id === node.id)) continue;
        const choice = { ...node, caption: [...path, node].map(item => item.label).join(' / '), ancestorIds: path.map(item => item.id) };
        choices.push(choice);
        if (node.has_children) choices.push(...await children(node.id, [...path, choice]));
      }
      return choices;
    };
    void children(null, []).then(choices => {
      if (!controller.signal.aborted) setState({ choices, loading: false });
    }).catch(err => {
      if (!controller.signal.aborted) setState({ choices: [], error: errorMessage(err), loading: false });
    });
    return () => controller.abort();
  }, [mapId, revision, enabled]);
  return state;
}

function DraftOutline({ draft }: { draft: Draft }) {
  const sections = new Map<string | null, Draft['sections']>();
  const blocks = new Map<string | null, Draft['blocks']>();
  for (const section of draft.sections) sections.set(section.parent_key, [...(sections.get(section.parent_key) ?? []), section]);
  for (const block of draft.blocks) blocks.set(block.section_key, [...(blocks.get(block.section_key) ?? []), block]);
  const [open, setOpen] = useState<number | null>(null);
  const descendants = (parent: string | null) => <ul className="km-outline">
    {[...(blocks.get(parent) ?? [])].sort((a, b) => a.start - b.start).map(block => <li key={block.start}>
      <button type="button" aria-expanded={open === block.start} onClick={() => setOpen(open === block.start ? null : block.start)}>原文块 · {block.label}</button>
      {open === block.start && <div><p className="km-muted">{locatorLines(block.locators).join('、')}</p><p className="km-literal">{block.body}</p></div>}
    </li>)}
    {[...(sections.get(parent) ?? [])].sort((a, b) => a.ordinal - b.ordinal).map(section => <li key={section.key}><details open={parent === null || undefined}>
      <summary>{section.kind === 'semantic' ? '语义子区' : '章节'} · {section.label}</summary>{descendants(section.key)}
    </details></li>)}
  </ul>;
  return descendants(null);
}

type Props = { mapId: string; models: ModelOption[]; focused: NodeSummary | null; onChanged: () => void };

export function ImportPanel({ mapId, models, focused, onChanged }: Props) {
  const [jobs, setJobs] = useState<JobView[]>();
  const [reload, setReload] = useState(0);
  const [files, setFiles] = useState<File[]>([]);
  const [model, setModel] = useState('');
  const [update, setUpdate] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [jobsError, setJobsError] = useState('');
  const [notice, setNotice] = useState('');
  const [approval, setApproval] = useState<{ job: JobView; data: Consent }>();
  const [preview, setPreview] = useState<{ job: JobView; draft: Draft }>();
  const [theme, setTheme] = useState<Theme>({ kind: 'unclassified' });
  const [draftLabel, setDraftLabel] = useState('');
  const [managing, setManaging] = useState(false);
  const [addLabel, setAddLabel] = useState('');
  const [editLabel, setEditLabel] = useState('');
  const [newParent, setNewParent] = useState('');
  const fileInput = useRef<HTMLInputElement>(null);
  const alive = useRef(true);
  const themeList = useThemes(mapId, reload, !!preview || managing);
  const documentId = focused?.kind === 'document' ? focused.document_id : null;

  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    setUpdate(false); setEditLabel(focused?.label ?? ''); setNewParent('');
  }, [focused?.id, focused?.label]);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const values = await mapsApi.jobs(mapId, controller.signal);
        if (controller.signal.aborted) return;
        setJobs(values); setJobsError('');
        if (values.some(job => isActive(job.status))) timer = setTimeout(poll, 1200);
      } catch (err) {
        if (!controller.signal.aborted) setJobsError(errorMessage(err));
      }
    };
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [mapId, reload]);

  const refresh = () => setReload(value => value + 1);
  const run = async (action: () => Promise<void>) => {
    setBusy(true); setError(''); setNotice('');
    try { await action(); } catch (err) { if (alive.current) setError(errorMessage(err)); }
    finally { if (alive.current) setBusy(false); }
  };
  const changed = () => { if (alive.current) { refresh(); onChanged(); } };

  function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const replacement = update && documentId ? documentId : undefined;
    const batch = replacement ? files.slice(0, 1) : files;
    void run(async () => {
      const failed: string[] = [];
      let accepted = 0;
      for (const file of batch) {
        if (!alive.current) break;
        try { await mapsApi.upload(mapId, file, model, replacement); accepted++; }
        catch (err) { failed.push(`${file.name}：${errorMessage(err)}`); }
      }
      if (!alive.current) return;
      setNotice(`已添加 ${accepted} 份文件，请逐份查看发送范围。`);
      if (failed.length) setError(failed.join('；'));
      setFiles([]); if (fileInput.current) fileInput.current.value = '';
      refresh();
    });
  }

  return <section className="km-import" aria-label="导入、发布与区域管理">
    <details open><summary>导入文档</summary>
      <p className="km-muted">支持 Markdown、TXT、DOCX 和有文本层的 PDF。发送前逐份确认，不会扫描本机目录。</p>
      <form className="km-form" onSubmit={upload}>
        {documentId && <label className="km-row"><input type="checkbox" checked={update} disabled={busy} onChange={event => {
          setUpdate(event.target.checked); setFiles([]); if (fileInput.current) fileInput.current.value = '';
        }} /> 更新「{focused?.label}」，发布前保留旧版</label>}
        <label>文档文件 <input ref={fileInput} type="file" multiple={!update} accept=".md,.markdown,.txt,.docx,.pdf" disabled={busy}
          onChange={event => setFiles(Array.from(event.target.files ?? []))} /></label>
        <label>建图模型 <select value={model} disabled={busy} onChange={event => setModel(event.target.value)}><option value="">请选择已配置模型</option>
          {models.map(item => <option key={item.id} value={item.id}>{item.name} · {item.model}</option>)}</select></label>
        <button type="submit" disabled={busy || !model || !files.length}>{update ? '提交新版供确认' : '添加文件供确认'}</button>
      </form>
    </details>

    <details open><summary>文档任务{jobs ? `（${jobs.length}）` : ''}</summary>
      {jobsError && <p role="alert">{jobsError} <button type="button" onClick={refresh}>刷新任务</button></p>}
      {!jobs && !jobsError && <p role="status">正在读取任务…</p>}
      {jobs?.length === 0 && <p className="km-muted">还没有导入任务。</p>}
      {!!jobs?.length && <ul className="km-jobs" aria-label="文件状态">
        {jobs.map(job => <li key={job.id}><div><strong>{job.filename}</strong> · <span>{statusLabels[job.status] ?? job.status}</span>
          {job.error_code && <p>{failureLabels[job.error_code] ?? '处理失败，请重试。'}</p>}</div>
          <div className="km-row">
          {job.status === 'awaiting_confirmation' && <><button type="button" disabled={busy} onClick={() => void run(async () => {
            setPreview(undefined); setApproval(undefined); setApproval({ job, data: await mapsApi.consent(mapId, job.id) });
          })}>查看发送范围</button><button type="button" disabled={busy} onClick={() => void run(async () => {
            await mapsApi.cancel(mapId, job.id); if (approval?.job.id === job.id) setApproval(undefined); refresh();
          })}>取消任务</button></>}
          {job.status === 'failed' && <button type="button" disabled={busy} onClick={() => void run(async () => {
            await mapsApi.retry(mapId, job.id); refresh();
          })}>重试</button>}
          {job.status === 'ready' && <><button type="button" disabled={busy} onClick={() => void run(async () => {
            setApproval(undefined); setPreview(undefined);
            const draft = await mapsApi.draft(mapId, job.id);
            setTheme(draft.theme_suggestion ?? { kind: 'unclassified' }); setDraftLabel(''); setPreview({ job, draft });
          })}>预览草稿</button><button type="button" disabled={busy} onClick={() => void run(async () => {
            await mapsApi.cancel(mapId, job.id); if (preview?.job.id === job.id) setPreview(undefined); refresh();
          })}>放弃草稿</button></>}
        </div></li>)}
      </ul>}
    </details>
    {approval && <div className="km-notice"><h3>发送前确认 · {approval.job.filename}</h3>
      <p>服务：{approval.data.service} · 模型：{approval.data.model}</p><p>{approval.data.scope}</p>
      <div className="km-row"><button type="button" disabled={busy} onClick={() => void run(async () => {
        await mapsApi.start(mapId, approval.job.id, approval.data.token); setApproval(undefined); refresh();
      })}>同意并发送</button><button type="button" disabled={busy} onClick={() => setApproval(undefined)}>暂不发送</button></div>
    </div>}
    {preview && <section className="km-notice" aria-label="草稿预览">
      <div className="km-row km-spread"><h3>草稿 · {preview.job.filename}</h3><button type="button" onClick={() => setPreview(undefined)}>关闭预览</button></div>
      <p>{preview.draft.sections.length} 个子区 · {preview.draft.blocks.length} 个原文块</p>
      {preview.draft.missing_pages > 0 && <p role="status">有 {preview.draft.missing_pages} 页无可提取文本，未为这些页生成原文。</p>}
      <a href={originalUrl(mapId, preview.job.document_id, preview.job.version_id)} download={preview.job.filename}>下载草稿原件</a>
      <DraftOutline key={preview.job.id} draft={preview.draft} />
      <form className="km-form" onSubmit={event => { event.preventDefault(); void run(async () => {
        await mapsApi.publish(mapId, preview.job.id, theme.kind === 'new' ? { ...theme, label: theme.label.trim() } : theme, draftLabel.trim() || undefined);
        setPreview(undefined); setNotice('文档已发布，地图已刷新。'); changed();
      }); }}>
        <label>文档区域名 <input value={draftLabel} onChange={event => setDraftLabel(event.target.value)} placeholder="使用默认文档名" maxLength={120} /></label>
        <label>主归属 <select value={theme.kind === 'existing' ? `id:${theme.id}` : theme.kind} onChange={event => {
          const value = event.target.value;
          setTheme(value.startsWith('id:') ? { kind: 'existing', id: value.slice(3) } : value === 'new' ? { kind: 'new', label: '' } : { kind: 'unclassified' });
        }}><option value="unclassified">未归类</option><option value="new">新建主题</option>
          {theme.kind === 'existing' && !themeList.choices.some(item => item.id === theme.id) && <option value={`id:${theme.id}`} disabled>建议的已有主题（待核对）</option>}
          {themeList.choices.map(item => <option value={`id:${item.id}`} key={item.id}>{item.caption}</option>)}</select></label>
        {theme.kind === 'new' && <label>新主题名 <input required maxLength={120} value={theme.label} onChange={event => setTheme({ kind: 'new', label: event.target.value })} /></label>}
        <button className="km-primary" type="submit" disabled={busy || (theme.kind === 'new' && !theme.label.trim()) || (theme.kind === 'existing' && !themeList.choices.some(item => item.id === theme.id))}>确认发布</button>
      </form>
    </section>}
    <details onToggle={event => setManaging(event.currentTarget.open)}><summary>主题与文档管理</summary>
      <form className="km-row" onSubmit={event => { event.preventDefault(); void run(async () => {
        await mapsApi.addTheme(mapId, addLabel.trim(), focused?.kind === 'theme' ? focused.id : null); setAddLabel(''); changed();
      }); }}>
        <label>{focused?.kind === 'theme' ? `在「${focused.label}」下添加主题` : '添加顶层主题'} <input required maxLength={120} value={addLabel} onChange={event => setAddLabel(event.target.value)} /></label>
        <button type="submit" disabled={busy || !addLabel.trim()}>确认添加</button>
      </form>
      {(focused?.kind === 'theme' || documentId) && <div className="km-form" key={focused?.id}>
        <form className="km-row" onSubmit={event => { event.preventDefault(); void run(async () => {
          const label = editLabel.trim();
          if (documentId) await mapsApi.editDocument(mapId, documentId, { label });
          else if (focused) await mapsApi.editTheme(mapId, focused.id, { label });
          changed();
        }); }}><label>{kindLabels[focused!.kind]}名 <input required maxLength={120} value={editLabel} onChange={event => setEditLabel(event.target.value)} /></label>
          <button type="submit" disabled={busy || !editLabel.trim() || editLabel.trim() === focused?.label}>确认改名</button></form>
        <form className="km-row" onSubmit={event => { event.preventDefault(); void run(async () => {
          if (documentId) await mapsApi.editDocument(mapId, documentId, { theme_id: newParent });
          else if (focused) await mapsApi.editTheme(mapId, focused.id, { parent_id: newParent === 'root' ? null : newParent });
          setNewParent(''); changed();
        }); }}><label>移至 <select value={newParent} onChange={event => setNewParent(event.target.value)}>
          <option value="">选择目标主题</option>{!documentId && focused?.parent_id && <option value="root">地图顶层</option>}
          {themeList.choices.filter(item => item.id !== focused?.id && item.id !== focused?.parent_id && !item.ancestorIds.includes(focused?.id ?? '')).
            map(item => <option key={item.id} value={item.id}>{item.caption}</option>)}</select></label>
          <button type="submit" disabled={busy || !newParent}>确认移动</button></form>
        {focused?.kind === 'theme' && <button type="button" disabled={busy || focused.has_children} onClick={() => {
          if (window.confirm(`删除空主题「${focused.label}」？`)) void run(async () => { await mapsApi.deleteTheme(mapId, focused.id); changed(); });
        }}>删除空主题</button>}
      </div>}
      <p className="km-muted">打开主题或文档区域后，可在此改名或移动。</p>
    </details>
    {(preview || managing) && themeList.loading && <p role="status">正在读取主题…</p>}
    {(preview || managing) && themeList.error && <p role="alert">{themeList.error} <button type="button" onClick={refresh}>刷新</button></p>}
    {notice && <p role="status">{notice}</p>}{error && <p role="alert">{error}</p>}
  </section>;
}
