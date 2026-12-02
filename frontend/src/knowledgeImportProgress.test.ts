import { expect, test } from 'vitest';
import { indexProgressLabel, summarizeKnowledgeImport } from './knowledgeImportProgress';

test('shows stages without guessing percentages and uses stored vector counts', () => {
  expect(indexProgressLabel({ stage: 'queued' })).toBe('排队中');
  expect(indexProgressLabel({ stage: 'parsing' })).toBe('正在解析并分块');
  expect(indexProgressLabel({ stage: 'vector_queued' })).toBe('等待生成向量 · 已可用关键词搜索');
  expect(indexProgressLabel({ stage: 'publishing' })).toBe('等待发布向量索引 · 已可用关键词搜索');
  expect(indexProgressLabel({ stage: 'vectorizing', completed_chunks: 16, total_chunks: 63 }))
    .toBe('正在生成向量 16 / 63 块 · 已可用关键词搜索');
});

test('counts only terminal outcomes from the latest upload', () => {
  expect(summarizeKnowledgeImport(
    ['searchable', 'lexical', 'empty', 'broken', 'vectorizing', 'legacy', 'notFetched'],
    [
      { id: 'searchable', search_status: 'searchable' },
      { id: 'lexical', search_status: 'lexical_only' },
      { id: 'empty', search_status: 'no_text' },
      { id: 'broken', search_status: 'failed' },
      { id: 'vectorizing', search_status: 'lexical_only', index_progress: { stage: 'vector_queued' } },
      { id: 'legacy', search_status: 'indexing' },
      { id: 'unrelated', search_status: 'searchable' },
    ],
  )).toEqual({ total: 7, processed: 4, searchable: 1, lexical_only: 1, no_text: 1, failed: 1 });
});
