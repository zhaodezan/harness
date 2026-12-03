import type { KnowledgeMode, SourceLocator } from './knowledgeSearch';
import type { RagDocument, RagModeResult, RagSummary } from './ragEvaluation';

export type EvaluationKind = 'agent' | 'harness' | 'rag';
export type DimensionDraft = { name: string; scenario_type: string; description: string; prompt: string };
export type EvaluationDimension = DimensionDraft & { id: string };

export function evaluationDimensionRows(dimensions: EvaluationDimension[], scenario: string) {
  return dimensions.filter((dimension) => !scenario || dimension.scenario_type === scenario)
    .map((dimension, index) => ({ dimension, number: index + 1 }));
}

export function serializeDimension({ name, scenario_type, description, prompt }: DimensionDraft): DimensionDraft {
  return { name: name.trim(), scenario_type: scenario_type.trim(), description: description.trim(), prompt };
}
export type RunStatus = 'queued' | 'running' | 'completed' | 'error' | 'cancelled' | 'interrupted';
export type CaseStatus = 'passed' | 'failed' | 'blocked' | 'error';
export type Trend = 'new_failure' | 'persistent_failure' | 'fixed';
export const CHECKS = [['answer_contains', '回答包含文本'], ['tool_succeeds', '工具执行成功'], ['source_document', '引用指定文档']] as const;
export type Check = { kind: typeof CHECKS[number][0]; value: string };
export type AgentCase = { name: string; prompt: string; checks: Check[]; knowledge_base_id?: string | null; knowledge_search_mode: KnowledgeMode };
export type SuiteDraft = { agent_id: string; name: string; cases: AgentCase[] };
export type AgentSuite = SuiteDraft & { id: string };
export type RunSummary = { id: string; kind: EvaluationKind; status: RunStatus; name: string; agent_name: string | null; total: number; finished: number; created_at: string };
export type CaseResult = {
  id: string; name: string; status: CaseStatus; duration_ms: number; reason?: string | null;
  severity?: 'high' | 'medium'; expected?: string; actual?: string; recommendation?: string | null;
  module?: string; regression?: boolean; trend?: Trend | null; answer?: string;
  checks?: (Check & { passed: boolean })[]; usage?: { input_tokens: number; output_tokens: number } | null;
  tools?: { name: string; status: string; success: boolean }[];
  sources?: { base_id: string; document_id: string; filename: string; locator: SourceLocator }[];
  modes?: RagModeResult[];
};
export type RunDetail = Pick<RunSummary, 'id' | 'kind' | 'status' | 'created_at'> & {
  snapshot: {
    name: string; cases: { id: string; name: string; prompt?: string; query?: string; expected_documents?: RagDocument[] }[];
    max_rounds?: number; agent_name?: string; model?: string; suite_version?: string; app_version?: string;
    base_name?: string; top_k?: number; modes?: KnowledgeMode[];
  };
  comparison: { baseline?: { id: string } | null; previous?: { id: string } | null; provisional?: boolean };
  results: CaseResult[];
  rag_summary?: RagSummary;
};

const runLabels: Record<RunStatus, string> = { queued: '排队中', running: '运行中', completed: '已完成', error: '存在运行错误', cancelled: '已取消', interrupted: '已中断' };
export const caseLabels: Record<CaseStatus, string> = { passed: '通过', failed: '未通过', blocked: '评测受限', error: '运行错误' };
const trends: Record<Trend, string> = { new_failure: '新增失败', persistent_failure: '持续失败', fixed: '已修复' };
export const isActiveRun = (status: RunStatus) => status === 'queued' || status === 'running';
export const trendLabel = (trend: Trend) => trends[trend];
export const reportProgress = (status: RunStatus, finished: number, total: number) => `${runLabels[status]} · ${finished} / ${total} 项`;
export const emptyCheck = (): Check => ({ kind: 'answer_contains', value: '' });
export const emptyCase = (): AgentCase => ({ name: '', prompt: '', knowledge_search_mode: 'hybrid', checks: [emptyCheck()] });
export const emptySuite = (): SuiteDraft => ({ agent_id: '', name: '', cases: [emptyCase()] });

export function serializeSuite(draft: SuiteDraft): SuiteDraft {
  return { agent_id: draft.agent_id, name: draft.name.trim(), cases: draft.cases.map((item) => ({
    name: item.name.trim(), prompt: item.prompt.trim(), knowledge_search_mode: item.knowledge_search_mode,
    ...(item.knowledge_base_id ? { knowledge_base_id: item.knowledge_base_id } : {}),
    checks: item.checks.map((check) => ({ ...check, value: check.value.trim() })),
  })) };
}

export function prioritizedResults(results: CaseResult[]) {
  const priority = (item: CaseResult) => item.trend === 'new_failure' ? 0 : item.status === 'failed' ? 1 : 2;
  return [...results].sort((a, b) => priority(a) - priority(b) || (a.status === 'failed' && b.status === 'failed'
    ? Number(b.severity === 'high') - Number(a.severity === 'high') : 0));
}
