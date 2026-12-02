import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { expect, test } from 'vitest';
import { MapViewport } from './MapViewport';
import { BlockReader } from './BlockReader';
import { LinkEditor } from './LinkEditor';
import { MapTransfer } from './MapTransfer';
import { ImportPanel } from './ImportPanel';
import type { BlockView, NodeSummary } from './api';

const node: NodeSummary = { id: 'block', parent_id: null, kind: 'block', label: '区域名', slot: 0, has_children: false, document_id: 'doc' };
const block: BlockView = { id: node.id, document_id: 'doc', version_id: 'version', body: '<b>原文</b>，原文', filename: 'manual.txt', locator: [{ line: 42 }], path: [node], links: [{ id: 'link', source_block_id: node.id, source_start: 10, source_end: 12, target_block_id: 'other', status: 'active' }] };
const noop = () => {};

test('map offers both neutral labelled regions and an equivalent list', () => {
  const html = renderToStaticMarkup(createElement(MapViewport, { layer: { path: [], children: [node] }, view: { x: 0, y: 0, scale: 1 }, onView: noop, onOpen: noop, onUp: noop }));
  expect(html).toContain('aria-label="地图区域"');
  expect(html).toContain('区域列表');
  expect(html.match(/区域名/g)?.length).toBeGreaterThanOrEqual(2);
});

test('reader escapes literal text and exposes the original location', () => {
  const html = renderToStaticMarkup(createElement(BlockReader, { mapId: 'map', block, onJump: noop, onSelect: noop }));
  expect(html).toContain('&lt;b&gt;原文&lt;/b&gt;');
  expect(html).toContain('第 42 行');
  expect(html).toContain('manual.txt');
});

test('link editing has a local search path independent of model consent', () => {
  const html = renderToStaticMarkup(createElement(LinkEditor, { mapId: 'map', source: { block, start: 3, end: 5 }, viewed: block, onView: noop, onClose: noop, onSaved: noop }));
  expect(html).toContain('本地搜索');
  expect(html).toContain('其他文档');
  expect(html).not.toContain('同意并发送');
});

test('import exposes the allowed extensions and transfer explains isolation', () => {
  expect(renderToStaticMarkup(createElement(ImportPanel, { mapId: 'map', models: [], focused: null, onChanged: noop }))).toContain('.md,.markdown,.txt,.docx,.pdf');
  expect(renderToStaticMarkup(createElement(MapTransfer, { onRestored: noop }))).toContain('新地图');
});
