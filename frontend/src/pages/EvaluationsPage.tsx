import { useEffect, useState } from 'react';
import { api } from '../api';
import { CHECKS, caseLabels, emptyCase, emptyCheck, emptySuite, isActiveRun, prioritizedResults, reportProgress, serializeSuite, trendLabel } from '../evaluations';
import type { AgentCase, AgentSuite, CaseResult, EvaluationKind, RunDetail, RunSummary, SuiteDraft } from '../evaluations';
import { KnowledgeModePicker } from '../components/KnowledgeSearchPicker';
import { availableKnowledgeMode, locatorLabel } from '../knowledgeSearch';
import type { KnowledgeChoice } from '../knowledgeSearch';
import { RagReport, RagSuiteEditor } from '../components/RagEvaluation';
import { EvaluationDatasets } from '../components/EvaluationDatasets';
import { EvaluationDimensions } from '../components/EvaluationDimensions';
import { EvaluationTasks } from '../components/EvaluationTasks';

const ROOT = '/evaluations';
const names: Record<EvaluationKind, string> = { agent: 'Agent 评测', harness: 'Harness 评测', rag: 'RAG 评测' };
const json = (value: unknown) => JSON.stringify(value);
const timeLabel = (value: string) => new Date(value.replace(' ', 'T') + 'Z').toLocaleString();

type Agent = { id: string; name: string; model: string | null; mode: string };
type Document = { id: string; filename: string };

function CaseEditor({ value, onChange, libraries, disabled, index, onDelete }: {
  value: AgentCase; onChange: (value: AgentCase) => void; libraries: KnowledgeChoice[];
  disabled: boolean; index: number; onDelete?: () => void;
}) {
  const [documents, setDocuments] = useState<Document[]>([]);
  const [error, setError] = useState('');
  useEffect(() => {
    setDocuments([]); setError('');
    if (!value.knowledge_base_id) return;
    const controller = new AbortController();
    void api<Document[]>(`/knowledge-bases/${value.knowledge_base_id}/documents`, { signal: controller.signal })
      .then(setDocuments).catch((err: Error) => { if (!controller.signal.aborted) setError(err.message); });
    return () => controller.abort();
  }, [value.knowledge_base_id]);
  return <fieldset className="eval-case" disabled={disabled}>
    <legend>用例 {index + 1}</legend>
    <label>用例名称<input maxLength={120} required value={value.name} onChange={(e) => onChange({ ...value, name: e.target.value })}/></label>
    <label>测试问题<textarea rows={3} maxLength={8000} required value={value.prompt} onChange={(e) => onChange({ ...value, prompt: e.target.value })}/></label>
    <div className="eval-row">
      <label>知识库<select value={value.knowledge_base_id ?? ''} onChange={(e) => onChange({ ...value, knowledge_base_id: e.target.value,
        knowledge_search_mode: availableKnowledgeMode(libraries.find((item) => item.id === e.target.value), value.knowledge_search_mode),
        checks: value.checks.map((check) => check.kind === 'source_document' ? { ...check, value: '' } : check),
      })}><option value="">不使用知识库</option>{libraries.map((base) => <option key={base.id} value={base.id}>{base.name}</option>)}</select></label>
      {value.knowledge_base_id && <KnowledgeModePicker modes={libraries.find((item) => item.id === value.knowledge_base_id)?.search_modes} value={value.knowledge_search_mode} onChange={(mode) => onChange({ ...value, knowledge_search_mode: mode })} disabled={disabled}/>}
    </div>
    {error && <small className="eval-warning" role="alert">无法读取知识库文件：{error}</small>}
    <div className="eval-check-list"><strong>通过条件（全部满足）</strong>
      {value.checks.map((check, i) => {
        const change = (update: typeof check) => onChange({ ...value, checks: value.checks.map((item, j) => j === i ? update : item) });
        return <div className="eval-row" key={i}>
          <select aria-label={`条件 ${i + 1} 类型`} value={check.kind} onChange={(e) => change({ kind: e.target.value as typeof check.kind, value: '' })}>
            {CHECKS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select>
          {check.kind === 'source_document' ? <select aria-label={`条件 ${i + 1} 文档`} required value={check.value} onChange={(e) => change({ ...check, value: e.target.value })}>
            <option value="">{value.knowledge_base_id ? '选择文档' : '请先选择知识库'}</option>{documents.map((doc) => <option key={doc.id} value={doc.id}>{doc.filename}</option>)}
          </select> : <input aria-label={`条件 ${i + 1} 期望值`} required maxLength={500} placeholder={check.kind === 'tool_succeeds' ? '工具名称，如 search_knowledge_base' : '输入期望包含的文本'} value={check.value} onChange={(e) => change({ ...check, value: e.target.value })}/>}
          {value.checks.length > 1 && <button type="button" aria-label={`移除条件 ${i + 1}`} onClick={() => onChange({ ...value, checks: value.checks.filter((_, j) => j !== i) })}>移除</button>}
        </div>;
      })}
      <div className="eval-row"><button type="button" disabled={value.checks.length >= 10} onClick={() => onChange({ ...value, checks: [...value.checks, emptyCheck()] })}>添加条件</button>
        {onDelete && <button type="button" onClick={onDelete}>移除用例</button>}</div>
    </div>
  </fieldset>;
}

function ResultCard({ result, prompt }: { result: CaseResult; prompt?: string }) {
  return <details className="eval-result" open={result.status !== 'passed' || undefined}>
    <summary><strong>{result.name}</strong><span className={`eval-status ${result.status}`}>{caseLabels[result.status]}</span>
      {result.trend && <span>{trendLabel(result.trend)}</span>}{result.regression && <span>相对基线退步</span>}<small>{(result.duration_ms / 1000).toFixed(2)} 秒</small></summary>
    {result.reason && <p>{result.reason}</p>}
    {result.expected && <p><strong>预期：</strong>{result.expected}</p>}
    {result.actual && <p><strong>实际：</strong>{result.actual}</p>}
    {result.recommendation && <><p className="eval-warning"><strong>升级建议</strong> · {result.severity === 'high' ? '优先排查' : '建议排查'}：{result.recommendation}</p>
      <p><code>{result.module}</code></p></>}
    {prompt && <p><strong>测试问题：</strong>{prompt}</p>}
    {result.answer !== undefined && <>
      <pre className="eval-answer">{result.answer || '未返回回答'}</pre>
      <p>Token：{result.usage ? `输入 ${result.usage.input_tokens} / 输出 ${result.usage.output_tokens}` : '未知'}</p>
    </>}
    {result.checks && <ul>{result.checks.map((check, i) => <li key={i}>{check.passed ? '通过' : '未通过'} · {CHECKS.find(([id]) => id === check.kind)?.[1]}：{check.value}</li>)}</ul>}
    {!!result.tools?.length && <p>工具轨迹：{result.tools.map((tool) => `${tool.name}（${tool.success ? '成功' : tool.status}）`).join('、')}</p>}
    {!!result.sources?.length && <p>来源：{result.sources.map((source) => [source.filename, locatorLabel(source.locator)].filter(Boolean).join(' · ')).join('；')}</p>}
  </details>;
}

export function EvaluationsPage({ agents }: { agents: Agent[] }) {
  const [kind, setKind] = useState<EvaluationKind>('agent');
  const [management, setManagement] = useState<'dimensions' | 'datasets' | 'tasks' | null>(null);
  const [suites, setSuites] = useState<AgentSuite[]>([]);
  const [suiteId, setSuiteId] = useState('');
  const [draft, setDraft] = useState<SuiteDraft>(emptySuite);
  const [libraries, setLibraries] = useState<KnowledgeChoice[]>([]);
  const [acknowledged, setAcknowledged] = useState(false);
  const [history, setHistory] = useState<RunSummary[]>([]);
  const [active, setActive] = useState<RunSummary | null>(null);
  const [report, setReport] = useState<RunDetail | null>(null);
  const [runId, setRunId] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const agent = agents.find((item) => item.id === draft.agent_id);
  const saved = suites.find((suite) => suite.id === suiteId);
  const dirty = !saved || json(serializeSuite(draft)) !== json(serializeSuite(saved));

  useEffect(() => {
    const controller = new AbortController();
    void api<AgentSuite[]>(`${ROOT}/suites`, { signal: controller.signal })
      .then((items) => { if (!controller.signal.aborted) setSuites(items); })
      .catch((err: Error) => { if (!controller.signal.aborted) setError(err.message); });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    setLibraries([]);
    if (!draft.agent_id) return;
    const controller = new AbortController();
    void api<{ knowledge_bases: KnowledgeChoice[] }>(`/agents/${draft.agent_id}/chat-options`, { signal: controller.signal })
      .then((value) => { if (!controller.signal.aborted) setLibraries(value.knowledge_bases); })
      .catch((err: Error) => { if (!controller.signal.aborted) setError(err.message); });
    return () => controller.abort();
  }, [draft.agent_id]);

  useEffect(() => {
    if (management) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const update = async () => {
      try {
        const [listed, latest] = await Promise.all([
          api<RunSummary[]>(`${ROOT}/runs?kind=${kind}&limit=100`, { signal: controller.signal }),
          api<RunSummary[]>(`${ROOT}/runs?limit=1`, { signal: controller.signal }),
        ]);
        if (controller.signal.aborted) return;
        setHistory(listed);
        setActive(latest[0] && isActiveRun(latest[0].status) ? latest[0] : null);
        const selected = listed.some((item) => item.id === runId) ? runId : listed[0]?.id;
        if (runId && selected !== runId) setRunId('');
        if (!selected) setReport(null);
        else {
          const detail = await api<RunDetail>(`${ROOT}/runs/${selected}`, { signal: controller.signal });
          if (!controller.signal.aborted) setReport(detail.kind === kind ? detail : null);
        }
      } catch (err) { if (!controller.signal.aborted) setError((err as Error).message); }
      if (!controller.signal.aborted) timer = setTimeout(() => void update(), 1600);
    };
    void update();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [kind, runId, refresh, management]);

  const operation = async (fn: () => Promise<void>) => {
    setBusy(true); setError('');
    try { await fn(); } catch (err) { setError((err as Error).message); } finally { setBusy(false); }
  };
  const selectSuite = (id: string) => {
    setSuiteId(id); setAcknowledged(false); setDraft(suites.find((item) => item.id === id) ?? emptySuite());
  };
  const saveSuite = () => void operation(async () => {
    const suite = await api<AgentSuite>(suiteId ? `${ROOT}/suites/${suiteId}` : `${ROOT}/suites`, {
      method: suiteId ? 'PUT' : 'POST', body: json(serializeSuite(draft)),
    });
    setSuites((items) => [suite, ...items.filter((item) => item.id !== suite.id)]);
    setSuiteId(suite.id); setDraft(suite); setAcknowledged(false);
  });
  const start = () => void operation(async () => {
    const { id } = await api<{ id: string }>(`${ROOT}/runs`, { method: 'POST', body: json(kind === 'agent'
      ? { kind, suite_id: suiteId, acknowledged } : { kind }) });
    setReport(null); setRunId(id); setAcknowledged(false); setRefresh((n) => n + 1);
  });
  const heading = report?.kind === kind ? report : null;
  const answered = heading?.results.filter((item) => item.status === 'passed').length ?? 0;
  const scored = heading?.results.filter((item) => item.status === 'passed' || item.status === 'failed').length ?? 0;

  return <section className="evaluation-page">
    <header className="knowledge-page-heading"><div><div className="eyebrow">WORKSPACE EVALUATION</div><h1>评测</h1>
      <p>验证 Agent 的任务表现、Harness 升级后的运行机制，或知识库的检索质量。</p></div></header>
    <nav className="knowledge-tabs" aria-label="评测类别">
      {(['agent', 'harness', 'rag'] as const).map((item) => <button key={item} className={!management && kind === item ? 'active' : ''} aria-pressed={!management && kind === item} onClick={() => {
        setManagement(null); setKind(item); setRunId(''); setReport(null); setError('');
      }}>{names[item]}</button>)}
      <button className={management === 'dimensions' ? 'active' : ''} aria-pressed={management === 'dimensions'} onClick={() => setManagement('dimensions')}>测评维度管理</button>
      <button className={management === 'datasets' ? 'active' : ''} aria-pressed={management === 'datasets'} onClick={() => setManagement('datasets')}>测评集管理</button>
      <button className={management === 'tasks' ? 'active' : ''} aria-pressed={management === 'tasks'} onClick={() => setManagement('tasks')}>测评任务</button>
    </nav>
    {management === 'tasks' ? <EvaluationTasks/> : management === 'datasets' ? <EvaluationDatasets/> : management === 'dimensions' ? <EvaluationDimensions/> : <>
    {error && <div className="plugin-message error" role="alert">{error}<button onClick={() => setError('')} aria-label="关闭错误">×</button></div>}
    {active && <p role="status">{names[active.kind]}正在运行：{reportProgress(active.status, active.finished, active.total)}
      {kind !== active.kind && <button className="eval-link" onClick={() => { setKind(active.kind); setRunId(active.id); setReport(null); }}>查看运行</button>}</p>}
    {kind === 'agent' ? <section className="plugin-list eval-panel"><h2>Agent 用例集</h2>
      <div className="eval-row"><label>已保存的用例集<select value={suiteId} onChange={(e) => selectSuite(e.target.value)}>
        <option value="">新建用例集</option>{suites.map((suite) => <option key={suite.id} value={suite.id}>{suite.name}</option>)}
      </select></label>{saved && <button type="button" disabled={busy} onClick={() => {
        if (window.confirm('删除此用例集？历史报告会保留。')) void operation(async () => {
          await api(`${ROOT}/suites/${suiteId}`, { method: 'DELETE' }); setSuites((items) => items.filter((item) => item.id !== suiteId)); selectSuite('');
        });
      }}>删除用例集</button>}</div>
      <form onSubmit={(e) => { e.preventDefault(); saveSuite(); }}>
        <div className="eval-row"><label>Agent<select required value={draft.agent_id} onChange={(e) => {
          setAcknowledged(false); setDraft({ ...draft, agent_id: e.target.value, cases: draft.cases.map((item) => ({ ...item, knowledge_base_id: null, checks: item.checks.map((check) => check.kind === 'source_document' ? { ...check, value: '' } : check) })) });
        }}><option value="">请选择</option>{draft.agent_id && !agent && <option value={draft.agent_id}>Agent 已不存在</option>}
          {agents.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
          <label>用例集名称<input maxLength={120} required value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })}/></label></div>
        {draft.cases.map((item, index) => <CaseEditor key={index} value={item} index={index} libraries={libraries} disabled={busy}
          onChange={(value) => setDraft((prior) => ({ ...prior, cases: prior.cases.map((entry, i) => i === index ? value : entry) }))}
          onDelete={draft.cases.length > 1 ? () => setDraft({ ...draft, cases: draft.cases.filter((_, i) => i !== index) }) : undefined}/>)}
        <div className="eval-row"><button type="button" disabled={busy || draft.cases.length >= 20} onClick={() => setDraft({ ...draft, cases: [...draft.cases, emptyCase()] })}>添加用例</button>
          <button disabled={busy || !agent || !dirty} type="submit">保存用例集</button></div>
      </form>
      <div className="eval-callout"><strong>{agent?.model ? `将调用 ${agent.model} · ${agent.mode === 'plan_execute' ? 'Plan-Execute' : 'ReAct'}` : '请选择已配置模型的 Agent'}</strong>
        <p>问题、Agent 指令和所用检索片段可能发送给配置的模型。若已启用远程 Embedding，使用向量检索时查询也会发给该服务。报告保存在本机。</p>
        <p>只开放已授权的知识库和静态 Skill 资源；不运行命令、脚本、MCP、数据库或 Agent 委派。每题最多 20 轮模型请求。</p>
        <label className="eval-consent"><input type="checkbox" checked={acknowledged} onChange={(e) => setAcknowledged(e.target.checked)}/>同意使用此 Agent 配置的模型和所选检索方式运行评测</label>
        <button className="primary-button" disabled={busy || !!active || dirty || !acknowledged || !agent?.model} onClick={start}>运行 Agent 评测</button>
      </div>
    </section> : kind === 'rag' ? <RagSuiteEditor active={!!active} onStarted={(id) => {
      setKind('rag'); setRunId(id); setReport(null); setRefresh((n) => n + 1);
    }}/> : <section className="plugin-list eval-panel"><h2>Harness 内置回归</h2>
      <p>用模拟模型、模拟工具和临时数据验证实际运行流程，不需要 API 密钥，也不读取现有聊天和知识库。</p>
      <p>覆盖工具授权与审批、模型轮次上限、计划执行、知识库范围和异常处理。失败报告提供排查建议，不会自动修改代码。</p>
      <button className="primary-button" disabled={busy || !!active} onClick={start}>运行 Harness 回归</button>
    </section>}
    <section className="plugin-list eval-panel" aria-label="历史报告"><h2>历史报告</h2>
      {!history.length && !heading ? <p className="plugin-empty">还没有{names[kind]}记录</p> : <>
        {history.length > 0 && <label>查看报告<select value={runId || history[0]?.id || ''} onChange={(e) => { setRunId(e.target.value); setReport(null); }}>
          {runId && !history.some((item) => item.id === runId) && <option value={runId}>当前报告</option>}
          {history.map((item) => <option key={item.id} value={item.id}>{item.name} · {timeLabel(item.created_at)} · {reportProgress(item.status, item.finished, item.total)}</option>)}
        </select></label>}
        {heading && <article className="eval-report">
          <div className="eval-row"><h3>{heading.snapshot.name}</h3><span role="status">{reportProgress(heading.status, heading.results.length, heading.snapshot.cases?.length ?? 0)}</span>
            {isActiveRun(heading.status)
              ? <button disabled={busy} onClick={() => void operation(async () => { await api(`${ROOT}/runs/${heading.id}/cancel`, { method: 'POST' }); setRefresh((n) => n + 1); })}>取消评测</button>
              : <button disabled={busy} onClick={() => { if (window.confirm('删除这份本地评测报告？')) void operation(async () => {
                await api(`${ROOT}/runs/${heading.id}`, { method: 'DELETE' }); setRunId(''); setReport(null); setRefresh((n) => n + 1);
              }); }}>删除报告</button>}</div>
          {heading.kind === 'rag' ? <RagReport report={heading}/> : <>
            {heading.kind === 'agent' ? <p>{heading.snapshot.agent_name} · {heading.snapshot.model} · 每题最多 {heading.snapshot.max_rounds} 轮</p>
              : <p>用例集 v{heading.snapshot.suite_version} · {heading.snapshot.app_version}<br/>
                {heading.comparison.baseline ? `${heading.comparison.provisional ? '临时基线' : '最近通过基线'}：${heading.comparison.baseline.id.slice(0, 8)}` : '暂无同版本基线'}
                {heading.comparison.previous && ` · 上次完整运行：${heading.comparison.previous.id.slice(0, 8)}`}</p>}
            <p>通过 {answered} 项 / 已判定 {scored} 项{scored > 0 && `（${Math.round(100 * answered / scored)}%）`}</p>
            {(heading.kind === 'harness' ? prioritizedResults(heading.results) : heading.results).map((item) => <ResultCard key={item.id} result={item}
              prompt={heading.snapshot.cases?.find((entry) => entry.id === item.id)?.prompt}/>)}
          </>}
        </article>}
      </>}
    </section>
    </>}
  </section>;
}
