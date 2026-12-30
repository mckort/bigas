import { percentLabel } from '../../lib/okr'
import {
  HEALTH_CHART_COLOR,
  goalPaceRows,
  healthChartRows,
  healthCountsFromObjectives,
  krPaceRows,
  objectivePaceRows,
} from '../../lib/okrOverview'

function PaceLegend() {
  return (
    <ul className="flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-muted">
      <li className="flex items-center gap-1.5">
        <span className="w-2.5 h-2.5 rounded-sm bg-accent flex-none" aria-hidden />
        Actual progress
      </li>
      <li className="flex items-center gap-1.5">
        <span className="w-2.5 h-2.5 rounded-sm bg-slate-400 dark:bg-slate-500 flex-none" aria-hidden />
        Expected pace
      </li>
    </ul>
  )
}

function GroupedPaceChart({ rows, empty, ariaLabel }) {
  if (!rows.length) {
    return <p className="text-sm text-muted py-6 text-center">{empty}</p>
  }
  return (
    <div role="group" aria-label={ariaLabel} className="space-y-3">
      {rows.map((row) => {
        const unmeasured = row.measurable === false
        const actualPct = Math.round((row.actual || 0) * 100)
        const expectedPct = Math.round((row.expected || 0) * 100)
        return (
          <div key={row.key} className="min-w-0">
            <div className="flex items-baseline justify-between gap-2 text-xs mb-1">
              <span className="truncate font-medium" title={row.title || row.label}>
                {row.label}
              </span>
              <span className="tabular-nums flex-none text-muted">
                {unmeasured ? 'Unmeasured' : percentLabel(row.actual)}
                {unmeasured ? '' : ` · expected ${percentLabel(row.expected)}`}
              </span>
            </div>
            {unmeasured ? (
              <div className="space-y-1" aria-hidden>
                <div className="h-2 rounded-full bg-surface-muted overflow-hidden" />
                <div className="h-1.5 rounded-full bg-surface-muted overflow-hidden" />
              </div>
            ) : (
              <div className="space-y-1">
                <div className="h-2 rounded-full bg-surface-muted overflow-hidden">
                  <div
                    className="h-full rounded-full bg-accent"
                    style={{ width: `${Math.max(row.actual > 0 ? 2 : 0, actualPct)}%` }}
                  />
                </div>
                <div className="h-1.5 rounded-full bg-surface-muted overflow-hidden">
                  <div
                    className="h-full rounded-full bg-slate-400 dark:bg-slate-500"
                    style={{ width: `${Math.max(row.expected > 0 ? 2 : 0, expectedPct)}%` }}
                  />
                </div>
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}

function HealthDonut({ counts }) {
  const rows = healthChartRows(counts)
  const total = rows.reduce((sum, row) => sum + row.amount, 0)
  if (!total) {
    return <p className="text-sm text-muted py-6 text-center">No key results to score yet.</p>
  }
  const size = 168
  const stroke = 26
  const radius = (size - stroke) / 2
  const cx = size / 2
  const cy = size / 2
  const circ = 2 * Math.PI * radius
  let offset = 0
  const slices = rows.map((row) => {
    const portion = row.amount / total
    const length = portion * circ
    const slice = { ...row, dash: `${length} ${Math.max(0, circ - length)}`, offset, pct: Math.round(portion * 100) }
    offset += length
    return slice
  })
  return (
    <div className="flex flex-col sm:flex-row sm:items-center gap-4">
      <div className="relative mx-auto sm:mx-0 flex-none" style={{ width: size, height: size }}>
        <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} role="img" aria-label="Key result health mix">
          <circle
            cx={cx}
            cy={cy}
            r={radius}
            fill="none"
            stroke="rgb(var(--color-surface-muted-rgb))"
            strokeWidth={stroke}
          />
          {slices.map((slice) => (
            <circle
              key={slice.name}
              cx={cx}
              cy={cy}
              r={radius}
              fill="none"
              stroke={slice.color || HEALTH_CHART_COLOR.unmeasured}
              strokeWidth={stroke}
              strokeDasharray={slice.dash}
              strokeDashoffset={-slice.offset}
              transform={`rotate(-90 ${cx} ${cy})`}
            />
          ))}
        </svg>
        <div className="absolute inset-0 flex flex-col items-center justify-center pointer-events-none">
          <span className="text-lg font-semibold tabular-nums leading-tight">{total}</span>
          <span className="text-[10px] uppercase tracking-wider text-muted">key results</span>
        </div>
      </div>
      <ul className="space-y-1.5 min-w-0 flex-1">
        {slices.map((slice) => (
          <li key={slice.name} className="flex items-center gap-2 text-xs min-w-0">
            <span className="w-2.5 h-2.5 rounded-sm flex-none" style={{ background: slice.color }} aria-hidden />
            <span className="truncate">{slice.label}</span>
            <span className="tabular-nums text-muted ml-auto flex-none">
              {slice.amount} · {slice.pct}%
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}

export function OkrOverviewCharts({ objectives, compact = false }) {
  const counts = healthCountsFromObjectives(objectives)
  const paceRows = objectivePaceRows(objectives)
  const krRows = compact ? [] : krPaceRows(objectives)
  return (
    <div className={`grid gap-4 ${compact ? 'grid-cols-1' : 'lg:grid-cols-[minmax(0,1.4fr)_minmax(16rem,0.8fr)]'}`}>
      <section className="card p-4 min-w-0">
        <div className="flex flex-wrap items-baseline justify-between gap-2 mb-3">
          <div>
            <h3 className="text-sm font-semibold">Objective mean progress vs expected pace</h3>
            <p className="text-[11px] text-muted mt-0.5">
              Mean of measurable key results, compared with how far the cycle has run.
            </p>
          </div>
          <PaceLegend />
        </div>
        <GroupedPaceChart
          rows={paceRows}
          empty="No objectives in this cycle."
          ariaLabel="Objective mean progress versus expected pace"
        />
      </section>
      {!compact && (
        <section className="card p-4 min-w-0">
          <h3 className="text-sm font-semibold mb-1">Key result health</h3>
          <p className="text-[11px] text-muted mb-3">On track, at risk, off track, and unmeasured.</p>
          <HealthDonut counts={counts} />
        </section>
      )}
      {!compact && krRows.length > 0 && (
        <section className="card p-4 min-w-0 lg:col-span-2">
          <div className="flex flex-wrap items-baseline justify-between gap-2 mb-3">
            <div>
              <h3 className="text-sm font-semibold">Key result progress vs expected pace</h3>
              <p className="text-[11px] text-muted mt-0.5">
                Furthest behind expected pace first. Unmeasured key results stay off this chart.
              </p>
            </div>
            <PaceLegend />
          </div>
          <GroupedPaceChart
            rows={krRows}
            empty="No measurable key results in this cycle."
            ariaLabel="Key result progress versus expected pace"
          />
        </section>
      )}
    </div>
  )
}

export function CockpitGoalPaceChart({ goals }) {
  const rows = goalPaceRows(goals).filter((row) => row.measurable)
  if (!rows.length) return null
  return (
    <section className="card p-3 sm:p-4 min-w-0" aria-label="Objective mean progress vs expected pace">
      <div className="flex flex-wrap items-baseline justify-between gap-2 mb-3">
        <div>
          <h3 className="text-sm font-semibold">Objective mean progress vs expected pace</h3>
          <p className="text-[11px] text-muted mt-0.5">Cockpit goals, actual versus cycle pace.</p>
        </div>
        <PaceLegend />
      </div>
      <GroupedPaceChart
        rows={rows}
        empty="No measurable goals yet."
        ariaLabel="Objective mean progress versus expected pace"
      />
    </section>
  )
}
