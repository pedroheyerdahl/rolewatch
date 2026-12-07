import { statsMessages } from '../lib/stats-messages';
import { translate } from '../lib/locale';
import { useLocale, useT } from './locale-provider';
import Link from 'next/link';
import { useState } from 'react';
import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Sankey,
  Tooltip,
  XAxis,
  YAxis,
  type BarShapeProps,
  type SankeyData,
  useActiveTooltipCoordinate,
  useActiveTooltipLabel,
  useIsTooltipActive,
  usePlotArea,
  useXAxisTicks,
} from 'recharts';

export type ApplicationReport = {
  applications: number;
  undated: number;
  interview_or_later: number;
  offers: number;
  outcomes: { label: string; count: number }[];
  flow: { stage: string; counts: number[] }[];
  volume: { date: string; count: number }[];
};

const stageColor = 'var(--status-submitted-ink)';
const outcomeColors = [
  'var(--accent)',
  'var(--status-rejected-ink)',
  'var(--muted)',
  'var(--uncertain-ink)',
];
const statusLabelWidth = 112;
const nodeGap = 64;
const labelGap = 5;
const flowMargin = { top: 23, right: statusLabelWidth, bottom: 23, left: 2 };
const axisTick = { fill: 'var(--muted)', fontSize: 'var(--text-small)' };

function applicationCount(t: ReturnType<typeof useT<typeof statsMessages>>, count: number) {
  return t(count === 1 ? '{count} application' : '{count} applications', { count });
}

function ApplicationSankey({ report }: { report: ApplicationReport }) {
  const t = useT(statsMessages);
  const locale = useLocale();
  const [selected, setSelected] = useState<number | null>(null);
  // Stage and outcome names come from the server report.
  const stages = report.flow.map(({ stage, counts }) => ({
    name: translate(locale, statsMessages, stage),
    counts,
    count: counts.reduce((total, count) => total + count, 0),
    fill: stageColor,
  }));
  const outcomes = report.outcomes.flatMap(({ label, count }, outcomeIndex) =>
    count
      ? [
          {
            name: translate(locale, statsMessages, label),
            count,
            fill: outcomeColors[outcomeIndex],
            outcomeIndex,
          },
        ]
      : [],
  );
  const detail = outcomes.find(({ outcomeIndex }) => outcomeIndex === selected);
  const active = detail?.outcomeIndex;
  const nodes = [
    { name: t('Applied'), count: report.applications, fill: stageColor },
    ...stages,
    ...outcomes,
  ];
  const data: SankeyData = {
    nodes,
    links: stages.flatMap(({ count, counts }, index) => [
      {
        source: 0,
        target: index + 1,
        value: count,
        stroke: stageColor,
        className: active !== undefined && !counts[active] ? 'stats-band-dim' : 'stats-band',
      },
      ...outcomes.flatMap(({ outcomeIndex: outcome, fill }, columnIndex) =>
        counts[outcome]
          ? [
              {
                source: index + 1,
                target: stages.length + 1 + columnIndex,
                value: counts[outcome],
                stroke: fill,
                className:
                  active === outcome
                    ? 'stats-band-selected'
                    : active === undefined
                      ? 'stats-band'
                      : 'stats-band-dim',
              },
            ]
          : [],
      ),
    ]),
  };

  return (
    <section className="panel" aria-labelledby="stats-flow-heading">
      <h2 id="stats-flow-heading">{t('Application flow')}</h2>
      <div className="stats-flow-columns" aria-hidden="true">
        <span>{t('Applied')}</span>
        <span>{t('Recorded stage')}</span>
        <span>{t('Current status')}</span>
      </div>
      <div
        role="group"
        aria-label={t('Application flow chart')}
        aria-describedby="stats-flow-description"
      >
        <p id="stats-flow-description" className="sr-only">
          {stages
            .map(
              ({ name: stage, counts }) =>
                `${stage}: ${outcomes.flatMap(({ name, outcomeIndex }) => (counts[outcomeIndex] ? [`${name} ${counts[outcomeIndex]}`] : [])).join(', ')}`,
            )
            .join('. ')}
        </p>
        <ResponsiveContainer
          width="100%"
          height={Math.max(242, 158 + (Math.max(stages.length, outcomes.length) - 1) * nodeGap)}
        >
          <Sankey
            data={data}
            accessibilityLayer={false}
            margin={flowMargin}
            nodePadding={nodeGap}
            nodeWidth={6}
            sort={false}
            node={({ x, y, width, height, index, fill }) => {
              const node = nodes[index];
              const { name, count } = node;
              const outcome = 'outcomeIndex' in node ? node.outcomeIndex : undefined;
              const labelX = x + width + labelGap;
              const center = y + height / 2;
              // The stage column is halfway between Applied and the status column.
              const stageLabelWidth = Math.max(1, x - flowMargin.left - width - 2 * labelGap);
              return (
                <g>
                  <rect x={x} y={y} width={width} height={height} rx={2} fill={fill} />
                  {outcome !== undefined ? (
                    <foreignObject
                      x={labelX}
                      y={center - 22}
                      width={statusLabelWidth - labelGap}
                      height={44}
                    >
                      <button
                        type="button"
                        className="stats-flow-outcome"
                        aria-label={`${name}, ${applicationCount(t, count)}`}
                        aria-pressed={active === outcome}
                        onClick={() => setSelected(active === outcome ? null : outcome)}
                      >
                        <span>{name}</span> <strong>{count}</strong>
                      </button>
                    </foreignObject>
                  ) : (
                    <foreignObject
                      x={labelX}
                      y={center - nodeGap / 2}
                      width={index === 0 ? statusLabelWidth : stageLabelWidth}
                      height={nodeGap}
                      pointerEvents="none"
                      aria-hidden="true"
                    >
                      <div className="stats-flow-label">
                        <span>
                          {index > 0 && `${name} `}
                          <strong>{count}</strong>
                        </span>
                      </div>
                    </foreignObject>
                  )}
                </g>
              );
            }}
          />
        </ResponsiveContainer>
      </div>
      <div className="stats-meta" aria-live="polite">
        {detail ? (
          <>
            <p>
              <strong>
                {t('{status}: {count} of {total} applications', {
                  status: detail.name,
                  count: detail.count,
                  total: report.applications,
                })}
              </strong>
            </p>
            <p>
              {stages
                .flatMap(({ name, counts }) =>
                  counts[detail.outcomeIndex] ? [`${name} ${counts[detail.outcomeIndex]}`] : [],
                )
                .join(' · ')}
            </p>
          </>
        ) : (
          <p>
            {t(
              'Open applications use the furthest recorded stage. Closed applications use the stage recorded at closing.',
            )}
          </p>
        )}
      </div>
    </section>
  );
}

function ActiveVolumeDate({ format }: { format: (date: string) => string }) {
  const active = useIsTooltipActive();
  const label = useActiveTooltipLabel();
  const point = useActiveTooltipCoordinate();
  const plot = usePlotArea();
  const ticks = useXAxisTicks();
  if (!active || typeof label !== 'string' || !point || !plot || !ticks) return null;
  if (ticks.some((tick) => tick.value === label)) return null;

  const { x } = point;
  const anchor = x < plot.x + 36 ? 'start' : x > plot.x + plot.width - 36 ? 'end' : 'middle';
  return (
    <text
      {...axisTick}
      x={x}
      y={plot.y + plot.height + 30}
      textAnchor={anchor}
      dominantBaseline="central"
      fontWeight={600}
      pointerEvents="none"
      aria-hidden="true"
    >
      {format(label)}
    </text>
  );
}

function DailyBars({ days }: { days: number }) {
  const plot = usePlotArea();
  if (!plot) return null;
  // Recharts rounds its default bar width. Use the full day band at fractional widths too.
  const width = plot.width / days;
  const renderBar = ({ x, y, height, isActive, fill }: BarShapeProps) =>
    height > 0 ? (
      <rect
        className="stats-volume-bar"
        x={x}
        y={y}
        width={width}
        height={height}
        fill={isActive ? 'var(--accent)' : fill}
        shapeRendering={width >= 1 ? 'crispEdges' : undefined}
      />
    ) : null;
  return (
    <Bar
      dataKey="count"
      fill="var(--progress-line)"
      shape={renderBar}
      activeBar={renderBar}
      isAnimationActive={false}
    />
  );
}

function ApplicationVolume({ volume }: Pick<ApplicationReport, 'volume'>) {
  const t = useT(statsMessages);
  const locale = useLocale();
  if (!volume.length) return null;
  const spansYears = volume[0].date.slice(0, 4) !== volume[volume.length - 1].date.slice(0, 4);
  // English keeps the browser's regional date format, such as the Persian calendar.
  const dates = new Intl.DateTimeFormat(locale === 'en' ? undefined : locale, {
    month: 'short',
    day: 'numeric',
    year: spansYears ? 'numeric' : undefined,
    timeZone: 'UTC',
  });
  const format = (date: string) => dates.format(new Date(`${date}T00:00:00Z`));
  return (
    <section className="panel" aria-labelledby="stats-volume-heading">
      <h2 id="stats-volume-heading">{t('Applications by day')}</h2>
      <p className="stats-meta">{t('First recorded application date (UTC)')}</p>
      <BarChart
        className="stats-volume-chart"
        aria-label={t('Application counts by day')}
        data={volume}
        barCategoryGap={0}
        responsive
        width="100%"
        height={164}
        margin={{ top: 9, right: 6, bottom: 0, left: 0 }}
      >
        <CartesianGrid vertical={false} stroke="var(--line)" />
        <XAxis
          dataKey="date"
          tickFormatter={format}
          tick={axisTick}
          tickLine={false}
          axisLine={false}
          minTickGap={24}
          height={41}
        />
        <ActiveVolumeDate format={format} />
        <YAxis
          allowDecimals={false}
          domain={[0, (max: number) => Math.max(max, 2)]}
          tickCount={3}
          width="auto"
          tick={axisTick}
          tickLine={false}
          axisLine={false}
        />
        <DailyBars days={volume.length} />
        <Tooltip
          cursor={false}
          isAnimationActive={false}
          content={({ active, label, payload }) => {
            const count = payload[0]?.value;
            if (!active || typeof label !== 'string' || typeof count !== 'number') return null;
            return (
              <div
                className="stats-chart-tooltip"
                role="tooltip"
                aria-live="polite"
                aria-label={`${format(label)}, ${applicationCount(t, count)}`}
              >
                {count}
              </div>
            );
          }}
        />
      </BarChart>
    </section>
  );
}

export function ApplicationFlow({ report }: { report: ApplicationReport }) {
  const t = useT(statsMessages);
  if (!report.applications)
    return (
      <section className="panel">
        <h2>{t('No applications in this period')}</h2>
        {!report.undated && (
          <p className="stats-meta">
            {t('Mark jobs as applied to start tracking their progress.')}
          </p>
        )}
        <Link href="/applications">{t('View applications')}</Link>
      </section>
    );
  return (
    <>
      <dl className="stats-metrics">
        <div>
          <dt>{t('Applications')}</dt>
          <dd>{report.applications}</dd>
        </div>
        <div>
          <dt>{t('Active')}</dt>
          <dd>{report.outcomes[0].count}</dd>
        </div>
        <div>
          <dt>{t('Interview or later')}</dt>
          <dd>
            {report.interview_or_later}{' '}
            <small>{Math.round((100 * report.interview_or_later) / report.applications)}%</small>
          </dd>
        </div>
        <div>
          <dt>{t('Reached offer')}</dt>
          <dd>{report.offers}</dd>
        </div>
      </dl>
      <ApplicationSankey report={report} />
      <ApplicationVolume volume={report.volume} />
    </>
  );
}
