export type View = { x: number; y: number; scale: number };
export type TextRange = { start: number; end: number };
export type ReaderLocation = { nodeId: string | null; blockId: string; view: View; scrollTop: number; highlight?: TextRange };
export const initialView: View = { x: 16, y: 16, scale: 1 };

export const cellForSlot = (slot: number) => ({ x: (slot % 4) * 240, y: Math.floor(slot / 4) * 160 });
export function zoomAt(v: View, p: { x: number; y: number }, scale: number): View {
  const bounded = Math.max(0.5, Math.min(3, scale));
  const factor = bounded / v.scale;
  return { x: p.x - (p.x - v.x) * factor, y: p.y - (p.y - v.y) * factor, scale: bounded };
}

export const parentOfBlock = (path: readonly { id: string }[]) => path.at(-2)?.id ?? null;
export const pushReaderLocation = (stack: ReaderLocation[], location: ReaderLocation) => [
  ...stack, { ...location, view: { ...location.view }, highlight: location.highlight && { ...location.highlight } },
];
export const returnToSource = (stack: ReaderLocation[]) => ({ location: stack.at(-1), remaining: stack.slice(0, -1) });

export function latestRequest() {
  let active: AbortController | undefined;
  return {
    start() {
      active?.abort();
      const controller = new AbortController();
      active = controller;
      return { signal: controller.signal, current: () => active === controller && !controller.signal.aborted };
    },
    cancel() { active?.abort(); active = undefined; },
  };
}
