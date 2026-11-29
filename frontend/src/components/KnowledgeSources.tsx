import type { KnowledgeCitation } from '../knowledgeSearch';
import { locatorLabel, sourceHref } from '../knowledgeSearch';

export function KnowledgeSources({ sources }: { sources?: KnowledgeCitation[] }) {
  if (!sources?.length) return null;
  return <details className="knowledge-sources"><summary>参考来源（{sources.length}）</summary><ul>
    {sources.map((source) => {
      const link = sourceHref(source.url, source.locator);
      const label = `[${source.number}] ${source.filename}${locatorLabel(source.locator) ? ` · ${locatorLabel(source.locator)}` : ''}`;
      return <li key={source.number}>{link
        ? <a href={link} target="_blank" rel="noopener noreferrer">{label}</a>
        : <span>{label} · 原件不可打开</span>}</li>;
    })}
  </ul></details>;
}
