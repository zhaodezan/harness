import { expect, test } from 'vitest';
import { cellForSlot, latestRequest, parentOfBlock, pushReaderLocation, returnToSource, zoomAt } from './navigation';

test('appending regions leaves earlier slots unchanged', () => {
  expect([0, 1, 8].map(cellForSlot)).toEqual([{ x: 0, y: 0 }, { x: 240, y: 0 }, { x: 0, y: 320 }]);
});

test('zoom holds the pointer pivot fixed', () => {
  expect(zoomAt({ x: 0, y: 0, scale: 1 }, { x: 40, y: 20 }, 2))
    .toEqual({ x: -40, y: -20, scale: 2 });
});

test('deep block paths resolve the immediate parent, not a fixed depth', () => {
  expect(parentOfBlock(['theme', 'document', 'section', 'semantic', 'block'].map(id => ({ id })))).toBe('semantic');
  expect(parentOfBlock([{ id: 'block' }])).toBeNull();
});

test('starting a new layer request invalidates and aborts the old request', () => {
  const slot = latestRequest();
  const old = slot.start();
  const current = slot.start();
  expect(old.signal.aborted).toBe(true);
  expect(old.current()).toBe(false);
  expect(current.current()).toBe(true);
  slot.cancel();
  expect(current.current()).toBe(false);
});

test('two jumps restore each exact source location in reverse order', () => {
  const a = { nodeId: 'deep-a', blockId: 'a', view: { x: 12, y: -22, scale: 2 }, scrollTop: 123 };
  const b = { nodeId: 'deep-b', blockId: 'b', view: { x: -40, y: 11, scale: 1 }, scrollTop: 30, highlight: { start: 2, end: 4 } };
  const first = pushReaderLocation([], a);
  const both = pushReaderLocation(first, b);
  a.view.x = 0;
  const back = returnToSource(both);
  expect(back.location).toEqual(b);
  expect(returnToSource(back.remaining)).toEqual({ location: { ...a, view: { ...a.view, x: 12 } }, remaining: [] });
});
