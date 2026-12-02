export type IndexProgress =
  | { stage: 'queued' | 'parsing' | 'vector_queued' | 'publishing' }
  | { stage: 'vectorizing'; completed_chunks: number; total_chunks: number };

type ImportDocument = { id: string; search_status: string; index_progress?: IndexProgress | null };

export function indexProgressLabel(progress: IndexProgress): string {
  switch (progress.stage) {
    case 'queued': return '排队中';
    case 'parsing': return '正在解析并分块';
    case 'vector_queued': return '等待生成向量 · 已可用关键词搜索';
    case 'publishing': return '等待发布向量索引 · 已可用关键词搜索';
    case 'vectorizing': return `正在生成向量 ${progress.completed_chunks} / ${progress.total_chunks} 块 · 已可用关键词搜索`;
  }
}

export function summarizeKnowledgeImport(ids: readonly string[], documents: readonly ImportDocument[]) {
  const imported = new Set(ids);
  const summary = { total: imported.size, processed: 0, searchable: 0, lexical_only: 0, no_text: 0, failed: 0 };
  for (const { id, search_status, index_progress } of documents) {
    if (index_progress || !imported.delete(id)) continue;
    switch (search_status) {
      case 'searchable':
      case 'lexical_only':
      case 'no_text':
      case 'failed':
        summary[search_status]++;
        summary.processed++;
        break;
    }
  }
  return summary;
}
