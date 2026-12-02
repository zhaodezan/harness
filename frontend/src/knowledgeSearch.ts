export const KNOWLEDGE_MODES = [
  ['lexical', '仅全文检索'], ['semantic', '仅语义检索'], ['hybrid', '混合检索'],
] as const;
export type KnowledgeMode = typeof KNOWLEDGE_MODES[number][0];
export type KnowledgeChoice = { id: string; name: string; search_modes?: KnowledgeMode[]; vector_mode?: 'off' | 'local' | 'remote'; remote_embedding?: boolean | { authorized: boolean } | null };
export const availableKnowledgeMode = (choice: KnowledgeChoice | undefined, mode: KnowledgeMode): KnowledgeMode =>
  choice?.search_modes?.includes(mode) === false ? 'lexical' : mode;
export type KnowledgeSelection = { id: string; mode: KnowledgeMode };
export type SourceLocator = { page?: number; page_end?: number; line?: number; line_end?: number; heading?: string; paragraph?: number; paragraph_end?: number; table?: number; row?: number; row_end?: number; json_path?: string; json_path_end?: string };
export type KnowledgeSource = { base_id: string; document_id: string; document_revision: number; filename: string; locator: SourceLocator; original_available: boolean };
export type KnowledgeCitation = KnowledgeSource & { number: number; url?: string | null };
export const EMPTY_KNOWLEDGE: KnowledgeSelection = { id: '', mode: 'hybrid' };

export function knowledgeRequest(id: string, mode: KnowledgeMode) {
  return id ? { knowledge_base_id: id, knowledge_search_mode: mode } : {};
}

export function sourceHref(url: string | null | undefined, locator: SourceLocator) {
  if (!url || !/^\/api\/(?:sessions|agents|knowledge-bases)\/[\w/-]+$/.test(url)) return undefined;
  return locator.page && Number.isInteger(locator.page) && locator.page > 0 ? `${url}#page=${locator.page}` : url;
}

function range(start: number, end?: number) { return end && end !== start ? `${start}–${end}` : String(start); }
export function locatorLabel(locator: SourceLocator) {
  if (locator.page) return `第 ${range(locator.page, locator.page_end)} 页`;
  if (locator.line) return `第 ${range(locator.line, locator.line_end)} 行`;
  const location = locator.table ? `表 ${locator.table}${locator.row ? ` · 行 ${range(locator.row, locator.row_end)}` : ''}`
    : locator.paragraph ? `段落 ${range(locator.paragraph, locator.paragraph_end)}` : locator.json_path ?? '';
  return [locator.heading, location].filter(Boolean).join(' · ');
}
