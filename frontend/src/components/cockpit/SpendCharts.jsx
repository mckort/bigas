/** Lightweight SVG charts for the AI + cloud spend dashboard (no chart library). */

const PALETTE = [
  '#0284c7',
  '#0f766e',
  '#b45309',
  '#be123c',
  '#4338ca',
  '#15803d',
  '#c2410c',
  '#0369a1',
  '#7c2d12',
  '#334155',
]

export function chartColor(index) {
  return PALETTE[index % PALETTE.length]
}

export function formatUsd(amount, digits = 2) {
  if (amount == null || Number.isNaN(Number(amount))) return '—'
  return `$${Number(amount).toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })}`
}

export function formatCount(amount, digits = 0) {
  if (amount == null || Number.isNaN(Number(amount))) return '—'
  return Number(amount).toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })
}

export function shortDate(iso) {
  if (!iso) return ''
  const d = new Date(`${iso}T12:00:00Z`)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })
}

function Legend({ items, formatValue = formatUsd }) {
  if (!items?.length) return null
  return (
    <ul className="flex flex-wrap gap-x-3 gap-y-1 mt-2">
      {items.map((item) => (
        <li key={item.key || item.label} className="flex items-center gap-1.5 text-[11px] text-muted min-w-0">
          <span className="w-2.5 h-2.5 rounded-sm flex-none" style={{ background: item.color }} aria-hidden />
          <span className="truncate">{item.label}</span>
          {item.amount != null && (
            <span className="tabular-nums flex-none">{formatValue(item.amount)}</span>
          )}
        </li>
      ))}
    </ul>
  )
}

export function DonutChart({
  rows,
  total,
  empty = 'No data',
  formatValue = formatUsd,
  centerLabel = 'total',
  ariaLabel = 'Share',
}) {
  const data = (rows || []).filter((r) => r && Math.abs(Number(r.amount) || 0) > 0.004)
  if (!data.length) return <p className="text-sm text-muted py-8 text-center">{empty}</p>
  const rowSum = data.reduce((acc, r) => acc + Number(r.amount || 0), 0)
  const numericTotal = Number(total)
  // A zero week total must not blank the donut when the rows themselves have spend.
  const sum = numericTotal > 0 ? numericTotal : rowSum
  const size = 180
  const stroke = 28
  const radius = (size - stroke) / 2
  const cx = size / 2
  const cy = size / 2
  const circ = 2 * Math.PI * radius
  let offset = 0
  const slices = data.map((row, i) => {
    const value = Math.abs(Number(row.amount) || 0)
    const portion = sum > 0 ? value / sum : 0
    const length = portion * circ
    const slice = {
      ...row,
      color: chartColor(i),
      dash: `${length} ${Math.max(0, circ - length)}`,
      offset,
      pct: Math.round(portion * 100),
    }
    offset += length
    return slice
  })

  return (
    <div className="flex flex-col sm:flex-row sm:items-center gap-4">
      <div className="relative mx-auto sm:mx-0 flex-none" style={{ width: size, height: size }}>
        <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} role="img" aria-label={ariaLabel}>
          <circle cx={cx} cy={cy} r={radius} fill="none" stroke="rgb(var(--color-surface-muted-rgb))" strokeWidth={stroke} />
          {slices.map((slice) => (
            <circle
              key={slice.name || slice.label}
              cx={cx}
              cy={cy}
              r={radius}
              fill="none"
              stroke={slice.color}
              strokeWidth={stroke}
              strokeDasharray={slice.dash}
              strokeDashoffset={-slice.offset}
              transform={`rotate(-90 ${cx} ${cy})`}
            />
          ))}
        </svg>
        <div className="absolute inset-0 flex flex-col items-center justify-center pointer-events-none">
          <span className="text-lg font-semibold tabular-nums leading-tight">{formatValue(sum)}</span>
          <span className="text-[10px] uppercase tracking-wider text-muted">{centerLabel}</span>
        </div>
      </div>
      <Legend
        formatValue={formatValue}
        items={slices.map((s) => ({
          key: s.name || s.label,
          label: `${s.label || s.name} · ${s.pct}%`,
          color: s.color,
          amount: s.amount,
        }))}
      />
    </div>
  )
}

export function BarChart({
  rows,
  empty = 'No data',
  maxBars = 10,
  formatValue = formatUsd,
  showCalls = true,
}) {
  const data = (rows || [])
    .filter((r) => r && Math.abs(Number(r.amount) || 0) > 0.004)
    .slice(0, maxBars)
  if (!data.length) return <p className="text-sm text-muted py-8 text-center">{empty}</p>
  const max = Math.max(...data.map((r) => Math.abs(Number(r.amount) || 0)), 0.01)
  return (
    <ul className="space-y-2.5">
      {data.map((row, i) => {
        const amount = Number(row.amount) || 0
        const width = Math.max(2, (Math.abs(amount) / max) * 100)
        return (
          <li key={`${row.name || row.label || i}-${i}`} className="min-w-0">
            <div className="flex items-baseline justify-between gap-2 text-xs mb-1">
              <span className="truncate font-medium">{row.label || row.name}</span>
              <span className="tabular-nums flex-none text-muted">
                {formatValue(amount)}
                {showCalls && row.calls != null && formatValue !== formatCount
                  ? ` · ${row.calls}`
                  : ''}
              </span>
            </div>
            <div className="h-2 rounded-full bg-surface-muted overflow-hidden">
              <div className="h-full rounded-full" style={{ width: `${width}%`, background: chartColor(i) }} />
            </div>
          </li>
        )
      })}
    </ul>
  )
}

/** Named series before the rest roll into "other". Matches `_SERIES_FEATURE_LIMIT`. */
const STACKED_SERIES_LIMIT = 6

const OTHER_SERIES_LABEL = {
  by_project: 'Other projects',
  by_area: 'Other areas',
  by_feature: 'Other features',
  by_app: 'Other apps',
  by_status: 'Other statuses',
  by_harness: 'Other clients',
  by_kind: 'Other',
}

function stackedKeys(days, field) {
  const totals = {}
  for (const day of days || []) {
    const map = day?.[field] || {}
    for (const [key, value] of Object.entries(map)) {
      const n = Number(value) || 0
      if (Math.abs(n) < 0.0005) continue
      totals[key] = (totals[key] || 0) + n
    }
  }
  const ranked = Object.entries(totals).sort((a, b) => b[1] - a[1])
  if (ranked.length <= STACKED_SERIES_LIMIT) {
    return ranked.map(([key]) => key)
  }
  const head = []
  let otherTotal = 0
  for (const [key, value] of ranked) {
    if (key === 'other') {
      otherTotal += value
      continue
    }
    if (head.length < STACKED_SERIES_LIMIT - 1) head.push([key, value])
    else otherTotal += value
  }
  const series = [...head, ['other', otherTotal]]
  series.sort((a, b) => b[1] - a[1])
  return series.map(([key]) => key)
}

function stackDay(day, field, keys) {
  const map = day?.[field] || {}
  const shown = new Set(keys)
  let rolled = 0
  if (shown.has('other')) {
    for (const [key, value] of Object.entries(map)) {
      if (shown.has(key)) continue
      rolled += Math.max(0, Number(value) || 0)
    }
  }
  let y = 0
  const parts = keys.map((key) => {
    let value = Math.max(0, Number(map[key] || 0))
    if (key === 'other') value += rolled
    const start = y
    y += value
    return { key, value, start, end: y }
  })
  return { date: day.date, total: y, parts }
}

export function StackedAreaChart({
  days,
  field = 'by_project',
  empty = 'No daily data yet',
  formatValue = formatUsd,
  ariaLabel = 'Over time',
}) {
  const rows = days || []
  const keys = stackedKeys(rows, field)
  if (!rows.length || !keys.length) {
    return <p className="text-sm text-muted py-8 text-center">{empty}</p>
  }

  const width = 640
  const height = 220
  const pad = { top: 12, right: 12, bottom: 28, left: 40 }
  const innerW = width - pad.left - pad.right
  const innerH = height - pad.top - pad.bottom
  const n = rows.length
  const xAt = (i) => pad.left + (n <= 1 ? innerW / 2 : (i / (n - 1)) * innerW)

  const stacks = rows.map((day) => stackDay(day, field, keys))
  const maxY = Math.max(...stacks.map((s) => s.total), 0.01)
  // A single point has no width as an area or polyline.
  const singleDay = n < 2
  const barWidth = 36

  const yAt = (v) => pad.top + innerH - (v / maxY) * innerH
  const tickDigits = formatValue === formatCount ? 0 : maxY >= 10 ? 0 : 2

  const areaPath = (keyIndex) => {
    const key = keys[keyIndex]
    const tops = stacks.map((s, i) => {
      const part = s.parts.find((p) => p.key === key)
      return `${i === 0 ? 'M' : 'L'} ${xAt(i).toFixed(1)} ${yAt(part?.end || 0).toFixed(1)}`
    })
    const bottoms = [...stacks]
      .reverse()
      .map((s, revI) => {
        const i = stacks.length - 1 - revI
        const part = s.parts.find((p) => p.key === key)
        return `L ${xAt(i).toFixed(1)} ${yAt(part?.start || 0).toFixed(1)}`
      })
    return `${tops.join(' ')} ${bottoms.join(' ')} Z`
  }

  const linePath = stacks
    .map((s, i) => `${i === 0 ? 'M' : 'L'} ${xAt(i).toFixed(1)} ${yAt(s.total).toFixed(1)}`)
    .join(' ')

  const ticks = [0, 0.5, 1].map((t) => ({
    y: yAt(maxY * t),
    label: formatValue(maxY * t, tickDigits),
  }))

  return (
    <div>
      <div className="overflow-x-auto -mx-1 px-1">
        <svg
          viewBox={`0 0 ${width} ${height}`}
          className="w-full min-w-[280px] h-auto"
          role="img"
          aria-label={ariaLabel}
        >
          {ticks.map((tick) => (
            <g key={tick.label}>
              <line
                x1={pad.left}
                x2={width - pad.right}
                y1={tick.y}
                y2={tick.y}
                stroke="rgb(var(--color-border-rgb))"
                strokeDasharray="3 4"
              />
              <text
                x={pad.left - 6}
                y={tick.y + 3}
                textAnchor="end"
                className="fill-[rgb(var(--color-muted-rgb))]"
                fontSize="10"
              >
                {tick.label}
              </text>
            </g>
          ))}
          {singleDay
            ? keys.map((key, i) => {
                const part = stacks[0]?.parts.find((p) => p.key === key)
                const yTop = yAt(part?.end || 0)
                const yBot = yAt(part?.start || 0)
                const barHeight = Math.max(0, yBot - yTop)
                if (barHeight <= 0) return null
                return (
                  <rect
                    key={key}
                    x={xAt(0) - barWidth / 2}
                    y={yTop}
                    width={barWidth}
                    height={barHeight}
                    fill={chartColor(i)}
                    fillOpacity={0.85}
                  />
                )
              })
            : keys.map((key, i) => (
                <path key={key} d={areaPath(i)} fill={chartColor(i)} fillOpacity={0.55} />
              ))}
          {!singleDay && (
            <path d={linePath} fill="none" stroke="rgb(var(--color-text-rgb))" strokeWidth="1.5" />
          )}
          {stacks.map((s, i) => (
            <g key={s.date}>
              <circle cx={xAt(i)} cy={yAt(s.total)} r="2.5" fill="rgb(var(--color-text-rgb))" />
              <text
                x={xAt(i)}
                y={height - 8}
                textAnchor="middle"
                className="fill-[rgb(var(--color-muted-rgb))]"
                fontSize="10"
              >
                {shortDate(s.date)}
              </text>
              <title>{`${shortDate(s.date)}: ${formatValue(s.total, tickDigits)}`}</title>
            </g>
          ))}
        </svg>
      </div>
      <Legend
        items={keys.map((key, i) => ({
          key,
          label: key === 'other' ? OTHER_SERIES_LABEL[field] || 'Other' : key,
          color: chartColor(i),
        }))}
      />
    </div>
  )
}

export function DualLineChart({ days, empty = 'No daily data yet' }) {
  const rows = days || []
  if (!rows.length) return <p className="text-sm text-muted py-8 text-center">{empty}</p>

  const width = 640
  const height = 200
  const pad = { top: 12, right: 12, bottom: 28, left: 40 }
  const innerW = width - pad.left - pad.right
  const innerH = height - pad.top - pad.bottom
  const n = rows.length
  const xAt = (i) => pad.left + (n <= 1 ? innerW / 2 : (i / (n - 1)) * innerW)
  const maxY = Math.max(
    ...rows.map((d) => Math.max(Number(d.list_price) || 0, Number(d.invoice) || 0)),
    0.01,
  )
  const yAt = (v) => pad.top + innerH - (v / maxY) * innerH
  const pathFor = (field, color) => {
    const d = rows
      .map((row, i) => `${i === 0 ? 'M' : 'L'} ${xAt(i).toFixed(1)} ${yAt(Number(row[field]) || 0).toFixed(1)}`)
      .join(' ')
    return (
      <>
        <path d={d} fill="none" stroke={color} strokeWidth="2" />
        {rows.map((row, i) => (
          <circle
            key={`${field}-${row.date}`}
            cx={xAt(i)}
            cy={yAt(Number(row[field]) || 0)}
            r="3"
            fill={color}
          >
            <title>{`${shortDate(row.date)} ${field}: ${formatUsd(row[field])}`}</title>
          </circle>
        ))}
      </>
    )
  }

  return (
    <div>
      <div className="overflow-x-auto -mx-1 px-1">
        <svg viewBox={`0 0 ${width} ${height}`} className="w-full min-w-[280px] h-auto" role="img" aria-label="AI costs vs invoice">
          {[0, 0.5, 1].map((t) => (
            <g key={t}>
              <line
                x1={pad.left}
                x2={width - pad.right}
                y1={yAt(maxY * t)}
                y2={yAt(maxY * t)}
                stroke="rgb(var(--color-border-rgb))"
                strokeDasharray="3 4"
              />
              <text
                x={pad.left - 6}
                y={yAt(maxY * t) + 3}
                textAnchor="end"
                className="fill-[rgb(var(--color-muted-rgb))]"
                fontSize="10"
              >
                {formatUsd(maxY * t, maxY >= 10 ? 0 : 2)}
              </text>
            </g>
          ))}
          {pathFor('list_price', chartColor(0))}
          {pathFor('invoice', chartColor(1))}
          {rows.map((row, i) => (
            <text
              key={row.date}
              x={xAt(i)}
              y={height - 8}
              textAnchor="middle"
              className="fill-[rgb(var(--color-muted-rgb))]"
              fontSize="10"
            >
              {shortDate(row.date)}
            </text>
          ))}
        </svg>
      </div>
      <Legend
        items={[
          { key: 'list', label: 'AI costs (LLM + Cursor + Tavily)', color: chartColor(0) },
          { key: 'invoice', label: 'GCP invoice', color: chartColor(1) },
        ]}
      />
    </div>
  )
}
