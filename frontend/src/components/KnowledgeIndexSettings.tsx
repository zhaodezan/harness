import { useEffect, useState } from 'react';
import { api } from '../api';

export type ChunkPolicy = { strategy: 'fixed' | 'symbols' | 'auto'; chunk_tokens: number; overlap_tokens: number; separators: string[] };
export type ChunkSettings = ChunkPolicy & { neighbor_blocks: number; lexical_weight: number };
export type VectorMode = 'off' | 'local' | 'remote';
export type RemoteProfile = { profile_id: string; base_url: string; model: string; model_version: string; authorized: boolean };
export type IndexPolicy = ChunkPolicy & { vector_mode: VectorMode; profile_id?: string; remote_consent?: boolean };
export type IndexSettingsProps = { settings: ChunkSettings; vectorMode: VectorMode; remote: RemoteProfile | null };
type EmbeddingOptions = { provider: 'local' | 'remote'; local_ready: boolean; profile_id: string | null; base_url: string; model: string; model_version: string };
const modelSettings = '/plugins?tab=Embedding';
const formatSeparators = (values: string[]) => values.map((s) => s.replace(/[\\\r\n]/g, (ch) =>
  ch === '\n' ? '\\n' : ch === '\r' ? '\\r' : '\\\\')).join('\n');
const parseSeparators = (value: string) => value.split('\n').filter(Boolean).map((s) =>
  s.replace(/\\([\\nr])/g, (_, ch: string) => ch === 'n' ? '\n' : ch === 'r' ? '\r' : '\\'));

export function useKnowledgeIndexDraft({ settings, vectorMode, remote }: IndexSettingsProps, locked = false) {
  const [strategy, setStrategy] = useState(settings.strategy);
  const [tokens, setTokens] = useState(String(settings.chunk_tokens));
  const [overlap, setOverlap] = useState(String(settings.overlap_tokens));
  const [symbols, setSymbols] = useState(() => formatSeparators(settings.separators));
  const [mode, setMode] = useState(vectorMode);
  const [profileId, setProfileId] = useState(remote?.profile_id ?? '');
  const [consentedProfile, setConsentedProfile] = useState<string>();
  const [options, setOptions] = useState<EmbeddingOptions | null>(null);
  const [optionsError, setOptionsError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    void api<EmbeddingOptions>('/embedding', { signal: controller.signal }).then((value) => {
      if (!controller.signal.aborted) setOptions(value);
    }).catch((error: Error) => { if (!controller.signal.aborted) setOptionsError(error.message); });
    return () => controller.abort();
  }, []);

  const chunkPolicy: ChunkPolicy = { strategy, chunk_tokens: Number(tokens), overlap_tokens: Number(overlap),
    separators: parseSeparators(symbols) };
  const actualMode = locked ? vectorMode : mode;
  const active = options?.provider === 'remote' && options.profile_id ? options : null;
  const targetId = (locked ? remote?.profile_id : profileId) || active?.profile_id;
  const target = targetId && targetId === remote?.profile_id ? remote : targetId && targetId === active?.profile_id ? active : null;
  const needsConsent = actualMode === 'remote' && (!remote?.authorized || targetId !== remote.profile_id);
  const canAuthorize = !!targetId && targetId === active?.profile_id;
  const consent = !!targetId && consentedProfile === targetId;
  const setConsent = (value: boolean) => setConsentedProfile(value ? targetId ?? undefined : undefined);
  const policy: IndexPolicy | null = actualMode !== 'remote' ? { ...chunkPolicy, vector_mode: actualMode }
    : target && targetId && (!needsConsent || (canAuthorize && consent)) ? {
      ...chunkPolicy, vector_mode: 'remote', profile_id: targetId, ...(needsConsent ? { remote_consent: true } : {}),
    } : null;

  return { chunkPolicy, policy, strategy: locked ? settings.strategy : strategy, setStrategy,
    tokens: locked ? String(settings.chunk_tokens) : tokens, setTokens,
    overlap: locked ? String(settings.overlap_tokens) : overlap, setOverlap,
    symbols: locked ? formatSeparators(settings.separators) : symbols, setSymbols,
    mode: actualMode, setMode: (value: VectorMode) => { setMode(value); setConsentedProfile(undefined); },
    target, targetId, setProfileId: (value: string) => { setProfileId(value); setConsentedProfile(undefined); },
    remote, active, needsConsent, canAuthorize, consent, setConsent, options, optionsError };
}

export function KnowledgeIndexFields({ draft, busy, locked = false, onChunkChange }: {
  draft: ReturnType<typeof useKnowledgeIndexDraft>; busy: boolean; locked?: boolean; onChunkChange?: () => void;
}) {
  const { strategy, tokens, overlap, symbols, mode, target, targetId, remote, active, needsConsent } = draft;
  return <fieldset className="knowledge-index-fields" disabled={busy || locked}>
    <label>分块策略<select value={strategy} onChange={(e) => { draft.setStrategy(e.target.value as ChunkPolicy['strategy']); onChunkChange?.(); }}>
      <option value="fixed">固定 token</option><option value="symbols">按符号切</option><option value="auto">按文档结构自动切</option>
    </select></label>
    <label>每块 token 上限<input type="number" required min={1} max={8192} value={tokens} onChange={(e) => { draft.setTokens(e.target.value); onChunkChange?.(); }}/></label>
    <label>重叠 token 数<input type="number" required min={0} max={Number(tokens) - 1} value={overlap} onChange={(e) => { draft.setOverlap(e.target.value); onChunkChange?.(); }}/></label>
    {strategy === 'symbols' && <label>分隔符（每行一个，\n 表示换行，\r 表示回车，\\ 表示反斜杠）<textarea required value={symbols} onChange={(e) => { draft.setSymbols(e.target.value); onChunkChange?.(); }}/></label>}
    <label>向量索引<select aria-label="向量索引" value={mode} onChange={(e) => draft.setMode(e.target.value as VectorMode)}>
      <option value="off">不启用，仅 BM25 全文检索</option><option value="local">本地 · Qwen3-Embedding-0.6B</option>
      <option value="remote" disabled={!active && !remote}>已配置的远程 Embedding</option>
    </select></label>
    {!locked && mode === 'remote' && remote && active?.profile_id && remote.profile_id !== active.profile_id &&
      <label>远程配置<select value={targetId ?? ''} onChange={(e) => draft.setProfileId(e.target.value)}>
        <option value={remote.profile_id}>{remote.model} · {remote.base_url}</option>
        <option value={active.profile_id}>{active.model} · {active.base_url}</option>
      </select></label>}
    {mode === 'local' && draft.options && !draft.options.local_ready && <p>本地模型未安装，暂仅提供全文检索。<a href={modelSettings} target="_blank" rel="noreferrer">安装本地模型</a></p>}
    {mode === 'remote' && target && <p>远程模型：{target.model}{target.model_version && ` · ${target.model_version}`} · {target.base_url}</p>}
    {!locked && !active && <a href={modelSettings} target="_blank" rel="noreferrer">配置可选的远程模型</a>}
    {!locked && needsConsent && target && (draft.canAuthorize
      ? <label className="knowledge-checkbox"><input type="checkbox" checked={draft.consent} onChange={(e) => draft.setConsent(e.target.checked)}/>我确认文档片段和语义查询会发送到 {target.base_url}</label>
      : <p>请先在 Embedding 设置中配置并测试此远程服务，再重新打开此表单。</p>)}
    {draft.optionsError && <p className="knowledge-error" role="alert">无法加载 Embedding 选项：{draft.optionsError}</p>}
  </fieldset>;
}

export function KnowledgeIndexSettings({ settings, vectorMode, remote, locked, busy, onSave }: IndexSettingsProps & {
  locked: boolean; busy: boolean; onSave: (payload: object, kind: 'index' | 'recall' | 'reconnect') => void;
}) {
  const draft = useKnowledgeIndexDraft({ settings, vectorMode, remote }, locked);
  const [neighbors, setNeighbors] = useState(settings.neighbor_blocks);
  const [weight, setWeight] = useState(settings.lexical_weight);
  return <>
    <form className="knowledge-settings" onSubmit={(e) => {
      e.preventDefault();
      if (!locked && draft.policy) onSave({ ...draft.policy, confirm: true }, 'index');
    }}>
      <h3>入库配置</h3>
      <p>{locked ? '首次入库后已锁定。若要更换分块或向量模型，请新建知识库。' : '可以提前保存草稿，也可以在首次选择文件时设置并预览。第一个文件保存后将锁定配置。'}</p>
      <KnowledgeIndexFields draft={draft} busy={busy} locked={locked}/>
      {!locked && <button className="primary-button" disabled={busy || !draft.policy}>保存入库配置</button>}
    </form>
    {locked && remote && !remote.authorized && <form className="knowledge-settings" onSubmit={(e) => {
      e.preventDefault();
      if (draft.consent && draft.canAuthorize) onSave({ profile_id: remote.profile_id, remote_consent: true }, 'reconnect');
    }}><p>恢复的远程模型尚未授权。请先在 <a href={modelSettings}>Embedding 设置</a>配置相同的服务和模型。</p>
      {draft.canAuthorize && <><label className="knowledge-checkbox"><input type="checkbox" checked={draft.consent} onChange={(e) => draft.setConsent(e.target.checked)}/>我确认将资料及查询发送至 {remote.base_url}</label><button disabled={!draft.consent || busy}>授权原服务</button></>}
    </form>}
    <form className="knowledge-settings" onSubmit={(e) => {
      e.preventDefault(); onSave({ neighbor_blocks: neighbors, lexical_weight: weight }, 'recall');
    }}><h3>召回设置</h3>
      <label>每侧相邻块数<input type="number" min={0} max={20} required value={neighbors} onChange={(e) => setNeighbors(Number(e.target.value))}/></label>
      <p>命中后补充同一文件中前后的相邻分块，适用于所有切分方式。设为 0 则不补充。</p>
      {vectorMode !== 'off' && <label>混合检索权重：BM25 {weight}% / 向量 {100 - weight}%<input type="range" min={1} max={99} value={weight} onChange={(e) => setWeight(Number(e.target.value))}/></label>}
      <button className="primary-button" disabled={busy}>保存召回设置</button>
    </form>
  </>;
}
