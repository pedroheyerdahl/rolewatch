import { useState, type CSSProperties } from 'react';
import { WorkspaceLink } from './workspace-link';

export type ApplicationReport = {
  applications: number;
  undated: number;
  interview_or_later: number;
  offers: number;
  outcomes: { label: string; count: number }[];
  flow: { stage: string; counts: number[] }[];
  volume: { date: string; count: number }[];
  volume_unit: 'week' | 'month';
};

const chartHeight = 236;
const sourceX = 0;
const stageX = 332;
const outcomeX = 800;
const nodeWidth = 6;
const nodeColors = [
  'var(--accent)',
  'var(--status-rejected-ink)',
  'var(--muted)',
  'var(--uncertain-ink)',
];
const stageColor = 'var(--status-submitted-ink)';

function band(fromX: number, fromY: number, toX: number, toY: number, height: number) {
  const middle = (fromX + toX) / 2;
  return `M${fromX} ${fromY} C${middle} ${fromY} ${middle} ${toY} ${toX} ${toY}
    v${height} C${middle} ${toY + height} ${middle} ${fromY + height} ${fromX} ${fromY + height} Z`;
}

function column(counts: number[], unit: number, gap: number, minLabelGap: number) {
  let y = 12;
  let labelY = -minLabelGap / 2;
  const nodes = counts.map((count) => {
    const start = y;
    const height = count * unit;
    if (count) {
      y += height + gap;
      labelY = Math.max(labelY + minLabelGap, start + height / 2);
    }
    return { start, height, label: labelY };
  });
  let bottom = chartHeight - minLabelGap / 2;
  for (const node of nodes.toReversed()) {
    if (!node.height) continue;
    node.label = Math.min(node.label, bottom);
    bottom = node.label - minLabelGap;
  }
  return nodes;
}

function layoutFlow(report: ApplicationReport) {
  const stageCounts = report.flow.map(({ counts }) =>
    counts.reduce((total, count) => total + count, 0),
  );
  const unit = 128 / report.applications;
  const stages = column(stageCounts, unit, 17, 23);
  const outcomes = column(
    report.outcomes.map(({ count }) => count),
    unit,
    22,
    42,
  );
  const endY = outcomes.map(({ start }) => start);
  let sourceY = 26;
  const ribbons = report.flow.map(({ stage, counts }, index) => {
    let fromY = stages[index].start;
    const start = sourceY;
    sourceY += stages[index].height;
    return {
      stage,
      first: band(sourceX + nodeWidth, start, stageX, fromY, stages[index].height),
      links: counts.flatMap((count, outcome) => {
        if (!count) return [];
        const height = count * unit;
        const path = band(stageX + nodeWidth, fromY, outcomeX, endY[outcome], height);
        fromY += height;
        endY[outcome] += height;
        return [{ path, count, outcome }];
      }),
    };
  });
  return { stageCounts, stages, outcomes, ribbons };
}

function ApplicationSankey({ report }: { report: ApplicationReport }) {
  const [selected, setSelected] = useState<number | null>(null);
  const { stageCounts, stages, outcomes, ribbons } = layoutFlow(report);
  const detail = selected === null ? null : report.outcomes[selected];
  const showStage = (index: number) => selected === null || report.flow[index].counts[selected] > 0;

  return (
    <section className="panel stats-flow" aria-labelledby="stats-flow-heading">
      <h2 id="stats-flow-heading">Application flow</h2>
      <div className="stats-flow-columns" aria-hidden="true">
        <span>Applied</span>
        <span>Recorded stage</span>
        <span>Current status</span>
      </div>
      <div className="stats-flow-chart">
        <svg
          viewBox={`0 0 1000 ${chartHeight}`}
          preserveAspectRatio="none"
          role="img"
          aria-label={report.flow
            .map(
              ({ stage, counts }) =>
                `${stage}: ${counts.flatMap((count, index) => (count ? [`${count} ${report.outcomes[index].label.toLowerCase()}`] : [])).join(', ')}`,
            )
            .join('. ')}
        >
          {ribbons.map(({ stage, first, links }, index) => (
            <g key={stage}>
              <path
                d={first}
                fill={stageColor}
                className="stats-band"
                data-dim={!showStage(index)}
              />
              {links.map(({ path, count, outcome }) => (
                <path
                  key={outcome}
                  d={path}
                  fill={nodeColors[outcome]}
                  className="stats-band"
                  data-dim={selected !== null && selected !== outcome}
                  data-selected={selected === outcome}
                >
                  <title>
                    {stage} to {report.outcomes[outcome].label.toLowerCase()}, {count}{' '}
                    {count === 1 ? 'application' : 'applications'}
                  </title>
                </path>
              ))}
            </g>
          ))}
          <rect x={sourceX} y={26} width={nodeWidth} height={128} rx={2} fill={stageColor} />
          {stages.map(({ start, height }, index) => (
            <rect
              key={report.flow[index].stage}
              x={stageX}
              y={start}
              width={nodeWidth}
              height={height}
              rx={2}
              fill={stageColor}
            />
          ))}
          {outcomes.map(
            ({ start, height }, index) =>
              height > 0 && (
                <rect
                  key={report.outcomes[index].label}
                  x={outcomeX}
                  y={start}
                  width={nodeWidth}
                  height={height}
                  rx={2}
                  fill={nodeColors[index]}
                />
              ),
          )}
        </svg>
        <span className="stats-flow-label stats-flow-total" aria-hidden="true">
          {report.applications}
        </span>
        {report.flow.map(({ stage }, index) => (
          <span
            key={stage}
            className="stats-flow-label stats-flow-stage"
            style={{ top: stages[index].label }}
            aria-hidden="true"
          >
            {stage === 'Recruiter screen' ? (
              <>
                <span className="stats-stage-full">Recruiter screen</span>
                <span className="stats-stage-short">Screen</span>
              </>
            ) : (
              stage
            )}
            <strong>{stageCounts[index]}</strong>
          </span>
        ))}
        {report.outcomes.map(
          ({ label, count }, index) =>
            count > 0 && (
              <button
                key={label}
                type="button"
                className="stats-flow-label stats-flow-outcome"
                style={{ top: outcomes[index].label }}
                aria-label={`${label}, ${count} ${count === 1 ? 'application' : 'applications'}`}
                aria-pressed={selected === index}
                onClick={() => setSelected(selected === index ? null : index)}
              >
                {label} <strong>{count}</strong>
              </button>
            ),
        )}
      </div>
      <div className="stats-meta" aria-live="polite">
        {detail ? (
          <>
            <p>
              <strong>
                {detail.label}: {detail.count} of {report.applications} applications
              </strong>
            </p>
            <p>
              {report.flow
                .flatMap(({ stage, counts }) =>
                  selected !== null && counts[selected] ? [`${stage} ${counts[selected]}`] : [],
                )
                .join(' · ')}
            </p>
          </>
        ) : (
          <p>
            Open applications use the furthest recorded stage. Closed applications use the stage
            recorded at closing.
          </p>
        )}
      </div>
    </section>
  );
}

function ApplicationVolume({
  volume,
  volume_unit: unit,
}: Pick<ApplicationReport, 'volume' | 'volume_unit'>) {
  const [activeDate, setActiveDate] = useState<string | null>(null);
  if (!volume.length) return null;
  const max = Math.max(2, Math.ceil(Math.max(...volume.map(({ count }) => count)) / 2) * 2);
  const dates = new Intl.DateTimeFormat(
    undefined,
    unit === 'week'
      ? { month: 'short', day: 'numeric', timeZone: 'UTC' }
      : { month: 'short', year: 'numeric', timeZone: 'UTC' },
  );
  const format = (date: string) => dates.format(new Date(`${date}T00:00:00Z`));
  const last = volume[volume.length - 1];
  const clearDate = (date: string) =>
    setActiveDate((current) => (current === date ? null : current));
  return (
    <section className="panel stats-volume" aria-labelledby="stats-volume-heading">
      <h2 id="stats-volume-heading">Applications by {unit}</h2>
      <p className="stats-meta">First recorded application date (UTC)</p>
      <div className="stats-volume-chart">
        <div className="stats-volume-axis" aria-hidden="true">
          <span>{max}</span>
          <span>{max / 2}</span>
          <span>0</span>
        </div>
        <div
          className="stats-volume-bars"
          role="group"
          aria-label={`Application counts by ${unit}`}
        >
          {volume.map(({ date, count }, index) => {
            const label = `${format(date)}: ${count}`;
            const position = volume.length === 1 ? 50 : (100 * index) / (volume.length - 1);
            return (
              <button
                key={date}
                type="button"
                className="stats-volume-bin"
                style={
                  {
                    '--bar-height': `${(count / max) * 100}%`,
                    '--tooltip-position': `${position}%`,
                  } as CSSProperties
                }
                aria-label={`${label} ${count === 1 ? 'application' : 'applications'}`}
                onPointerEnter={(event) => {
                  if (event.pointerType !== 'touch') setActiveDate(date);
                }}
                onPointerLeave={(event) => {
                  if (event.pointerType !== 'touch') clearDate(date);
                }}
                onFocus={() => setActiveDate(date)}
                onBlur={() => clearDate(date)}
                onClick={() => setActiveDate(date)}
                onKeyDown={(event) => {
                  if (event.key === 'Escape') clearDate(date);
                }}
              >
                {activeDate === date && (
                  <span className="stats-volume-tooltip" aria-hidden="true">
                    {label}
                  </span>
                )}
              </button>
            );
          })}
        </div>
        <div className="stats-volume-dates" aria-hidden="true">
          <span>{format(volume[0].date)}</span>
          {volume.length > 1 && <span>{format(last.date)}</span>}
        </div>
      </div>
    </section>
  );
}

export function ApplicationFlow({
  report,
  allTime,
}: {
  report: ApplicationReport;
  allTime: boolean;
}) {
  const undated = report.undated > 0 && (
    <p className="stats-meta">
      {report.undated} {report.undated === 1 ? 'application has' : 'applications have'} no recorded
      date.
      {allTime
        ? ' Undated applications are excluded from the volume chart.'
        : ' Choose All time to include them.'}
    </p>
  );
  if (!report.applications)
    return (
      <section className="panel">
        <h2>No applications in this period</h2>
        {undated || (
          <p className="stats-meta">Mark jobs as applied to start tracking their progress.</p>
        )}
        <WorkspaceLink href="/app?queue=applications">View applications</WorkspaceLink>
      </section>
    );
  return (
    <>
      <dl className="stats-metrics">
        <div>
          <dt>Applications</dt>
          <dd>{report.applications}</dd>
        </div>
        <div>
          <dt>Active</dt>
          <dd>{report.outcomes[0].count}</dd>
        </div>
        <div>
          <dt>Interview or later</dt>
          <dd>
            {report.interview_or_later}{' '}
            <small>{Math.round((100 * report.interview_or_later) / report.applications)}%</small>
          </dd>
        </div>
        <div>
          <dt>Reached offer</dt>
          <dd>{report.offers}</dd>
        </div>
      </dl>
      {undated}
      <ApplicationSankey report={report} />
      <ApplicationVolume volume={report.volume} volume_unit={report.volume_unit} />
    </>
  );
}
