import { expect, test } from 'vitest';
import { KNOWLEDGE_MODES, knowledgeRequest, sourceHref } from './knowledgeSearch';

test('the three modes have distinct request values', () => {
  expect(KNOWLEDGE_MODES.map(([value]) => value)).toEqual(['lexical', 'semantic', 'hybrid']);
  expect(knowledgeRequest('', 'semantic')).toEqual({});
  expect(knowledgeRequest('docs', 'lexical')).toEqual({ knowledge_base_id: 'docs', knowledge_search_mode: 'lexical' });
});

test('PDF sources jump to the page without allowing links from imported metadata', () => {
  expect(sourceHref('/api/sessions/a/messages/b/sources/2', { page: 7 })).toBe('/api/sessions/a/messages/b/sources/2#page=7');
  expect(sourceHref('//example.test/sources/2', { page: 7 })).toBeUndefined();
  expect(sourceHref(null, { page: 7 })).toBeUndefined();
});
