# Chat Markdown Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkboxes for tracking.

**Goal:** Render Markdown in both chat screens without changing the message format or breaking drawer links and charts.

**Architecture:** Parse the entire message once with `react-markdown`; map link and table elements to the chat UI and annotate eligible Markdown code nodes with the existing validated chart data. Keep the renderer shared and the chart safety limits per message.

**Tech Stack:** React, TypeScript, Vite, Vitest, `react-markdown`, `remark-gfm`.

---

### Task 1: Shared render pipeline

- [x] In `frontend/src/ChartMessageContent.test.tsx`, render `MessageContent` via `renderToStaticMarkup` and assert that `## 标题\n\n**粗体**` produces an `h2` and a `strong` element; add cases for lists/quotes, fenced code, GFM tables, link destinations, disabled HTML/images, and valid/invalid/partial chart fences.
- [x] Run `npm exec --prefix frontend -- vitest run frontend/src/ChartMessageContent.test.tsx` (or run `npm exec -- vitest run src/ChartMessageContent.test.tsx` in `frontend`). Verify markup assertions fail under the plain-text renderer.
- [x] In `frontend`, run `npm install react-markdown@10 remark-gfm@4 remark-breaks@4` and `npm install -D @types/hast@3`. In `frontend/src/ChartMessageContent.tsx`, render `<ReactMarkdown skipHtml remarkPlugins={[remarkGfm, remarkBreaks]} rehypePlugins={[rehypeChatCharts]} components={markdownComponents}>{content}</ReactMarkdown>` within a `chat-markdown` container. Use a context for the two optional drawer callbacks so Markdown component types remain stable as the content updates. Use custom `a`, `img`, `table`, and `pre` renderers: resolve links before emitting an anchor or workspace button, replace images with alt text, wrap wide tables, and render valid chart nodes using `ChartView`.
- [x] In `frontend/src/chatLinks.ts`, replace the previous markup scanner with `resolveChatLink(href)`. Allow only HTTP(S) URLs and safe relative paths; decode the latter once before rejecting absolute paths, traversal, control characters, and URI schemes. Update `frontend/src/chatLinks.test.ts` to assert these cases.
- [x] In `frontend/src/chartBlocks.ts`, preserve validation and expose `createChartBlockParser()` to apply the existing maximum count and byte budgets in document order. In `frontend/src/chatMarkdownCharts.ts`, traverse parsed element nodes, use the range and code text of each `pre > code.language-echarts` to require a closing fence, and attach the result from the budgeted parser to the `pre` node's `data.chatChart`. Adapt `frontend/src/chartBlocks.test.ts` to exercise the parser's JSON validation and budgets directly.
- [x] Register the render test in `frontend/package.json` and add isolated heading/list/blockquote/table/code styles in `frontend/src/chatMarkdown.css`. Table wrappers and code blocks scroll horizontally without widening the chat.

### Task 2: Verify and restart

- [x] Run `npm --prefix frontend test` and `npm --prefix frontend run build`; expect all tests and production build to succeed. Run `git diff --check`.
- [x] Restart the identified project processes (`python run.py --no-browser` and `npm run dev -- --strictPort` in `frontend`). Check `/` and `/api/health` on port 5173 and `/api/health` on port 8765. Browser-smoke the message view with Markdown and a chart without making a real model request.

All work stays on the current `main` branch; no commit or push is requested.
