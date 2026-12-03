import type { Element, Root } from 'hast';
import { createChartBlockParser, type ChartBlock } from './chartBlocks';

declare module 'hast' {
  interface ElementData {
    chatChart?: ChartBlock;
  }
}

function readChartSource(pre: Element, markdown: string): string | undefined {
  const code = pre.children[0];
  if (code?.type !== 'element' || code.tagName !== 'code') return;
  const classes = code.properties.className;
  if (!Array.isArray(classes) || !classes.includes('language-echarts')) return;
  const { start, end } = pre.position ?? {};
  if (start?.offset === undefined || end?.offset === undefined) return;

  // CommonMark also emits a code node for a fence that is still streaming.
  const raw = markdown.slice(start.offset, end.offset);
  const opening = /^(`{3,}|~{3,})echarts[\t ]*(?:\r\n?|\n)/.exec(raw)?.[1];
  const closing = /(?:\r\n?|\n)[\t >]*(`{3,}|~{3,})[\t ]*$/.exec(raw)?.[1];
  if (!opening || !closing || opening[0] !== closing[0] || closing.length < opening.length) return;
  const body = code.children[0];
  const text = body?.type === 'text' ? body.value : '';
  // If the fence-like final line is still in the parsed body (e.g. over-indented), it did not close the block.
  if (end.line - start.line <= (text.match(/\r\n?|\n/g)?.length ?? 0)) return;
  return text;
}

export function rehypeChatCharts() {
  return (tree: Root, file: { toString(): string }) => {
    const parse = createChartBlockParser();
    // The Markdown parser excludes an initial BOM from node offsets.
    const input = file.toString();
    const markdown = input.charCodeAt(0) === 0xfeff ? input.slice(1) : input;
    function visit(parent: Root | Element) {
      for (const child of parent.children) {
        if (child.type !== 'element') continue;
        if (child.tagName === 'pre') {
          const source = readChartSource(child, markdown);
          const chart = source === undefined ? null : parse(source);
          if (chart) child.data = { ...child.data, chatChart: chart };
        } else {
          visit(child);
        }
      }
    }
    visit(tree);
  };
}
