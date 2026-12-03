import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { api } from '../api';
import { isActiveRun, reportProgress, type RunStatus } from '../evaluations';
import { TaskReport, type TaskReportData } from './EvaluationTaskReport';

const ROOT = '/evaluations/tasks';
const taskPath = (id: string) => `${ROOT}/${encodeURIComponent(id)}`;

type Choice = { id: string; name: string };
type ModelChoice = Choice & { model: string; base_url: string; revision: string };
type Options = {
  agents: ModelChoice[]; models: ModelChoice[]; datasets: (Choice & { case_count: number })[];
  dimensions: (Choice & { scenario_type: string })[]; max_dimensions: number;
};
type Task = { id: string; name: string; agent_name: string; dataset_name: string; status: RunStatus; finished: number; total: number };
type TaskDetail = Task & {
  judge_name: string; judge_model: string; report: TaskReportData | null;
  cases: { id: string; name: string; input: string; reference_output: string }[];
  results: { id: string; reason?: string; answer?: string; scores?: { dimension_id: string; score: number; reason: string }[] }[];
};

const pollTasks = (tasks: Task[]) => tasks.some((task) => isActiveRun(task.status));
const pollDetail = (task: TaskDetail) => isActiveRun(task.status);

function useLoad<T>(path: string, shouldPoll?: (data: T) => boolean) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState('');
  const [version, setVersion] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      let again = Boolean(shouldPoll);
      try {
        const value = await api<T>(path, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setData(value);
        setError('');
        again = Boolean(shouldPoll?.(value));
      } catch (err) {
        if (controller.signal.aborted) return;
        setError((err as Error).message);
      }
      if (again) timer = setTimeout(() => void load(), 1600);
    };
    void load();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [path, shouldPoll, version]);
  return { data, error, refresh: () => setVersion((value) => value + 1) };
}

function Dialog({ title, busy, onClose, children }: { title: string; busy?: boolean; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const panel = ref.current;
    panel?.showModal();
    return () => panel?.close();
  }, []);
  return <dialog ref={ref} className="eval-dataset-dialog" aria-labelledby="task-dialog-title"
    onCancel={(event) => { event.preventDefault(); if (!busy) onClose(); }}>
    <header><h3 id="task-dialog-title">{title}</h3><button type="button" disabled={busy} onClick={onClose}>返回列表</button></header>
    {children}
  </dialog>;
}

function CreateTask({ onClose, onCreated }: { onClose: () => void; onCreated: () => void }) {
  const { data: options, error: loadError, refresh } = useLoad<Options>(`${ROOT}/options`);
  const [name, setName] = useState('');
  const [agentId, setAgentId] = useState('');
  const [datasetId, setDatasetId] = useState('');
  const [judgeId, setJudgeId] = useState('');
  const [dimensionIds, setDimensionIds] = useState<string[]>([]);
  const [acknowledged, setAcknowledged] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const agent = options?.agents.find((item) => item.id === agentId);
  const judge = options?.models.find((item) => item.id === judgeId);
  const dataset = options?.datasets.find((item) => item.id === datasetId);
  const ready = name.trim() && agent && judge && dataset && dimensionIds.length && acknowledged;
  const submit = async () => {
    if (!ready || busy) return;
    setBusy(true);
    setError('');
    try {
      await api(ROOT, { method: 'POST', body: JSON.stringify({ name: name.trim(), agent_id: agent.id,
        agent_revision: agent.revision, dataset_id: dataset.id, judge_model_id: judge.id, judge_revision: judge.revision,
        dimension_ids: dimensionIds, acknowledged }) });
      onCreated();
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  };
  return <Dialog title="创建测评任务" busy={busy} onClose={onClose}>
    {loadError && <p role="alert" className="eval-warning">{loadError} <button type="button" onClick={refresh}>重试</button></p>}
    {!options && !loadError && <p role="status">正在加载创建选项…</p>}
    {options && <form onSubmit={(event) => { event.preventDefault(); void submit(); }}>
      <fieldset className="eval-dataset-fields" disabled={busy}>
        <label>任务名称<input required value={name} onChange={(event) => setName(event.target.value)}/></label>
        <div className="eval-row">
          <label><span id="task-agent-label">测评对象</span><select aria-labelledby="task-agent-label" required value={agentId} onChange={(event) => { setAgentId(event.target.value); setAcknowledged(false); }}>
            <option value="">选择已有 Agent</option>{options.agents.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select></label>
          <label><span id="task-dataset-label">测评集</span><select aria-labelledby="task-dataset-label" required value={datasetId} onChange={(event) => { setDatasetId(event.target.value); setAcknowledged(false); }}>
            <option value="">选择测评集</option>{options.datasets.map((item) => <option key={item.id} value={item.id}>{item.name}（{item.case_count} 条）</option>)}
          </select></label>
          <label><span id="task-judge-label">评分模型</span><select aria-labelledby="task-judge-label" required value={judgeId} onChange={(event) => { setJudgeId(event.target.value); setAcknowledged(false); }}>
            <option value="">选择已配置模型</option>{options.models.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.model}</option>)}
          </select></label>
        </div>
        {(!options.agents.length || !options.models.length || !options.datasets.length || !options.dimensions.length) &&
          <p className="eval-warning">创建任务需要已配置模型的 Agent、评分模型、测评集和至少一个测评维度。</p>}
        <fieldset className="eval-case">
          <legend>评分维度（请选择 1–{options.max_dimensions} 个）</legend>
          <div className="eval-task-dimension-options">
            {options.dimensions.map((item) => {
              const checked = dimensionIds.includes(item.id);
              return <label key={item.id} className="eval-consent"><input type="checkbox" checked={checked}
                disabled={!checked && dimensionIds.length >= options.max_dimensions} onChange={() => {
                  setDimensionIds((prior) => checked ? prior.filter((id) => id !== item.id) : [...prior, item.id]);
                  setAcknowledged(false);
                }}/>{item.name} · {item.scenario_type}</label>;
            })}
          </div>
        </fieldset>
        <div className="eval-callout">
          <strong>确认数据发送范围</strong>
          <p>用户输入、Agent 指令和使用的静态 Skill 内容可能发送给 Agent 模型；输入、实际回答、期望输出和维度标准会发送给评分模型。不会检索知识库，也不执行命令、脚本或外部工具。</p>
          {agent && <p>Agent 模型：{agent.model} · <code>{agent.base_url}</code></p>}
          {judge && <p>评分模型：{judge.model} · <code>{judge.base_url}</code></p>}
          <label className="eval-consent"><input type="checkbox" checked={acknowledged} onChange={(event) => setAcknowledged(event.target.checked)}/>同意发送本任务的数据到上述模型服务</label>
        </div>
      </fieldset>
      {error && <p className="eval-warning" role="alert">{error}</p>}
      <footer className="eval-row"><button type="submit" disabled={!ready || busy}>{busy ? '创建中…' : '创建并运行'}</button>
        <button type="button" disabled={busy} onClick={onClose}>取消</button></footer>
    </form>}
  </Dialog>;
}

function TaskDetails({ id, onClose, onChanged }: { id: string; onClose: () => void; onChanged: () => void }) {
  const { data, error: loadError, refresh } = useLoad<TaskDetail>(taskPath(id), pollDetail);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const cancel = async () => {
    if (!window.confirm('取消此测评任务？已完成的评分仍会保留。')) return;
    setBusy(true);
    setError('');
    try { await api(`${taskPath(id)}/cancel`, { method: 'POST' }); refresh(); onChanged(); }
    catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  };
  const results = new Map(data?.results.map((item) => [item.id, item]));
  const dimensionNames = new Map(data?.report?.dimensions.map((item) => [item.id, item.name]));
  return <Dialog title="测评任务详情" busy={busy} onClose={onClose}>
    {(error || loadError) && <p role="alert" className="eval-warning">{error || loadError}</p>}
    {!data && !loadError && <p role="status">正在加载任务…</p>}
    {data && <>
      <h4>{data.name}</h4>
      <p>测评对象：{data.agent_name} · 测评集：{data.dataset_name} · 评分模型：{data.judge_name}（{data.judge_model}）</p>
      <p role="status">{reportProgress(data.status, data.finished, data.total)}</p>
      {isActiveRun(data.status) && <button type="button" disabled={busy} onClick={() => void cancel()}>取消任务</button>}
      {data.report && <>
        <TaskReport report={data.report}/>
        {!!data.cases.length && <h4>用例结果</h4>}
        {data.cases.map((item) => {
          const result = results.get(item.id);
          return <details key={item.id} className="eval-result">
            <summary>{item.name} · {result?.scores?.length ? '已评分' : '未评分'}</summary>
            {result?.reason && <p className="eval-warning">{result.reason}</p>}
            <strong>用户输入</strong><pre className="eval-answer">{item.input}</pre>
            <strong>期望输出</strong><pre className="eval-answer">{item.reference_output}</pre>
            <strong>实际输出</strong><pre className="eval-answer">{result?.answer || '无'}</pre>
            {result?.scores && <ul>{result.scores.map((entry) => <li key={entry.dimension_id}>
              {dimensionNames.get(entry.dimension_id)}：{entry.score} / 5 · {entry.reason}
            </li>)}</ul>}
          </details>;
        })}
      </>}
    </>}
  </Dialog>;
}

export function EvaluationTasks() {
  const { data: tasks, error: loadError, refresh } = useLoad<Task[]>(ROOT, pollTasks);
  const [selection, setSelection] = useState<'create' | { id: string } | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState('');
  const trigger = useRef<HTMLButtonElement | null>(null);
  const createButton = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    if (selection || !trigger.current) return;
    (trigger.current.isConnected ? trigger.current : createButton.current)?.focus({ preventScroll: true });
    trigger.current = null;
  }, [selection]);
  const remove = async (task: Task) => {
    if (!window.confirm(`删除「${task.name}」及其报告？此操作无法撤销。`)) return;
    setDeleting(true);
    setError('');
    try { await api(taskPath(task.id), { method: 'DELETE' }); refresh(); }
    catch (err) { setError((err as Error).message); }
    finally { setDeleting(false); }
  };
  const close = () => setSelection(null);
  return <section className="plugin-list eval-panel" aria-labelledby="eval-task-heading">
    <h2 id="eval-task-heading">测评任务</h2>
    <p>用已有 Agent 运行测评集，并使用所选维度评分。</p>
    <button ref={createButton} className="primary-button" type="button" onClick={(event) => {
      trigger.current = event.currentTarget; setSelection('create');
    }}><span aria-hidden="true">＋ </span>创建任务</button>
    {(error || loadError) && <p role="alert" className="eval-warning">{error || loadError} {loadError && <button type="button" onClick={refresh}>重试</button>}</p>}
    {!tasks && !loadError && <p role="status">正在加载任务列表…</p>}
    {tasks?.length ? <div className="eval-dataset-case-scroll eval-task-list" role="region" aria-label="任务表格滚动区" tabIndex={0}>
      <table className="eval-dataset-case-table" aria-label="测评任务列表">
        <thead><tr>{['序号', '任务', '测评对象', '测评集', '状态', '操作'].map((label) => <th scope="col" key={label}>{label}</th>)}</tr></thead>
        <tbody>{tasks.map((task, index) => <tr key={task.id}>
          <td>{index + 1}</td><th scope="row">{task.name}</th><td>{task.agent_name}</td><td>{task.dataset_name}</td>
          <td>{reportProgress(task.status, task.finished, task.total)}</td>
          <td><div className="eval-row"><button type="button" onClick={(event) => {
            trigger.current = event.currentTarget; setSelection({ id: task.id });
          }}>详情</button><button type="button" disabled={deleting || isActiveRun(task.status)} onClick={() => void remove(task)}>删除</button></div></td>
        </tr>)}</tbody>
      </table>
    </div> : tasks && <p className="plugin-empty">还没有测评任务。</p>}
    {selection === 'create' ? <CreateTask onClose={close} onCreated={() => { close(); refresh(); }}/>
      : selection && <TaskDetails key={selection.id} id={selection.id} onClose={close} onChanged={refresh}/>}
  </section>;
}
