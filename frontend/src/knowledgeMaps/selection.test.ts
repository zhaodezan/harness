import { expect, test } from 'vitest';
import { codePointOffset, codePointSlice, linkSegments, rangeFromOffsets } from './selection';

test('maps UTF-16 offsets without splitting an emoji', () => {
  expect(codePointOffset('🧭仲裁条件', 2)).toBe(1);
  expect(codePointOffset('🧭仲裁条件', 4)).toBe(3);
  expect(rangeFromOffsets('🧭仲裁条件', 1, 4)).toBeNull();
  expect(rangeFromOffsets('🧭仲裁条件', 4, 0)).toEqual({ start: 0, end: 3 });
});

test('only the selected repeat is linked and surrounding whitespace remains literal', () => {
  const text = '🧭条件，条件\n';
  const link = { source_start: 4, source_end: 6, id: 'second' };
  expect(linkSegments(text, [link])).toEqual([
    { start: 0, end: 4, text: '🧭条件，' },
    { start: 4, end: 6, text: '条件', link },
    { start: 6, end: 7, text: '\n' },
  ]);
  expect(codePointSlice(text, 4, 6)).toBe('条件');
});
