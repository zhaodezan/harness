import { api, ApiError } from '../api';

export type MapSummary = { id: string; name: string };
export type NodeSummary = {
  id: string; parent_id: string | null; kind: 'theme' | 'document' | 'section' | 'semantic' | 'block';
  label: string; slot: number; has_children: boolean; document_id: string | null;
};
export type Layer = { path: NodeSummary[]; children: NodeSummary[] };
export type Locator = Record<string, unknown> | Record<string, unknown>[];
export type Anchor = { document_id: string; version_id: string; locator: Locator; text?: string | null };
export type LinkPayload = {
  source_block_id: string; source_start: number; source_end: number; target_block_id: string;
  target_start?: number | null; target_end?: number | null;
};
export type StoredLink = LinkPayload & { id: string; status: 'active' | 'needs_repair'; anchor_json?: { source?: Anchor; target?: Anchor } };
export type BlockView = { id: string; document_id: string; version_id: string; body: string; filename: string; locator: Locator; path: NodeSummary[]; links: StoredLink[] };
export type JobStatus = 'awaiting_confirmation' | 'queued' | 'extracting' | 'chunking' | 'organizing' | 'ready' | 'published' | 'failed' | 'canceled';
export type JobView = { id: string; filename: string; document_id: string; version_id: string; status: JobStatus; error_code: string | null };
export type Theme = { kind: 'existing'; id: string } | { kind: 'new'; label: string } | { kind: 'unclassified' };
export type Draft = {
  sections: { key: string; parent_key: string | null; label: string; kind: string; ordinal: number }[];
  blocks: { label: string; section_key: string | null; start: number; end: number; locators: Locator; body: string }[];
  missing_pages: number; theme_suggestion: Theme | null;
};
export type ModelOption = { id: string; name: string; model: string };
export type Scope = 'all' | 'document' | 'other';
export type CandidateRequest = Omit<LinkPayload, 'target_block_id' | 'target_start' | 'target_end'> & { scope: Scope };
export type Candidate = { block_id: string; body: string; filename: string; path: NodeSummary[]; locator: Locator; reason?: string };
export type Consent = { token: string; service: string; model: string; scope: string };
export type RecommendationConsent = Consent & { selection?: { text: string; before: string; after: string }; items?: Candidate[] };

const root = '/knowledge-maps';
const part = encodeURIComponent;
export const mapPath = (id: string) => `${root}/${part(id)}`;
const versionPath = (map: string, doc: string, version: string) => `${mapPath(map)}/documents/${part(doc)}/versions/${part(version)}`;
const jobPath = (map: string, job: string) => `${mapPath(map)}/jobs/${part(job)}`;
const json = (method: string, body?: unknown): RequestInit => ({ method, body: body === undefined ? undefined : JSON.stringify(body) });
const fileForm = (file: File) => { const form = new FormData(); form.set('file', file); return form; };
export const originalUrl = (map: string, doc: string, version: string) => `/api${versionPath(map, doc, version)}/original`;
export const errorMessage = (error: unknown) => error instanceof ApiError ? error.message : '请求未完成，请检查连接后重试。';

export const mapsApi = {
  list: (signal?: AbortSignal) => api<MapSummary[]>(root, { signal }),
  create: (name: string) => api<MapSummary>(root, json('POST', { name })),
  models: (signal?: AbortSignal) => api<ModelOption[]>('/models', { signal }),
  layer: (map: string, parent: string | null, signal?: AbortSignal) => api<Layer>(`${mapPath(map)}/layer${parent ? `?parent_id=${part(parent)}` : ''}`, { signal }),
  block: (map: string, id: string, signal?: AbortSignal) => api<BlockView>(`${mapPath(map)}/blocks/${part(id)}`, { signal }),
  originalText: (map: string, doc: string, version: string, signal?: AbortSignal) => api<{ text: string }>(`${versionPath(map, doc, version)}/original-text`, { signal }),
  jobs: (map: string, signal?: AbortSignal) => api<JobView[]>(`${mapPath(map)}/jobs`, { signal }),
  upload(map: string, file: File, model: string, doc?: string) {
    const form = fileForm(file); form.set('model_id', model);
    return api<JobView>(`${mapPath(map)}/documents${doc ? `/${part(doc)}/versions` : ''}`, { method: 'POST', body: form });
  },
  consent: (map: string, job: string) => api<Consent>(`${jobPath(map, job)}/consent`),
  start: (map: string, job: string, token: string) => api<JobView>(`${jobPath(map, job)}/start`, json('POST', { token })),
  cancel: (map: string, job: string) => api<unknown>(jobPath(map, job), json('DELETE')),
  retry: (map: string, job: string) => api<JobView>(`${jobPath(map, job)}/retry`, json('POST')),
  draft: (map: string, job: string) => api<Draft>(`${jobPath(map, job)}/draft`),
  publish: (map: string, job: string, theme: Theme, label?: string) => api<unknown>(`${jobPath(map, job)}/publish`, json('POST', { theme, label })),
  addTheme: (map: string, label: string, parent_id: string | null) => api<unknown>(`${mapPath(map)}/themes`, json('POST', { label, parent_id })),
  editTheme: (map: string, id: string, patch: { label?: string; parent_id?: string | null }) => api<unknown>(`${mapPath(map)}/themes/${part(id)}`, json('PATCH', patch)),
  deleteTheme: (map: string, id: string) => api<unknown>(`${mapPath(map)}/themes/${part(id)}`, json('DELETE')),
  editDocument: (map: string, id: string, patch: { label?: string; theme_id?: string }) => api<unknown>(`${mapPath(map)}/documents/${part(id)}`, json('PATCH', patch)),
  links: (map: string, signal?: AbortSignal) => api<StoredLink[]>(`${mapPath(map)}/links`, { signal }),
  candidates: (map: string, payload: CandidateRequest & { query?: string; browse?: boolean }) => api<{ items: Candidate[] }>(`${mapPath(map)}/link-candidates`, json('POST', payload)),
  recommendationConsent: (map: string, payload: CandidateRequest & { model_id: string }) => api<RecommendationConsent>(`${mapPath(map)}/link-recommendations/consent`, json('POST', payload)),
  recommend: (map: string, token: string) => api<{ items: Candidate[] }>(`${mapPath(map)}/link-recommendations`, json('POST', { token })),
  saveLink: (map: string, data: LinkPayload, linkId?: string) => api<StoredLink>(`${mapPath(map)}/links${linkId ? `/${part(linkId)}` : ''}`, json(linkId ? 'PATCH' : 'POST', data)),
  deleteLink: (map: string, id: string) => api<unknown>(`${mapPath(map)}/links/${part(id)}`, json('DELETE')),
  restore: (file: File) => api<MapSummary>(`${root}/restore`, { method: 'POST', body: fileForm(file) }),
  async backup(map: string) {
    const response = await fetch(`/api${mapPath(map)}/backup`);
    if (!response.ok) {
      const data = await response.json().catch(() => null);
      throw new ApiError(typeof data?.detail === 'string' ? data.detail : '无法导出地图备份。', response.status, response.headers.get('X-Harness-Error'));
    }
    return response.blob();
  },
};

export const kindLabels: Record<NodeSummary['kind'], string> = { theme: '主题', document: '文档', section: '章节', semantic: '语义子区', block: '原文块' };
export const pathLabel = (path: NodeSummary[]) => path.map(node => node.label).join(' / ');
export function locatorLines(locator?: Locator): string[] {
  if (!locator) return [];
  const labels = Array.isArray(locator) ? locator.flatMap(locatorLines) : [
    ...(['locators', 'locations', 'spans'] as const).flatMap(key => Array.isArray(locator[key]) ? locatorLines(locator[key] as Record<string, unknown>[]) : []),
    ...(typeof locator.line === 'number' ? [`第 ${locator.line}${typeof locator.line_end === 'number' && locator.line_end > locator.line ? `–${locator.line_end}` : ''} 行`] : []),
    ...(typeof locator.page === 'number' ? [`第 ${locator.page} 页`] : []),
    ...(typeof locator.paragraph === 'number' ? [`第 ${locator.paragraph} 段`] : []),
    ...(typeof locator.table === 'number' ? [`表格 ${locator.table}${typeof locator.row === 'number' ? ` · 第 ${locator.row} 行` : ''}`] : []),
  ];
  return [...new Set(labels)];
}
