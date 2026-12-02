import { test } from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('completed tool rows disclose only their own previews, using plain text', async () => {
  const vite = await createServer({
    root: fileURLToPath(new URL('../', import.meta.url)),
    configFile: false, esbuild: { jsx: 'automatic' }, optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, ws: false }, appType: 'custom',
  });
  try {
    const { RunTracePanel } = await vite.ssrLoadModule('/src/components/RunTracePanel.tsx');
    const tool = { event_type: 'tool_completed', status: 'completed', summary: '工具完成' };
    const preview = (text, truncated = false) => ({ text, truncated });
    const html = renderToStaticMarkup(createElement(RunTracePanel, { events: [
      tool,
      { ...tool, id: 1, tool_details: { tool_name: 'example', input: preview('{}'), output: preview('<sample>', true) } },
      { ...tool, id: 2, status: 'failed', tool_details: { tool_name: 'example', input: preview('{}'), error: preview('something failed') } },
    ] }));
    assert.equal(html.match(/<details\b/g)?.length, 3); // Outer panel and two rows, not the history-only row.
    assert.doesNotMatch(html, /<details[^>]*\sopen\b/);
    for (const text of ['工具名', 'example', '输入', '输出', '&lt;sample&gt;', '已截断', '错误', 'something failed']) {
      assert.ok(html.includes(text), `Missing ${text}`);
    }
    assert.ok(!html.includes('<sample>'));
  } finally { await vite.close(); }
});

test('knowledge traces group all model evidence by source and keep raw output optional', async () => {
  const vite = await createServer({
    root: fileURLToPath(new URL('../', import.meta.url)),
    configFile: false, esbuild: { jsx: 'automatic' }, optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, ws: false }, appType: 'custom',
  });
  try {
    const { RunTracePanel } = await vite.ssrLoadModule('/src/components/RunTracePanel.tsx');
    const event = { event_type: 'knowledge_retrieval', status: 'degraded', summary: '知识库检索' };
    const base = { tool_name: 'search_knowledge_base', input: { text: '{"query":"needle"}', truncated: false } };
    const output = { reference_only: true, status: 'degraded', requested_mode: 'hybrid', effective_mode: 'lexical',
      reason: '向量索引尚未就绪', excerpts: [
        { cite: '[1]', file: '指南.pdf', locator: { page: 2, page_end: 3 },
          passages: ['<script>not markup</script>', 'a'.repeat(4500) + '第一组末尾'] },
        { cite: '[2]', file: '目录.json', locator: { json_path: '$.items[2]' }, passages: ['第二组原文'] },
      ] };
    const html = renderToStaticMarkup(createElement(RunTracePanel, { events: [
      { ...event, tool_details: { ...base, knowledge_output: output, output: { text: 'legacy preview', truncated: false } } },
      { ...event, status: 'empty', tool_details: { ...base, knowledge_output: {
        status: 'empty', requested_mode: 'lexical', effective_mode: 'lexical', reason: null, excerpts: [],
      } } },
      { ...event, tool_details: { ...base, output: { text: '旧事件概要', truncated: false } } },
    ] }));
    assert.doesNotMatch(html, /<details[^>]*\sopen\b|<script>|legacy preview/);
    for (const text of ['混合检索', '仅全文检索', '向量索引尚未就绪', '2 组来源', '3 个片段', '指南.pdf',
                        '第 2–3 页', '$.items[2]', '&lt;script&gt;not markup&lt;/script&gt;', '第一组末尾',
                        '第二组原文', '原始 JSON', '复制完整输出', '未找到匹配片段', '旧事件概要']) {
      assert.ok(html.includes(text), `Missing ${text}`);
    }
    assert.ok(html.indexOf('指南.pdf') < html.indexOf('目录.json'));
  } finally { await vite.close(); }
});
