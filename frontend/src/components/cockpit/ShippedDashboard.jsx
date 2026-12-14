import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { fetchCockpitShipped } from '../../lib/api'
import { isActor } from '../../lib/actors'
import { formatHours } from '../../lib/cycleTime'
import ActorBadge from '../ActorBadge'
import { SettingsButton } from '../AgentSettings'
import ThemeToggle from '../ThemeToggle'
import {
  BarChart,
  DonutChart,
  StackedAreaChart,
  formatCount,
  shortDate,
} from './SpendCharts'

function Card({ title, hint, children }) {
  return (
    <section className="rounded-xl border border-border bg-elevated p-3.5 sm:p-4 min-w-0">
      <div className="mb-3 min-w-0">
        <h2 className="text-sm font-semibold">{title}</h2>
        {hint && <p className="text-[11px] text-muted mt-0.5">{hint}</p>}
      </div>
      {children}
    </section>
  )
}

function Stat({ label, value, sub, tone = '' }) {
  return (
    <div className="rounded-xl border border-border bg-elevated px-3.5 py-3 min-w-0">
      <p className="text-[11px] text-muted truncate">{label}</p>
      <p className={`text-xl font-semibold tabular-nums truncate ${tone}`}>{value}</p>
      {sub && <p className="text-[11px] text-muted truncate mt-0.5">{sub}</p>}
    </div>
  )
}

function rangeLabel(dash) {
  if (!dash?.start || !dash?.end) return `Last ${dash?.days || 7} days`
  const start = shortDate(String(dash.start).slice(0, 10))
  const end = shortDate(String(dash.end).slice(0, 10))
  if (!start || !end) return `Last ${dash?.days || 7} days`
  return `${start} – ${end}`
}

function shortWhen(iso) {
  if (!iso) return ''
  const d = Date.parse(iso)
  if (Number.isNaN(d)) return ''
  return new Date(d).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })
}

function releaseLabel(item) {
  if (!item) return ''
  return `${item.project_key || ''} ${item.name || ''}`.trim()
}

function assigneeKind(assignee) {
  if (!assignee || typeof assignee !== 'object') return 'Unassigned'
  if (assignee.type === 'agent') return 'AI'
  if (assignee.type === 'human') return 'Human'
  return 'Unassigned'
}

function Chip({ active, children, onClick }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={`text-xs px-2.5 py-1.5 rounded-lg min-h-[36px] border ${
        active
          ? 'border-accent bg-accent-muted text-accent'
          : 'border-border text-muted hover:bg-surface'
      }`}
    >
      {children}
    </button>
  )
}

export default function ShippedDashboard({ onBack, onOpenSettings, onLogout, onOpenCard }) {
  const [dash, setDash] = useState(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [seriesDim, setSeriesDim] = useState('by_project')
  const [projectFilter, setProjectFilter] = useState('')
  const [kindFilter, setKindFilter] = useState('')
  const abortRef = useRef(null)

  const load = useCallback(async () => {
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    const { signal } = controller
    setError('')
    setLoading(true)
    try {
      const res = await fetchCockpitShipped({ days: 7, signal })
      if (signal.aborted) return null
      setDash(res)
      return res
    } catch (err) {
      if (signal.aborted || err?.name === 'AbortError') return null
      setError(err.message || 'Could not load shipped cards')
      return null
    } finally {
      if (!signal.aborted) setLoading(false)
    }
  }, [])

  useEffect(() => {
    load()
    return () => abortRef.current?.abort()
  }, [load])

  const cards = useMemo(() => {
    const rows = Array.isArray(dash?.cards) ? dash.cards : []
    return rows.filter((card) => {
      if (projectFilter && card.project_key !== projectFilter) return false
      if (kindFilter && assigneeKind(card.assignee) !== kindFilter) return false
      return true
    })
  }, [dash?.cards, projectFilter, kindFilter])

  const projects = useMemo(() => {
    const keys = new Set()
    for (const card of dash?.cards || []) {
      if (card.project_key) keys.add(card.project_key)
    }
    return [...keys].sort()
  }, [dash?.cards])

  const change =
    dash?.change_pct == null
      ? null
      : `${dash.change_pct > 0 ? '+' : ''}${dash.change_pct}% vs ${formatCount(dash.shipped_prior)} prior ${dash.days || 7}d`

  const medianMerge = formatHours(dash?.median_hours_to_merge)
  const medianPr = formatHours(dash?.median_hours_to_pr)

  return (
    <div className="min-h-screen-safe bg-bg text-text flex flex-col mobile-nav-offset">
      <header className="sticky top-0 z-20 border-b border-border bg-bg/95 backdrop-blur px-3 sm:px-4 py-3">
        <div className="max-w-6xl mx-auto flex items-start gap-3 min-w-0">
          <button type="button" onClick={onBack} className="btn-ghost text-sm px-2.5 py-1.5 min-h-[36px] flex-none">
            ← Cockpit
          </button>
          <div className="min-w-0 flex-1">
            <h1 className="font-bold leading-tight truncate">Cards shipped</h1>
            <p className="text-[11px] text-muted truncate">{rangeLabel(dash)}</p>
          </div>
          <div className="flex items-center gap-1 flex-none">
            <button type="button" onClick={() => load()} className="btn-ghost text-xs px-2.5 py-1.5 min-h-[36px]">
              Refresh
            </button>
            <ThemeToggle />
            {onOpenSettings && <SettingsButton onClick={onOpenSettings} />}
            {onLogout && (
              <button type="button" onClick={onLogout} className="btn-ghost text-xs px-2.5 py-1.5 min-h-[36px] hidden sm:inline">
                Log out
              </button>
            )}
          </div>
        </div>
      </header>

      <main className="flex-1 w-full max-w-6xl mx-auto px-3 sm:px-4 py-4 sm:py-6 space-y-4">
        {loading && !dash && <p className="text-sm text-muted text-center py-16">Loading shipped cards…</p>}
        {error && <p className="text-sm text-red-600">{error}</p>}

        {dash && (
          <>
            <div className="grid gap-2 grid-cols-2 lg:grid-cols-4">
              <Stat
                label="Total shipped"
                value={formatCount(dash.shipped)}
                sub={change || 'Done or Final approval'}
                tone={dash.change_pct != null && dash.change_pct < -20 ? 'text-red-600 dark:text-red-400' : ''}
              />
              <Stat
                label="AI share"
                value={dash.ai_share_pct == null ? '—' : `${dash.ai_share_pct}%`}
                sub={`${formatCount(dash.shipped_agent)} AI · ${formatCount(dash.shipped_human)} human · ${formatCount(dash.shipped_unassigned)} unassigned`}
              />
              <Stat
                label="Median to merge"
                value={medianMerge || '—'}
                sub={
                  dash.cycle_sample_count
                    ? `${formatCount(dash.cycle_sample_count)} cards with PR merge stamps`
                    : 'No merge stamps in this window'
                }
              />
              <Stat
                label="Top project"
                value={(dash.by_project || [])[0]?.name || '—'}
                sub={
                  (dash.by_project || [])[0]
                    ? `${formatCount(dash.by_project[0].amount)} card${
                        Number(dash.by_project[0].amount) === 1 ? '' : 's'
                      }`
                    : 'Nothing shipped yet'
                }
              />
            </div>

            <p className="text-[11px] text-muted">
              Counted when a card is in Done or Final approval and was last updated in this window.
              Unassigned means no human or AI assignee on the card when it shipped.
              {medianPr ? ` Median time to open a PR: ${medianPr}.` : ''}
            </p>

            <div className="grid gap-4 lg:grid-cols-2">
              <Card title="By board project" hint="Where throughput landed">
                <DonutChart
                  rows={dash.by_project}
                  total={dash.shipped}
                  formatValue={formatCount}
                  centerLabel="cards"
                  ariaLabel="Shipped cards by project"
                  empty="No shipped cards yet."
                />
              </Card>
              <Card title="Human · AI · Unassigned" hint="Assignee type on the shipped card">
                <DonutChart
                  rows={dash.by_kind}
                  total={dash.shipped}
                  formatValue={formatCount}
                  centerLabel="cards"
                  ariaLabel="Shipped cards by assignee kind"
                  empty="No shipped cards yet."
                />
              </Card>
            </div>

            <div className="grid gap-4 lg:grid-cols-2">
              <Card title="By assignee" hint="Who the card was assigned to">
                <BarChart
                  rows={dash.by_assignee}
                  formatValue={formatCount}
                  showCalls={false}
                  empty="No assignees in this window."
                />
              </Card>
              <Card title="By reporter" hint="Who filed the card">
                <BarChart
                  rows={dash.by_reporter}
                  formatValue={formatCount}
                  showCalls={false}
                  empty="No reporters in this window."
                />
              </Card>
            </div>

            <Card title="Shipped over time" hint="Daily card counts. Switch the stack below.">
              <div className="flex flex-wrap gap-1.5 mb-3" role="tablist" aria-label="Time series dimension">
                {[
                  ['by_project', 'Projects'],
                  ['by_kind', 'Human / AI'],
                ].map(([id, label]) => (
                  <Chip key={id} active={seriesDim === id} onClick={() => setSeriesDim(id)}>
                    {label}
                  </Chip>
                ))}
              </div>
              <StackedAreaChart
                days={dash.series?.days}
                field={seriesDim}
                formatValue={formatCount}
                ariaLabel="Shipped cards over time"
                empty="No daily shipped cards yet."
              />
            </Card>

            <div className="grid gap-4 lg:grid-cols-2">
              <Card title="By status" hint="Still in Final approval vs fully Done">
                <DonutChart
                  rows={dash.by_status}
                  total={dash.shipped}
                  formatValue={formatCount}
                  centerLabel="cards"
                  ariaLabel="Shipped cards by status"
                  empty="No status breakdown."
                />
              </Card>
              <Card title="Releases this window" hint="Version cuts with released_at in range">
                {(dash.releases || []).length === 0 ? (
                  <p className="text-sm text-muted py-8 text-center">No releases in this window.</p>
                ) : (
                  <ul className="space-y-2">
                    {dash.releases.map((item) => {
                      const count = Array.isArray(item.issues) ? item.issues.length : null
                      return (
                        <li
                          key={`${item.project_key}-${item.name}-${item.released_at}`}
                          className="flex items-baseline gap-2 text-sm border-t border-border first:border-0 pt-2 first:pt-0 min-w-0"
                        >
                          <span className="font-medium truncate">{releaseLabel(item)}</span>
                          <span className="text-[11px] text-muted flex-none">
                            {count == null ? '' : `${count} card${count === 1 ? '' : 's'}`}
                          </span>
                          <span className="text-[11px] text-muted ml-auto flex-none">
                            {shortWhen(item.released_at)}
                          </span>
                        </li>
                      )
                    })}
                  </ul>
                )}
              </Card>
            </div>

            <Card
              title="Card feed"
              hint={
                projectFilter || kindFilter
                  ? `Showing ${formatCount(cards.length)} of ${formatCount(dash.shipped)} after filters`
                  : 'Newest first · click a card to open the board'
              }
            >
              <div className="flex flex-wrap gap-1.5 mb-3">
                <Chip active={!projectFilter} onClick={() => setProjectFilter('')}>
                  All projects
                </Chip>
                {projects.map((key) => (
                  <Chip key={key} active={projectFilter === key} onClick={() => setProjectFilter(key)}>
                    {key}
                  </Chip>
                ))}
              </div>
              <div className="flex flex-wrap gap-1.5 mb-3">
                {[
                  ['', 'All assignees'],
                  ['Human', 'Human'],
                  ['AI', 'AI'],
                  ['Unassigned', 'Unassigned'],
                ].map(([id, label]) => (
                  <Chip key={id || 'all-kind'} active={kindFilter === id} onClick={() => setKindFilter(id)}>
                    {label}
                  </Chip>
                ))}
              </div>
              {cards.length === 0 ? (
                <p className="text-sm text-muted py-6 text-center">No cards match these filters.</p>
              ) : (
                <ul className="divide-y divide-border">
                  {cards.map((card) => (
                    <li key={card.key || `${card.title}-${card.shipped_at || card.updated_at}`} className="py-2">
                      <button
                        type="button"
                        disabled={!card.key}
                        onClick={() => onOpenCard?.(card)}
                        className="w-full text-left rounded px-1 -mx-1 hover:bg-surface disabled:cursor-default space-y-1"
                      >
                        <div className="flex gap-2 items-baseline min-w-0">
                          <span className="font-mono text-xs flex-none">{card.key}</span>
                          <span className="text-sm truncate flex-1">{card.title || 'Untitled'}</span>
                          <span className="text-[11px] text-muted flex-none">
                            {shortWhen(card.shipped_at || card.updated_at)}
                          </span>
                        </div>
                        <div className="flex flex-wrap gap-2 items-center">
                          {card.project_key && (
                            <span className="text-[11px] text-muted">{card.project_key}</span>
                          )}
                          {assigneeKind(card.assignee) === 'Unassigned' ? (
                            <span className="text-[11px] text-muted">Unassigned</span>
                          ) : (
                            <ActorBadge actor={card.assignee} compact />
                          )}
                          {isActor(card.reporter) && (
                            <>
                              <span className="text-[11px] text-muted">from</span>
                              <ActorBadge actor={card.reporter} compact />
                            </>
                          )}
                        </div>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          </>
        )}
      </main>
    </div>
  )
}
