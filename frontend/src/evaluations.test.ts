import { describe, expect, it } from 'vitest';
import { emptyCase, evaluationDimensionRows, reportProgress, serializeDimension, serializeSuite, trendLabel } from './evaluations';
import { emptyRagSuite, formatRagScore, serializeRagSuite } from './ragEvaluation';

describe('evaluation dimension catalog', () => {
  const draft = { name: ' 准确性 ', scenario_type: ' 产品问答 ', description: ' 衡量正确性 ', prompt: '5 分：正确\n  附依据\n3 分：部分正确\n' };

  it('renumbers the filtered rows without reordering them', () => {
    const one = { ...draft, id: 'one', scenario_type: '产品问答' };
    const two = { ...draft, id: 'two', scenario_type: '售后' };
    const three = { ...one, id: 'three' };
    expect(evaluationDimensionRows([one, two, three], '产品问答')).toEqual([
      { number: 1, dimension: one }, { number: 2, dimension: three },
    ]);
  });

  it('trims metadata, omits the ID, and preserves rubric whitespace', () => {
    const dimension = { ...draft, id: 'one' };
    expect(serializeDimension(dimension)).toEqual({
      name: '准确性', scenario_type: '产品问答', description: '衡量正确性', prompt: draft.prompt,
    });
  });
});

const testCase = { ...emptyCase(), name: 'Case', prompt: ' question ', checks: [{ kind: 'answer_contains' as const, value: ' answer ' }] };

describe('workspace evaluations', () => {
  it('serializes only an explicit library selection and preserves the retrieval mode', () => {
    const draft = { agent_id: 'a', name: ' Suite ', cases: [testCase, { ...testCase, knowledge_base_id: 'kb', knowledge_search_mode: 'semantic' as const }] };
    const { cases, name } = serializeSuite(draft);
    expect(name).toBe('Suite');
    expect(cases[0]).not.toHaveProperty('knowledge_base_id');
    expect(cases[0].checks).toEqual([{ kind: 'answer_contains', value: 'answer' }]);
    expect(cases[1]).toMatchObject({ knowledge_base_id: 'kb', knowledge_search_mode: 'semantic' });
  });

  it('does not treat a cancelled run as done or a recurring failure as new', () => {
    expect(reportProgress('cancelled', 2, 6)).toBe('已取消 · 2 / 6 项');
    expect(trendLabel('persistent_failure')).toBe('持续失败');
    expect(trendLabel('fixed')).toBe('已修复');
  });

  it('keeps the selected modes, cutoff and documents, without duplicate labels', () => {
    const suite = emptyRagSuite();
    const payload = serializeRagSuite({ ...suite, name: ' Benchmark ', base_id: 'kb', top_k: 2,
      modes: ['lexical', 'hybrid'], cases: [{ query: ' query ', expected_document_ids: ['a', 'a', 'b'] }] });
    expect(payload).toEqual({ name: 'Benchmark', base_id: 'kb', top_k: 2, modes: ['lexical', 'hybrid'],
      cases: [{ query: 'query', expected_document_ids: ['a', 'b'] }] });
    expect(formatRagScore(0, true)).toBe('0%');
    expect(formatRagScore(null, true)).toBe('—');
  });
});
