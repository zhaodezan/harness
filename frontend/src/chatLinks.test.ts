import { describe, expect, it } from 'vitest';
import { normalizeWorkspaceLinkPath, resolveChatLink } from './chatLinks';

describe('normalizeWorkspaceLinkPath', () => {
  it('normalizes safe relative separators', () => {
    expect(normalizeWorkspaceLinkPath('docs\\report.md')).toBe('docs/report.md');
    expect(normalizeWorkspaceLinkPath('README.md')).toBe('README.md');
  });

  it('rejects empty, escaping, absolute, and device paths', () => {
    for (const value of ['', '.', './README.md', '../secret', 'docs/../../secret', '/secret', 'C:/secret', '\\server\\share', 'a\u0000b']) {
      expect(normalizeWorkspaceLinkPath(value)).toBeNull();
    }
  });
});

describe('resolveChatLink', () => {
  it('resolves relative workspace paths and HTTP(S) URLs', () => {
    expect(resolveChatLink('reports/my%20report.md')).toEqual({ type: 'workspace-file', path: 'reports/my report.md' });
    expect(resolveChatLink('https://example.com/a?q=(1)')).toEqual({ type: 'web', href: 'https://example.com/a?q=(1)' });
  });

  it('rejects unsafe protocols and encoded paths that would be invalid after decoding', () => {
    for (const href of ['file:///C:/secret', 'javascript:example', 'data:text/plain,x', 'mailto:example@example.org', '//example.org', '%2e%2e/report.md', 'docs%2f..%2fsecret', '%2fsecret', '%5csecret', '%00', '%9', '#section']) {
      expect(resolveChatLink(href), href).toBeNull();
    }
  });
});
