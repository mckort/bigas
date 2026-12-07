import { useCallback, useEffect, useRef, useState } from 'react'
import { fetchCockpitMoney } from '../../lib/api'
import { SettingsButton } from '../AgentSettings'
import ThemeToggle from '../ThemeToggle'
import {
  BarChart,
  DonutChart,
  DualLineChart,
  StackedAreaChart,
  formatUsd,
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

function rangeLabel(ai) {
  if (!ai?.start || !ai?.end) return `Last ${ai?.days || 7} days`
  const start = shortDate(String(ai.start).slice(0, 10))
  const end = shortDate(String(ai.end).slice(0, 10))
  if (!start || !end) return `Last ${ai?.days || 7} days`
  return `${start} – ${end}`
}

export default function SpendDashboard({ onBack, onOpenSettings, onLogout }) {
  const [money, setMoney] = useState(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [seriesDim, setSeriesDim] = useState('by_project')
  const abortRef = useRef(null)

  const load = useCallback(async (refresh = false) => {
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    const { signal } = controller
    setError('')
    if (!refresh) setLoading(true)
    try {
      const res = await fetchCockpitMoney({ refresh, signal })
      if (signal.aborted) return null
      setMoney(res)
      return res
    } catch (err) {
      if (signal.aborted || err?.name === 'AbortError') return null
      setError(err.message || 'Could not load spend')
      return null
    } finally {
      if (!signal.aborted) setLoading(false)
    }
  }, [])

  useEffect(() => {
    // The API rebuilds snapshots that omit projects, areas, or series.
    load(false)
    return () => abortRef.current?.abort()
  }, [load])

  const ai = money?.ai
  const breakdown = ai?.breakdown || {}
  const invoice = breakdown.invoice || {}
  const sharedVmInInvoice =
    (invoice.projects || []).some((p) => p.name === 'SHARED_VM') ||
    (invoice.gcp_projects || []).some((p) => p.name === 'multiple-websites-491407')
  let sharedVmNote = ''
  if (sharedVmInInvoice) {
    sharedVmNote = ' · includes Shared VM'
  } else if (invoice.shared_vm_monitored === true) {
    sharedVmNote = ' · no Shared VM spend in this window (first export rows can take a few hours)'
  }
  const seriesDays = breakdown.series?.days || []
  const change =
    ai?.change_pct == null
      ? null
      : `${ai.change_pct > 0 ? '+' : ''}${ai.change_pct}% vs ${formatUsd(ai.prior_week)} prior ${ai.days || 7}d`

  return (
    <div className="min-h-screen-safe bg-bg text-text flex flex-col mobile-nav-offset">
      <header className="sticky top-0 z-20 border-b border-border bg-bg/95 backdrop-blur px-3 sm:px-4 py-3">
        <div className="max-w-6xl mx-auto flex items-start gap-3 min-w-0">
          <button type="button" onClick={onBack} className="btn-ghost text-sm px-2.5 py-1.5 min-h-[36px] flex-none">
            ← Cockpit
          </button>
          <div className="min-w-0 flex-1">
            <h1 className="font-bold leading-tight truncate">AI and cloud spend</h1>
            <p className="text-[11px] text-muted truncate">{rangeLabel(ai)}</p>
          </div>
          <div className="flex items-center gap-1 flex-none">
            <button type="button" onClick={() => load(true)} className="btn-ghost text-xs px-2.5 py-1.5 min-h-[36px]">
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
        {loading && !ai && <p className="text-sm text-muted text-center py-16">Loading spend…</p>}
        {error && <p className="text-sm text-red-600">{error}</p>}
        {ai && !ai.configured && (
          <p className="text-sm text-muted">
            Add BIGAS_USAGE_PROVIDERS to turn on AI and cloud spend rollups.
          </p>
        )}
        {ai?.error && <p className="text-sm text-red-600">{ai.error}</p>}

        {ai?.configured && !ai.error && (
          <>
            <div className="grid gap-2 grid-cols-2 lg:grid-cols-4">
              <Stat
                label="AI costs"
                value={formatUsd(ai.week)}
                sub={change || 'LLM + Cursor + Tavily'}
                tone={ai.change_pct > 20 ? 'text-red-600 dark:text-red-400' : ''}
              />
              <Stat
                label="GCP invoice"
                value={formatUsd(breakdown.invoice?.amount)}
                sub="Not added to AI costs"
              />
              <Stat
                label="Top project"
                value={(breakdown.projects || [])[0]?.name || '—'}
                sub={(breakdown.projects || [])[0] ? formatUsd(breakdown.projects[0].amount) : 'No board attribution'}
              />
              <Stat
                label="Top area"
                value={(breakdown.areas || [])[0]?.label || '—'}
                sub={(breakdown.areas || [])[0] ? formatUsd(breakdown.areas[0].amount) : 'No area totals'}
              />
            </div>

            <p className="text-[11px] text-muted">
              AI costs are the internal estimate for Cursor, LLM logs, and Tavily. GCP invoice is Cloud Billing
              (about one day lag). Do not add Gemini invoice lines to llm_logs Gemini. Shared VM invoice rows
              come from multiple-websites-491407.gcp_billing (first rows can take a few hours after export).
            </p>

            <div className="grid gap-4 lg:grid-cols-2">
              <Card title="AI costs by board project" hint="Repo / GCP map · BIG = shared ops">
                <DonutChart rows={breakdown.projects} total={ai.week} empty="No project spend yet." />
              </Card>
              <Card title="By area" hint="Engineering, VCFA analysis, search, ops">
                <DonutChart rows={breakdown.areas} total={ai.week} empty="No area spend yet." />
              </Card>
            </div>

            <div className="grid gap-4 lg:grid-cols-2">
              <Card
                title="GCP invoice by board project"
                hint="Cloud Billing · SHARED_VM = multiple-websites-491407"
              >
                <DonutChart
                  rows={breakdown.invoice?.projects}
                  total={breakdown.invoice?.amount}
                  empty="No invoice project totals yet. Shared VM appears after the first export rows land."
                />
              </Card>
              <Card title="GCP invoice by GCP project id" hint="Raw billing project.id">
                <BarChart
                  rows={breakdown.invoice?.gcp_projects}
                  empty="No GCP project invoice rows yet."
                />
              </Card>
            </div>

            <Card
              title="Spend over time"
              hint="Daily spend distribution (AI costs or invoice). Switch the stack below."
            >
              <div className="flex flex-wrap gap-1.5 mb-3" role="tablist" aria-label="Time series dimension">
                {[
                  ['by_project', 'Projects'],
                  ['by_area', 'Areas'],
                  ['by_feature', 'Features'],
                  ['by_app', 'Apps'],
                  ['invoice_by_project', 'Invoice projects'],
                ].map(([id, label]) => (
                  <button
                    key={id}
                    type="button"
                    role="tab"
                    aria-selected={seriesDim === id}
                    onClick={() => setSeriesDim(id)}
                    className={`text-xs px-2.5 py-1.5 rounded-lg min-h-[36px] border ${
                      seriesDim === id
                        ? 'border-accent bg-accent-muted text-accent'
                        : 'border-border text-muted hover:bg-surface'
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <StackedAreaChart days={seriesDays} field={seriesDim} />
            </Card>

            <Card
              title="AI costs vs GCP invoice"
              hint="Two separate meters — do not add them together"
            >
              <DualLineChart days={seriesDays} />
            </Card>

            <div className="grid gap-4 lg:grid-cols-2">
              <Card title="By feature" hint="Top AI cost drivers">
                <BarChart rows={breakdown.features} empty="No feature totals." />
                {breakdown.features_more?.count > 0 && (
                  <p className="text-[11px] text-muted mt-3">
                    +{breakdown.features_more.count} more totaling {formatUsd(breakdown.features_more.amount)}
                  </p>
                )}
              </Card>
              <Card title="By provider" hint="AI cost sources only">
                <BarChart rows={breakdown.providers} empty="No provider totals." />
              </Card>
              <Card title="By product" hint="App that logged the call">
                <BarChart rows={breakdown.apps} empty="No product totals." />
              </Card>
              <Card title="By model tier" hint="Judgment = Pro · helper = Flash">
                <BarChart rows={breakdown.model_tiers} empty="No model-tier totals." />
              </Card>
            </div>

            <Card title="Cloud invoice SKUs" hint="Billed Cloud Billing lines (not added to AI costs)">
              {breakdown.invoice?.amount == null ? (
                <p className="text-sm text-muted">Cloud billing is not set up.</p>
              ) : (
                <>
                  <p className="text-sm mb-3">
                    {formatUsd(breakdown.invoice.amount)} this window
                    {sharedVmNote}
                  </p>
                  <BarChart rows={breakdown.invoice.lines} empty="No invoice lines." />
                </>
              )}
            </Card>

            {breakdown.pull_requests?.length > 0 && (
              <Card title="Largest pull requests" hint="Cursor / review cost attributed to a PR URL">
                <ul className="space-y-2">
                  {breakdown.pull_requests.map((pr) => (
                    <li key={pr.url} className="flex items-baseline gap-3 text-sm min-w-0">
                      <a href={pr.url} target="_blank" rel="noreferrer" className="text-accent truncate flex-1">
                        {pr.url.replace(/^https?:\/\/(www\.)?github\.com\//, '')}
                      </a>
                      <span className="font-medium tabular-nums flex-none">{formatUsd(pr.amount)}</span>
                    </li>
                  ))}
                </ul>
              </Card>
            )}

            {ai.errors?.length > 0 && (
              <p className="text-xs text-red-600">Could not read: {ai.errors.join(', ')}</p>
            )}
          </>
        )}
      </main>
    </div>
  )
}
