import { createContext, memo, useContext, useEffect, useMemo, useRef, useState } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkBreaks from 'remark-breaks';
import remarkGfm from 'remark-gfm';
import { init, use } from 'echarts/core';
import type { ECharts, EChartsCoreOption } from 'echarts/core';
import {
  BarChart, BoxplotChart, CandlestickChart, EffectScatterChart, FunnelChart, GaugeChart,
  GraphChart, HeatmapChart, LineChart, ParallelChart, PieChart, PictorialBarChart,
  RadarChart, SankeyChart, ScatterChart, SunburstChart, ThemeRiverChart, TreemapChart,
} from 'echarts/charts';
import {
  DataZoomComponent, DatasetComponent, GridComponent, LegendComponent, PolarComponent,
  RadarComponent, TitleComponent, TooltipComponent, VisualMapComponent,
} from 'echarts/components';
import { SVGRenderer } from 'echarts/renderers';
import { safeChartOption, type ChartBlock } from './chartBlocks';
import { rehypeIpv6Links, resolveChatLink } from './chatLinks';
import { rehypeChatCharts } from './chatMarkdownCharts';
import './chatMarkdown.css';

use([
  BarChart, BoxplotChart, CandlestickChart, EffectScatterChart, FunnelChart, GaugeChart,
  GraphChart, HeatmapChart, LineChart, ParallelChart, PieChart, PictorialBarChart,
  RadarChart, SankeyChart, ScatterChart, SunburstChart, ThemeRiverChart, TreemapChart,
  DataZoomComponent, DatasetComponent, GridComponent, LegendComponent, PolarComponent,
  RadarComponent, TitleComponent, TooltipComponent, VisualMapComponent, SVGRenderer,
]);

function chartTitle(option: Record<string, unknown>): string {
  const title = Array.isArray(option.title) ? option.title[0] : option.title;
  if (!title || typeof title !== 'object') return '图表';
  const text = (title as Record<string, unknown>).text;
  return typeof text === 'string' && text.trim() ? text : '图表';
}

const ChartView = memo(function ChartView({ block }: { block: ChartBlock }) {
  const container = useRef<HTMLDivElement>(null);
  const instance = useRef<ECharts | null>(null);
  const [renderError, setRenderError] = useState(false);
  const title = block.option ? chartTitle(block.option) : '图表';

  useEffect(() => {
    const element = container.current;
    if (!element || !block.option) return;
    const chart = init(element, undefined, { renderer: 'svg' });
    instance.current = chart;
    const observer = typeof ResizeObserver === 'undefined'
      ? null
      : new ResizeObserver(() => chart.resize());
    const resize = () => chart.resize();
    observer?.observe(element);
    if (!observer) window.addEventListener('resize', resize);
    return () => {
      observer?.disconnect();
      if (!observer) window.removeEventListener('resize', resize);
      chart.dispose();
      instance.current = null;
    };
  }, []);

  useEffect(() => {
    if (!block.option || !instance.current) return;
    try {
      setRenderError(false);
      instance.current.setOption(safeChartOption(block.option) as EChartsCoreOption, { notMerge: true });
    } catch {
      setRenderError(true);
    }
  }, [block.option]);

  if (block.error || !block.option) {
    return <div className="chat-chart-error" role="alert">
      <p>{block.error || '无法渲染此图表配置。'}</p>
      <details><summary>查看图表配置</summary><pre>{block.source}</pre></details>
    </div>;
  }

  return <figure className="chat-chart" aria-label={title}>
    <div ref={container} className="chat-chart-canvas" role="img" aria-label={title}/>
    {renderError && <div className="chat-chart-error" role="alert">
      <p>无法渲染此图表配置。</p>
      <details><summary>查看图表配置</summary><pre>{block.source}</pre></details>
    </div>}
    <figcaption>{title}</figcaption>
  </figure>;
}, (previous, next) => previous.block.source === next.block.source);

type MessageContentProps = {
  content: string;
  onWorkspaceFile?: (path: string) => void;
  onWebLink?: (href: string) => void;
};

const LinkActions = createContext<Omit<MessageContentProps, 'content'>>({});

const MarkdownLink: NonNullable<Components['a']> = function MarkdownLink({ href, children, title }) {
  const { onWorkspaceFile, onWebLink } = useContext(LinkActions);
  const link = resolveChatLink(href);
  if (!link) return <>{children}</>;
  if (link.type === 'workspace-file') {
    return onWorkspaceFile
      ? <button className="chat-workspace-link" type="button" title={title} onClick={() => onWorkspaceFile(link.path)}>{children}</button>
      : <>{children}</>;
  }
  return <a href={link.href} title={title} target="_blank" rel="noopener noreferrer" onClick={onWebLink ? (event) => {
    event.preventDefault();
    onWebLink(link.href);
  } : undefined}>{children}</a>;
};

const markdownComponents: Components = {
  a: MarkdownLink,
  img: ({ alt }) => <span className="chat-markdown-image">[图片{alt ? `：${alt}` : ''}]</span>,
  table: ({ node: _node, ...props }) => <div className="chat-markdown-table"><table {...props}/></div>,
  pre: ({ node, ...props }) => {
    const chart = node?.data?.chatChart;
    return chart ? <ChartView block={chart} key={chart.source}/> : <pre {...props}/>;
  },
};

const remarkPlugins = [remarkGfm, remarkBreaks];
const rehypePlugins = [rehypeChatCharts, rehypeIpv6Links];

const MarkdownBody = memo(function MarkdownBody({ content }: Pick<MessageContentProps, 'content'>) {
  return <div className="chat-markdown">
    <ReactMarkdown skipHtml remarkPlugins={remarkPlugins} rehypePlugins={rehypePlugins} components={markdownComponents}>
      {content}
    </ReactMarkdown>
  </div>;
});

export function MessageContent({ content, onWorkspaceFile, onWebLink }: MessageContentProps) {
  const linkActions = useMemo(() => ({ onWorkspaceFile, onWebLink }), [onWorkspaceFile, onWebLink]);
  return <LinkActions.Provider value={linkActions}>
    <MarkdownBody content={content}/>
  </LinkActions.Provider>;
}
