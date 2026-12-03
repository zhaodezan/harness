import type { Element, ElementContent, Root } from 'hast';

type ChatLink = { type: 'workspace-file'; path: string } | { type: 'web'; href: string };

const URI_SCHEME = /^[A-Za-z][A-Za-z\d+.-]*:/;
const BARE_IPV6_URL = /(?<![\w@])https?:\/\/\[[\da-f:.]+\][^\s<>"'`]*/gi;

export function normalizeWorkspaceLinkPath(path: string): string | null {
  if (!path || /[\u0000-\u001f\u007f]/.test(path)) return null;
  const normalized = path.replaceAll('\\', '/');
  if (/^[/#?]/.test(normalized) || URI_SCHEME.test(normalized.trimStart())) return null;
  const parts = normalized.split('/');
  if (parts.some((part) => !part || part === '.' || part === '..')) return null;
  return normalized;
}

export function resolveChatLink(href: string | undefined): ChatLink | null {
  if (!href) return null;
  if (/^https?:\/\//i.test(href)) {
    try {
      const url = new URL(href);
      return url.hostname ? { type: 'web', href } : null;
    } catch {
      return null;
    }
  }
  try {
    const path = normalizeWorkspaceLinkPath(decodeURIComponent(href));
    return path ? { type: 'workspace-file', path } : null;
  } catch {
    return null;
  }
}

// GFM does not autolink bracketed IPv6 hosts. Only fill that gap in prose.
export function rehypeIpv6Links() {
  return (tree: Root) => {
    function visit(parent: Root | Element) {
      const children = parent.children;
      for (let index = 0; index < children.length; index += 1) {
        const child = children[index];
        if (child.type === 'element' && !['a', 'code', 'pre'].includes(child.tagName)) visit(child);
        if (child.type !== 'text' || !child.value.includes('://[')) continue;
        const parts: ElementContent[] = [];
        let cursor = 0;
        for (const match of child.value.matchAll(BARE_IPV6_URL)) {
          const href = match[0].replace(/[.,!?;:。！，；？]+$/, '');
          if (resolveChatLink(href)?.type !== 'web') continue;
          if (match.index > cursor) parts.push({ type: 'text', value: child.value.slice(cursor, match.index) });
          parts.push({ type: 'element', tagName: 'a', properties: { href }, children: [{ type: 'text', value: href }] });
          cursor = match.index + href.length;
        }
        if (!parts.length) continue;
        if (cursor < child.value.length) parts.push({ type: 'text', value: child.value.slice(cursor) });
        children.splice(index, 1, ...parts);
        index += parts.length - 1;
      }
    }
    visit(tree);
  };
}
