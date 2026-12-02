import { KNOWLEDGE_MODES } from './knowledgeSearch';
import type { KnowledgeMode } from './knowledgeSearch';

export type RagCase = { query: string; expected_document_ids: string[] };
export type RagSuiteDraft = { base_id: string; name: string; top_k: number; modes: KnowledgeMode[]; cases: RagCase[] };
export type RagSuite = RagSuiteDraft & { id: string };
export type RagDocument = { document_id: string; filename: string };
export type RagModeResult = {
  mode: KnowledgeMode; effective_mode: KnowledgeMode | null; status: string; reason: string | null;
  duration_ms: number; documents: (RagDocument & { rank: number })[]; missing_document_ids: string[];
  metrics: { hit: number; recall: number; reciprocal_rank: number; first_rank: number | null } | null;
};
export type RagAggregate = { valid: number; total: number; hit_rate: number | null; recall: number | null; mrr: number | null; median_ms: number | null };
export type RagSummary = { modes: Partial<Record<KnowledgeMode, RagAggregate>>; common_count: number; common: Partial<Record<KnowledgeMode, RagAggregate>> };

export const emptyRagCase = (): RagCase => ({ query: '', expected_document_ids: [] });
export const emptyRagSuite = (): RagSuiteDraft => ({ base_id: '', name: '', top_k: 5, modes: KNOWLEDGE_MODES.map(([mode]) => mode), cases: [emptyRagCase()] });
export const formatRagScore = (value: number | null, percentage = false) => value === null ? '—'
  : percentage ? `${Number((100 * value).toFixed(1))}%` : value.toFixed(3);

export function serializeRagSuite(suite: RagSuiteDraft): RagSuiteDraft {
  return { base_id: suite.base_id, name: suite.name.trim(), top_k: suite.top_k, modes: [...new Set(suite.modes)],
    cases: suite.cases.map((item) => ({ query: item.query.trim(), expected_document_ids: [...new Set(item.expected_document_ids)] })) };
}
