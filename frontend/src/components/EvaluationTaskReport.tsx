type DimensionScore = { id: string; name: string; average_score: number | null; scored: number };
export type TaskReportData = {
  total_score: number; max_score: number; average_score: number | null;
  scored: number; expected: number; dimensions: DimensionScore[];
};

const formatScore = (score: number | null) => score === null ? '未评分' : `${score} / 5`;

function DimensionChart({ dimensions }: { dimensions: DimensionScore[] }) {
  return <figure className="eval-task-chart" aria-label="各维度平均分">
    <figcaption>各维度平均分（满分 5 分）</figcaption>
    <div className="eval-task-chart-scroll">
      <div className="eval-task-chart-axis" aria-hidden="true"><span>5</span><span>0</span></div>
      <div className="eval-task-chart-columns">
        {dimensions.map(({ id, name, average_score: score }) => <div className="eval-task-chart-column" key={id}>
          <div className="eval-task-chart-track" tabIndex={0} role="img" aria-label={`${name}：${formatScore(score)}`}>
            {score !== null && <div className="eval-task-chart-bar" aria-hidden="true" style={{ height: `${score * 20}%` }}/>}
            <span className="eval-task-chart-tip" aria-hidden="true">{formatScore(score)}</span>
          </div>
          <span>{name}</span>
        </div>)}
      </div>
    </div>
  </figure>;
}

export function TaskReport({ report }: { report: TaskReportData }) {
  const score = report.average_score;
  return <section className="eval-task-report" aria-labelledby="task-report-heading">
    <h4 id="task-report-heading">测评报告</h4>
    <dl className="eval-task-scores">
      <div><dt>测评总分</dt><dd>{report.scored ? `${report.total_score} / ${report.max_score}` : '未评分'}</dd></div>
      <div><dt>平均分</dt><dd><span>{formatScore(score)}</span> {score !== null && <span className="eval-task-stars" aria-hidden="true">
        ☆☆☆☆☆<span style={{ width: `${score * 20}%` }}>★★★★★</span>
      </span>}</dd></div>
    </dl>
    <p>已评分 {report.scored} / {report.expected} 项。{report.scored < report.expected && '未成功评分的项目不计入总分和平均分。'}</p>
    {report.dimensions.length > 1 && report.scored > 0 && <DimensionChart dimensions={report.dimensions}/>}
    <table className="eval-dataset-case-table eval-dataset-preview-table" aria-label="维度分数明细">
      <thead><tr><th scope="col">评分维度</th><th scope="col">平均分</th><th scope="col">已评分用例</th></tr></thead>
      <tbody>{report.dimensions.map((item) => <tr key={item.id}>
        <th scope="row">{item.name}</th><td>{formatScore(item.average_score)}</td><td>{item.scored}</td>
      </tr>)}</tbody>
    </table>
  </section>;
}
