import { useState } from 'react';
import { KNOWLEDGE_MODES, locatorLabel } from '../knowledgeSearch';
import type { KnowledgeTraceOutput as Output } from '../runTrace';

function modeLabel(mode: Output['effective_mode']) {
  return KNOWLEDGE_MODES.find(([key]) => key === mode)?.[1] ?? mode ?? '—';
}

export function KnowledgeTraceOutput({ output, statusLabel }: { output: Output; statusLabel: string }) {
  const [copyStatus, setCopyStatus] = useState('');
  const excerpts = output.excerpts ?? [];
  const passageCount = excerpts.reduce((total, source) => total + source.passages.length, 0);
  const json = JSON.stringify(output, null, 2);

  async function copyOutput() {
    try {
      await navigator.clipboard.writeText(json);
      setCopyStatus('已复制');
    } catch {
      setCopyStatus('无法复制，可展开原始 JSON 手动复制。');
    }
  }

  return <div className="knowledge-trace-output">
    <div className="knowledge-trace-meta">
      <span>{statusLabel}</span>
      {output.requested_mode && <span>请求：{modeLabel(output.requested_mode)}</span>}
      {output.effective_mode !== undefined && <span>实际：{modeLabel(output.effective_mode)}</span>}
      <span>{excerpts.length} 组来源 · {passageCount} 个片段</span>
    </div>
    {output.reason && <p className="knowledge-trace-note">{output.reason}</p>}
    {!excerpts.length && <p className="knowledge-trace-note">{output.status === 'empty' ? '未找到匹配片段。' : '本次未向模型返回正文片段。'}</p>}
    {excerpts.map(({ cite, file, locator, passages }) => <details className="knowledge-trace-source" key={cite}>
      <summary>
        <strong>{cite} {file}</strong>
        <span>{[locatorLabel(locator), `${passages.length} 个片段`].filter(Boolean).join(' · ')}</span>
      </summary>
      {passages.map((passage, index) => <div className="knowledge-trace-passage" key={index}>
        <strong>片段 {index + 1}</strong>
        <pre>{passage || '（空片段）'}</pre>
      </div>)}
    </details>)}
    <div className="knowledge-trace-actions">
      <button type="button" onClick={copyOutput}>复制完整输出</button>
      <span role="status">{copyStatus}</span>
    </div>
    <details className="knowledge-trace-raw">
      <summary>原始 JSON</summary>
      <pre>{json}</pre>
    </details>
  </div>;
}
