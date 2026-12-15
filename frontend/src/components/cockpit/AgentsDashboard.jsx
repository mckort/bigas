import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import { fetchCockpitAgents, fetchCockpitMoney } from '../../lib/api'
import { agentTimeLabel, mergeAgentStatus } from '../../lib/agentStatus'
import { SettingsButton } from '../AgentSettings'
import AgentRunsPanel from '../AgentRunsPanel'
import ThemeToggle from '../ThemeToggle'
import {
  BarChart,
  DonutChart,
  StackedAreaChart,
  formatCount,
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

function rangeLabel(mcp) {
  if (!mcp?.start || !mcp?.end) return `Last ${mcp?.days || 7} days`
  const start = shortDate(String(mcp.start).slice(0, 10))
  const end = shortDate(String(mcp.end).slice(0, 10))
  if (!start || !end) return `Last ${mcp?.days || 7} days`
  return `${start} – ${end}`
}

function latencyLabel(ms) {
  if (ms == null || Number.isNaN(Number(ms))) return '—'
  const n = Number(ms)
  if (n >= 1000) return `${(n / 1000).toFixed(1)}s`
  return `${Math.round(n)}ms`
}

function ago(ts) {
  if (ts == null || ts === '') return 'never'
  let parsed
  if (typeof ts === 'number') {
    parsed = ts < 1e11 ? ts * 1000 : ts
  } else if (typeof ts === 'string' && /^-?\d+(\.\d+)?$/.test(ts.trim())) {
    const n = Number(ts.trim())
    parsed = n < 1e11 ? n * 1000 : n
  } else {
    parsed = Date.parse(ts)
  }
  if (Number.isNaN(parsed)) return 'never'
  const s = Math.max(0, Math.round((Date.now() - parsed) / 1000))
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  if (s < 86400) return `${Math.round(s / 3600)} h ago`
  return `${Math.round(s / 86400)} d ago`
}

function pctLabel(value) {
  if (value == null || value === '' || Number.isNaN(Number(value))) return '—'
  return `${Number(value).toFixed(Number(value) % 1 ? 1 : 0)}%`
}

function autonomyTone(pct) {
  if (pct == null || pct === '' || Number.isNaN(Number(pct))) return ''
  const n = Number(pct)
  if (n >= 100) return 'text-emerald-700 dark:text-emerald-300'
  if (n >= 70) return 'text-sky-700 dark:text-sky-300'
  if (n >= 40) return 'text-amber-700 dark:text-amber-300'
  return 'text-red-700 dark:text-red-400'
}

function AutonomyMeter({ label, value, hint }) {
  const pct =
    value == null || value === '' || Number.isNaN(Number(value))
      ? null
      : Math.max(0, Math.min(100, Number(value)))
  return (
    <div className="min-w-0">
      <div className="flex items-baseline justify-between gap-2 mb-1">
        <span className="text-[11px] text-muted truncate">{label}</span>
        <span className={`text-sm font-semibold tabular-nums flex-none ${autonomyTone(pct)}`}>
          {pctLabel(pct)}
        </span>
      </div>
      <div className="h-1.5 rounded-full bg-surface-muted overflow-hidden" aria-hidden>
        <div
          className="h-full rounded-full bg-accent transition-[width] duration-300"
          style={{ width: `${pct == null ? 0 : pct}%` }}
        />
      </div>
      {hint ? <p className="text-[10px] text-muted mt-1 truncate">{hint}</p> : null}
    </div>
  )
}

function gapLabels(project) {
  const gaps = (project.steps || []).filter((s) => !s.ready).map((s) => s.label)
  const shown = gaps.slice(0, 3)
  const extra = gaps.length - shown.length
  if (extra > 0) shown.push(`+${extra} more`)
  return shown
}

function AutonomyProjectCard({ project, selected, onSelect }) {
  const blockers = gapLabels(project)
  const okr = project.okr || {}
  const autonomy = project.autonomy_pct ?? project.readiness_pct
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={selected}
      className={`rounded-xl border p-3.5 text-left min-w-0 min-h-[36px] transition-colors ${
        selected
          ? 'border-accent bg-accent-muted/40'
          : 'border-border bg-elevated hover:bg-surface'
      }`}
    >
      <div className="flex items-start gap-2 min-w-0">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="font-semibold text-sm truncate">{project.project_key}</span>
            {project.pilot ? (
              <span className="text-[10px] font-semibold uppercase tracking-wide rounded px-1.5 py-px bg-accent-muted text-accent">
                Pilot
              </span>
            ) : null}
          </div>
          {project.name && project.name !== project.project_key ? (
            <p className="text-[11px] text-muted truncate mt-0.5">{project.name}</p>
          ) : null}
        </div>
        <p className={`text-2xl font-semibold tabular-nums leading-none flex-none ${autonomyTone(autonomy)}`}>
          {pctLabel(autonomy)}
        </p>
      </div>

      <div className="mt-3">
        <div className="h-1.5 rounded-full bg-surface-muted overflow-hidden" aria-hidden>
          <div
            className="h-full rounded-full bg-accent"
            style={{ width: `${Math.max(0, Math.min(100, Number(autonomy) || 0))}%` }}
          />
        </div>
      </div>

      <p className="text-[11px] text-muted mt-2">
        Ready {pctLabel(project.readiness_pct)}
        {' · '}
        Observed AI {pctLabel(project.observed_pct ?? project.realized_pct)}
      </p>
      <p className="text-[11px] text-muted mt-0.5">
        {okr.approved ? 'OKRs approved' : okr.proposed ? 'OKRs pending' : 'No OKRs'}
        {blockers.length
          ? ` · Gaps: ${blockers.join(', ')}`
          : ` · ${project.ready_steps}/${project.total_steps} steps`}
      </p>
    </button>
  )
}

function AutonomyProjectDetail({ project, className = '' }) {
  if (!project) return null
  const autonomy = project.autonomy_pct ?? project.readiness_pct
  return (
    <div className={`rounded-xl border border-border bg-surface/40 p-3.5 space-y-3 min-w-0 ${className}`}>
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h3 className="text-sm font-semibold">
          {project.project_key}
          {project.name && project.name !== project.project_key ? (
            <span className="text-muted font-normal"> · {project.name}</span>
          ) : null}
        </h3>
        <span className={`text-sm font-semibold tabular-nums ${autonomyTone(autonomy)}`}>
          Autonomy {pctLabel(autonomy)}
        </span>
      </div>

      <div className="grid gap-3 sm:grid-cols-3">
        <AutonomyMeter
          label="Autonomy"
          value={autonomy}
          hint="Gaps count as 0%; ready steps average in"
        />
        <AutonomyMeter
          label="Capability ready"
          value={project.readiness_pct}
          hint={`${project.ready_steps}/${project.total_steps} post-OKR steps`}
        />
        <AutonomyMeter
          label="Observed work by AI"
          value={project.observed_pct ?? project.realized_pct}
          hint={
            project.agent_events || project.human_events
              ? `${formatCount(project.agent_events)} agent · ${formatCount(project.human_events)} human — only steps with traffic`
              : 'No scored events in this window'
          }
        />
      </div>

      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-[10px] uppercase tracking-wider text-muted">
              <th className="py-1 pr-2 font-semibold">Step</th>
              <th className="py-1 pr-2 font-semibold">Ready</th>
              <th className="py-1 pr-2 font-semibold">AI / human</th>
              <th className="py-1 font-semibold">Score</th>
            </tr>
          </thead>
          <tbody>
            {(project.steps || []).map((step) => (
              <tr key={step.id} className="border-t border-border align-top">
                <td className="py-1.5 pr-2 min-w-0">
                  <p className="font-medium">{step.label}</p>
                  {!step.ready && step.blocker ? (
                    <p className="text-[10px] text-amber-700 dark:text-amber-300 mt-0.5">{step.blocker}</p>
                  ) : (
                    <p className="text-[10px] text-muted mt-0.5">{step.description}</p>
                  )}
                </td>
                <td className="py-1.5 pr-2 whitespace-nowrap">
                  {step.ready ? (
                    <span className="text-emerald-700 dark:text-emerald-300">Yes</span>
                  ) : (
                    <span className="text-amber-700 dark:text-amber-300">No</span>
                  )}
                </td>
                <td className="py-1.5 pr-2 tabular-nums text-muted whitespace-nowrap">
                  {formatCount(step.agent_events)} / {formatCount(step.human_events)}
                </td>
                <td className={`py-1.5 tabular-nums ${autonomyTone(step.autonomy_pct ?? step.realized_pct)}`}>
                  {pctLabel(step.autonomy_pct ?? step.realized_pct)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {(project.by_agent || []).length > 0 && (
        <div>
          <p className="text-[10px] uppercase tracking-wider text-muted font-semibold mb-1.5">By agent</p>
          <ul className="space-y-1">
            {project.by_agent.map((agent) => (
              <li
                key={agent.id}
                className="flex items-center gap-2 text-xs border-t border-border first:border-0 pt-1.5 first:pt-0"
              >
                <span className="font-medium truncate min-w-0">{agent.label || agent.id}</span>
                <span className="text-muted tabular-nums ml-auto flex-none">
                  {formatCount(agent.events)}
                  {agent.share_pct != null ? ` · ${pctLabel(agent.share_pct)}` : ''}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}

const LEVEL_STYLE = {
  look: 'bg-sky-500/15 text-sky-700 dark:text-sky-300',
  propose: 'bg-violet-500/15 text-violet-700 dark:text-violet-300',
  operate: 'bg-amber-500/15 text-amber-700 dark:text-amber-300',
}

export default function AgentsDashboard({ onBack, onOpenSettings, onLogout }) {
  const [dash, setDash] = useState(null)
  const [money, setMoney] = useState(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [seriesDim, setSeriesDim] = useState('by_status')
  const [runsAgent, setRunsAgent] = useState('')
  // null = not chosen yet (open the pilot on first load). '' = user collapsed.
  const [openProject, setOpenProject] = useState(null)
  const abortRef = useRef(null)

  const load = useCallback(async () => {
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    const { signal } = controller
    setError('')
    setLoading(true)
    try {
      const [agentsRes, moneyRes] = await Promise.all([
        fetchCockpitAgents({ days: 7, signal }),
        fetchCockpitMoney({ signal }).catch(() => null),
      ])
      if (signal.aborted) return null
      setDash(agentsRes)
      if (moneyRes) setMoney(moneyRes)
      const pilot = agentsRes?.autonomy?.pilot_project
      const projects = agentsRes?.autonomy?.projects || []
      const preferred =
        projects.find((p) => p.pilot)?.project_key ||
        projects.find((p) => p.project_key === pilot)?.project_key ||
        projects[0]?.project_key ||
        ''
      setOpenProject((current) => (current == null ? preferred : current))
      return agentsRes
    } catch (err) {
      if (signal.aborted || err?.name === 'AbortError') return null
      setError(err.message || 'Could not load agents dashboard')
      return null
    } finally {
      if (!signal.aborted) setLoading(false)
    }
  }, [])

  useEffect(() => {
    load()
    return () => abortRef.current?.abort()
  }, [load])

  const mcp = dash?.mcp
  const gateway = dash?.gateway
  const autonomy = dash?.autonomy
  const totals = mcp?.totals || {}
  const agentRows = mergeAgentStatus(null, money)
  const outsideAgents = gateway?.agents || []
  const autonomyProjects = autonomy?.projects || []
  const autonomyTotals = autonomy?.totals || {}
  const selectedAutonomy =
    autonomyProjects.find((p) => p.project_key === openProject) || autonomyProjects[0] || null

  return (
    <div className="min-h-screen-safe bg-bg text-text flex flex-col mobile-nav-offset">
      <header className="sticky top-0 z-20 border-b border-border bg-bg/95 backdrop-blur px-3 sm:px-4 py-3">
        <div className="max-w-6xl mx-auto flex items-start gap-3 min-w-0">
          <button type="button" onClick={onBack} className="btn-ghost text-sm px-2.5 py-1.5 min-h-[36px] flex-none">
            ← Cockpit
          </button>
          <div className="min-w-0 flex-1">
            <h1 className="font-bold leading-tight truncate">Agents</h1>
            <p className="text-[11px] text-muted truncate">{rangeLabel(mcp)}</p>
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
        {loading && !dash && <p className="text-sm text-muted text-center py-16">Loading agents…</p>}
        {error && <p className="text-sm text-red-600">{error}</p>}

        {dash && (
          <>
            <div className="grid gap-2 grid-cols-2 lg:grid-cols-4">
              <Stat
                label="Portfolio autonomy"
                value={pctLabel(autonomyTotals.autonomy_pct ?? autonomyTotals.readiness_pct)}
                sub={
                  autonomy?.pilot_project
                    ? `Pilot ${autonomy.pilot_project} · gaps count as 0%`
                    : 'Gaps count as 0%'
                }
                tone={autonomyTone(autonomyTotals.autonomy_pct ?? autonomyTotals.readiness_pct)}
              />
              <Stat
                label="Observed work by AI"
                value={pctLabel(autonomyTotals.observed_pct ?? autonomyTotals.realized_pct)}
                sub={
                  autonomyTotals.agent_events || autonomyTotals.human_events
                    ? `${formatCount(autonomyTotals.agent_events)} agent · ${formatCount(autonomyTotals.human_events)} human`
                    : 'Only steps with traffic'
                }
                tone={autonomyTone(autonomyTotals.observed_pct ?? autonomyTotals.realized_pct)}
              />
              <Stat
                label="MCP tool calls"
                value={formatCount(totals.tool_calls)}
                sub={
                  totals.error_rate_pct == null
                    ? `${formatCount(totals.initializes)} connects`
                    : `${totals.error_rate_pct}% error rate`
                }
                tone={totals.error_rate_pct > 10 ? 'text-red-600 dark:text-red-400' : ''}
              />
              <Stat
                label="Outside agents"
                value={gateway?.enabled ? formatCount(outsideAgents.length) : 'Off'}
                sub={
                  !gateway?.enabled
                    ? 'Agent gateway is off'
                    : gateway.paused
                      ? 'Gateway paused'
                      : gateway.pending_approvals
                        ? `${gateway.pending_approvals} awaiting approval`
                        : 'Look · Propose · Operate'
                }
                tone={gateway?.paused ? 'text-amber-700 dark:text-amber-300' : ''}
              />
            </div>

            <Card
              title="Autonomy by project"
              hint="Big number = autonomy after OKR approval (missing steps = 0). Observed AI is only among events that actually ran — deploy you still do by hand does not inflate it."
            >
              {autonomy?.error && <p className="text-sm text-red-600 mb-2">{autonomy.error}</p>}
              {autonomy?.manual_gate && (
                <p className="text-[11px] text-muted mb-3">
                  Manual gate: {autonomy.manual_gate.label}. {autonomy.manual_gate.description}
                </p>
              )}
              {autonomy?.truncated && (
                <p className="text-[11px] text-muted mb-3">
                  Showing the newest {formatCount(autonomy.receipt_scan_cap || 0)} gateway receipts
                  in this window. Older runs are omitted, so Observed work by AI and Autonomy may be low.
                </p>
              )}
              {autonomyProjects.length === 0 ? (
                <p className="text-sm text-muted">No project boards yet.</p>
              ) : (
                <>
                  <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                    {autonomyProjects.map((project) => (
                      <Fragment key={project.project_key}>
                        <AutonomyProjectCard
                          project={project}
                          selected={selectedAutonomy?.project_key === project.project_key}
                          onSelect={() => setOpenProject(project.project_key)}
                        />
                        {selectedAutonomy?.project_key === project.project_key ? (
                          <AutonomyProjectDetail project={project} className="sm:hidden" />
                        ) : null}
                      </Fragment>
                    ))}
                  </div>
                  <AutonomyProjectDetail project={selectedAutonomy} className="mt-3 hidden sm:block" />
                </>
              )}
            </Card>

            {mcp?.hint && <p className="text-[11px] text-muted">{mcp.hint}</p>}
            {mcp?.error && <p className="text-sm text-red-600">{mcp.error}</p>}
            {mcp?.truncated && (
              <p className="text-[11px] text-muted">
                Showing the newest {formatCount(5000)} stored events in this window.
              </p>
            )}
            {!mcp?.enabled && (
              <p className="text-sm text-muted">MCP analytics is off. Set BIGAS_MCP_ANALYTICS_ENABLED=on.</p>
            )}

            <div className="grid gap-4 lg:grid-cols-2">
              <Card title="MCP calls by status" hint="Success, errors, and missing capabilities">
                <DonutChart
                  rows={mcp?.by_status}
                  total={totals.events}
                  formatValue={formatCount}
                  centerLabel="events"
                  ariaLabel="MCP calls by status"
                  empty="No MCP events in this window."
                />
              </Card>
              <Card title="By client harness" hint="From MCP initialize clientInfo or User-Agent">
                <DonutChart
                  rows={mcp?.by_harness}
                  total={totals.events}
                  formatValue={formatCount}
                  centerLabel="events"
                  ariaLabel="MCP calls by harness"
                  empty="No harness breakdown yet."
                />
              </Card>
            </div>

            <Card title="MCP traffic over time" hint="Daily event counts. Switch the stack below.">
              <div className="flex flex-wrap gap-1.5 mb-3" role="tablist" aria-label="Time series dimension">
                {[
                  ['by_status', 'Status'],
                  ['by_harness', 'Harness'],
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
              <StackedAreaChart
                days={mcp?.series?.days}
                field={seriesDim}
                formatValue={formatCount}
                ariaLabel="MCP calls over time"
                empty="No daily MCP traffic yet."
              />
            </Card>

            <div className="grid gap-4 lg:grid-cols-2">
              <Card title="Top tools" hint="Most called MCP tools">
                <BarChart
                  rows={mcp?.by_tool}
                  formatValue={formatCount}
                  showCalls={false}
                  empty="No tool calls yet."
                />
              </Card>
              <Card title="Missing capabilities" hint="Tools or methods agents tried that Bigas does not expose">
                <BarChart
                  rows={mcp?.missing_tools}
                  formatValue={formatCount}
                  showCalls={false}
                  empty="No missing-capability attempts."
                />
              </Card>
            </div>

            {(mcp?.recent_errors || []).length > 0 && (
              <Card title="Recent errors & missing tools" hint="Newest first">
                <ul className="space-y-2">
                  {mcp.recent_errors.map((row, i) => (
                    <li
                      key={`${row.timestamp || 'no-time'}-${row.tool_name || 'unknown'}-${row.status || ''}-${row.agent_id || ''}-${i}`}
                      className="flex flex-col sm:flex-row sm:items-baseline gap-1 sm:gap-3 text-sm min-w-0 border-t border-border first:border-0 pt-2 first:pt-0"
                    >
                      <span className="text-[11px] text-muted tabular-nums flex-none">
                        {row.timestamp ? shortDate(String(row.timestamp).slice(0, 10)) : '—'}
                      </span>
                      <span className="font-medium truncate min-w-0">{row.tool_name || '—'}</span>
                      <span className="text-xs text-muted truncate min-w-0 sm:ml-auto">
                        {row.status}
                        {row.error_message ? ` · ${row.error_message}` : ''}
                        {row.harness ? ` · ${row.harness}` : ''}
                      </span>
                    </li>
                  ))}
                </ul>
              </Card>
            )}

            <Card
              title="Internal agents, 7 days"
              hint="Research / Design / Implement cycle and list-price cost from AI spend"
            >
              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead>
                    <tr className="text-left text-[10px] uppercase tracking-wider text-muted">
                      <th className="py-1 pr-2 font-semibold">Agent</th>
                      <th className="py-1 pr-2 font-semibold">Avg time</th>
                      <th className="py-1 pr-2 font-semibold">Cost</th>
                      <th className="py-1 font-semibold">$/call</th>
                    </tr>
                  </thead>
                  <tbody>
                    {agentRows.map((row) => (
                      <tr key={row.id} className="border-t border-border">
                        <td className="py-1.5 pr-2 font-medium">{row.label}</td>
                        <td className="py-1.5 pr-2 text-muted">{agentTimeLabel(row) || '—'}</td>
                        <td className="py-1.5 pr-2 tabular-nums">
                          {row.cost_usd == null ? '—' : formatUsd(row.cost_usd)}
                        </td>
                        <td className="py-1.5 tabular-nums text-muted">
                          {row.cost_per_call == null ? '—' : formatUsd(row.cost_per_call)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>

            <Card
              title="Outside agents"
              hint="Connect and edit policies on the main Cockpit page under Outside agents"
            >
              {!gateway?.enabled ? (
                <p className="text-sm text-muted">The agent gateway is off.</p>
              ) : outsideAgents.length === 0 ? (
                <p className="text-sm text-muted">No outside agents connected yet.</p>
              ) : (
                <ul className="space-y-2">
                  {outsideAgents.map((agent) => (
                    <li
                      key={agent.id}
                      className="flex flex-wrap items-center gap-2 border-t border-border first:border-0 pt-2 first:pt-0 min-w-0"
                    >
                      <button
                        type="button"
                        className="font-medium text-sm truncate text-left hover:text-accent"
                        onClick={() => setRunsAgent((current) => (current === agent.id ? '' : agent.id))}
                      >
                        {agent.name || agent.id}
                      </button>
                      <span
                        className={`text-[11px] font-semibold rounded px-1.5 py-px ${
                          LEVEL_STYLE[agent.level] || 'bg-surface-muted text-muted'
                        }`}
                      >
                        {agent.level_label || agent.level}
                      </span>
                      <span className="text-[11px] text-muted ml-auto">
                        last active {ago(agent.last_used_at)}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
              {gateway?.enabled && (
                <div className="mt-4">
                  <h3 className="text-[11px] uppercase tracking-wider text-muted font-semibold mb-2">
                    Agent runs
                  </h3>
                  <AgentRunsPanel
                    embedded
                    agents={outsideAgents}
                    initialAgent={runsAgent}
                    onAgentChange={setRunsAgent}
                  />
                </div>
              )}
            </Card>
          </>
        )}
      </main>
    </div>
  )
}
