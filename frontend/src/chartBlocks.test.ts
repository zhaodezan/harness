import { describe, expect, it } from 'vitest';
import { createChartBlockParser, safeChartOption } from './chartBlocks';

const smallOption = '{"xAxis":{"data":["A"]},"series":[{"type":"bar","data":[1]}]}';

describe('createChartBlockParser', () => {
  it('extracts the chart JSON option', () => {
    expect(createChartBlockParser()(smallOption)).toEqual({
      source: smallOption,
      option: { xAxis: { data: ['A'] }, series: [{ type: 'bar', data: [1] }] },
    });
  });

  it('returns an error block instead of executing or dropping invalid JSON', () => {
    const source = '{"series": [not valid]}';
    expect(createChartBlockParser()(source)).toEqual({ source, error: '图表配置不是有效的 JSON。' });
  });

  it('rejects non-object options and oversized chart payloads', () => {
    const parse = createChartBlockParser();
    expect(parse('[]')).toEqual({ source: '[]', error: '图表配置必须是 JSON 对象。' });
    expect(parse('{"series":[{"type":"unknown"}]}')).toMatchObject({ error: '图表包含不支持的系列类型。' });
    const oversizedSource = `{"title":"${'x'.repeat(256 * 1024)}"}`;
    expect(parse(oversizedSource)).toEqual({ source: oversizedSource, error: '图表配置不能大于 256 KB。' });
  });

  it('stops creating chart instances after the aggregate count limit', () => {
    const parse = createChartBlockParser();
    for (let index = 0; index < 20; index += 1) expect(parse(smallOption)?.option).toBeDefined();
    expect(parse(smallOption)).toBeNull();
  });

  it('stops creating chart instances after the aggregate byte limit', () => {
    const parse = createChartBlockParser();
    const largeOption = JSON.stringify({ title: { text: '字'.repeat(73 * 1024) }, series: [{ type: 'bar', data: [1] }] });
    for (let index = 0; index < 4; index += 1) expect(parse(largeOption)?.option).toBeDefined();
    expect(parse(largeOption)).toBeNull();
    expect(parse(smallOption)).toBeNull();
  });
});

describe('safeChartOption', () => {
  it('forces safe rich-text tooltip rendering', () => {
    expect(safeChartOption({ tooltip: { trigger: 'axis', formatter: 'unsafe' } })).toEqual({
      tooltip: { trigger: 'axis', formatter: undefined, renderMode: 'richText' },
    });
  });

  it('removes clickable links before passing options to ECharts', () => {
    const option = safeChartOption({
      title: { text: 'safe', link: 'javascript:example', sublink: 'https://example.test' },
      series: [{ type: 'bar', data: [1] }],
    });
    expect(option).toEqual({ title: { text: 'safe' }, series: [{ type: 'bar', data: [1] }], tooltip: { renderMode: 'richText' } });
  });
});
