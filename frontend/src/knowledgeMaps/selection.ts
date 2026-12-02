import type { TextRange } from './navigation';

export const codePointOffset = (text: string, utf16Offset: number) => Array.from(text.slice(0, utf16Offset)).length;
export const codePointSlice = (text: string, start: number, end: number) => Array.from(text).slice(start, end).join('');

export function rangeFromOffsets(text: string, a: number, b: number): TextRange | null {
  const valid = (n: number) => Number.isInteger(n) && n >= 0 && n <= text.length &&
    !(text.charCodeAt(n - 1) >= 0xd800 && text.charCodeAt(n - 1) <= 0xdbff && text.charCodeAt(n) >= 0xdc00 && text.charCodeAt(n) <= 0xdfff);
  if (a === b || !valid(a) || !valid(b)) return null;
  return { start: codePointOffset(text, Math.min(a, b)), end: codePointOffset(text, Math.max(a, b)) };
}

export function selectedRange(element: HTMLElement, text: string): TextRange | null {
  const selection = element.ownerDocument.getSelection();
  if (!selection || selection.isCollapsed || selection.rangeCount !== 1) return null;
  const range = selection.getRangeAt(0);
  if (!element.contains(range.startContainer) || !element.contains(range.endContainer)) return null;
  const offset = (node: Node, index: number) => {
    const prefix = element.ownerDocument.createRange();
    prefix.selectNodeContents(element);
    prefix.setEnd(node, index);
    return prefix.toString().length;
  };
  return rangeFromOffsets(text, offset(range.startContainer, range.startOffset), offset(range.endContainer, range.endOffset));
}

export function linkSegments<T extends { source_start: number; source_end: number }>(text: string, links: T[]) {
  const points = Array.from(text);
  const segments: (TextRange & { text: string; link?: T })[] = [];
  let cursor = 0;
  const part = (start: number, end: number) => ({ start, end, text: points.slice(start, end).join('') });
  for (const link of [...links].sort((a, b) => a.source_start - b.source_start)) {
    const { source_start: start, source_end: end } = link;
    if (start < cursor || end <= start || end > points.length || !Number.isInteger(start) || !Number.isInteger(end)) continue;
    if (start > cursor) segments.push(part(cursor, start));
    segments.push({ ...part(start, end), link });
    cursor = end;
  }
  if (cursor < points.length) segments.push(part(cursor, points.length));
  return segments;
}
