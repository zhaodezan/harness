import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { MessageContent } from './ChartMessageContent';

const chartJson = '{"title":{"text":"测试图表"},"series":[{"type":"bar","data":[1]}]}';
const chartFence = `\`\`\`echarts\n${chartJson}\n\`\`\``;
const render = (content: string, onWorkspaceFile?: (path: string) => void) =>
  renderToStaticMarkup(<MessageContent content={content} onWorkspaceFile={onWorkspaceFile}/>);

describe('chat Markdown', () => {
  it('renders headings, emphasis, lists, quotes, and code spans', () => {
    const html = render('## 标题\n\n**粗体** *斜体* `代码`\n\n- 第一项\n- 第二项\n\n> 引用');
    expect(html).toContain('<h2>标题</h2>');
    expect(html).toContain('<strong>粗体</strong> <em>斜体</em> <code>代码</code>');
    expect(html).toMatch(/<ul>\s*<li>第一项<\/li>\s*<li>第二项<\/li>/);
    expect(html).toMatch(/<blockquote>\s*<p>引用<\/p>/);
  });

  it('retains plain line breaks', () => {
    expect(render('第一行\n第二行')).toMatch(/第一行<br\/>\s*第二行/);
  });

  it('renders GFM tables in a scroll container', () => {
    const html = render('| 列名 | 数量 |\n| --- | ---: |\n| A | 1 |');
    expect(html).toContain('<div class="chat-markdown-table"><table>');
    expect(html).toContain('<th>列名</th>');
    expect(html).toContain('<td style="text-align:right">1</td>');
  });

  it('keeps web links and uses file buttons only when workspace previews are available', () => {
    const content = '[**报告**](reports/my%20report.md) [网站](https://example.com/path_(1)) https://example.org';
    const html = render(content, () => {});
    expect(html).toContain('<button class="chat-workspace-link" type="button"><strong>报告</strong></button>');
    expect(html).toContain('href="https://example.com/path_(1)"');
    expect(html).toContain('href="https://example.org"');
    expect(render(content)).not.toContain('<button');
  });

  it('autolinks bare IPv6 URLs in prose without touching inline code', () => {
    const html = render('查看 http://[::1]:8000/docs, 不转换 `http://[::1]:8000/code`。');
    expect(html).toContain('href="http://[::1]:8000/docs"');
    expect(html).toContain('<code>http://[::1]:8000/code</code>');
    expect(html).not.toContain('href="http://[::1]:8000/code"');
  });

  it('does not render unsafe links, raw HTML, or Markdown images as active elements', () => {
    const html = render('[不安全](file:///not-a-workspace) [越界](%2e%2e/report.md) [相对网址](//example.com)\n\n<img src="https://example.com/raw.png">\n\n![替代文字](https://example.com/remote.png)', () => {});
    expect(html).not.toMatch(/<a\b|<button\b|<img\b|<link\b|remote\.png/);
    expect(html).toContain('不安全');
    expect(html).toContain('替代文字');
  });

  it('never activates links or an echarts example inside a normal code block', () => {
    const html = render(`\`\`\`\`markdown\n[报告](reports/result.md) https://example.org\n${chartFence}\n\`\`\`\``);
    expect(html).toContain('<pre><code class="language-markdown">');
    expect(html).toContain('[报告](reports/result.md) https://example.org');
    expect(html).not.toMatch(/<a\b|<button\b|<figure\b|role="alert"/);
  });

  it('renders a chart between Markdown paragraphs', () => {
    const html = render(`**开头**\n\n${chartFence}\n\n尾部`);
    expect(html).toMatch(/<p><strong>开头<\/strong><\/p>\s*<figure class="chat-chart"/);
    expect(html).toContain('<figcaption>测试图表</figcaption>');
    expect(html).toContain('<p>尾部</p>');
  });

  it('renders a chart when the message starts with a byte order mark', () => {
    expect(render(String.fromCharCode(0xfeff) + chartFence)).toContain('<figcaption>测试图表</figcaption>');
  });

  it('shows the chart error only once the fence is fully closed', () => {
    const partial = '```echarts\n{\n    ```';
    const html = render(partial);
    expect(html).toContain('<pre><code class="language-echarts">');
    expect(html).not.toContain('role="alert"');
    expect(render(`${partial}\n\`\`\``)).toContain('图表配置不是有效的 JSON。');
  });

  it('keeps charts beyond the message budget as ordinary code', () => {
    const html = render(Array.from({ length: 21 }, () => chartFence).join('\n\n'));
    expect(html.match(/<figure\b/g)).toHaveLength(20);
    expect(html.match(/<pre><code class="language-echarts">/g)).toHaveLength(1);
  });
});
