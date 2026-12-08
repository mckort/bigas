import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { fetchGatewayAudit } from '../lib/api'
import {
  DECISIONS,
  EXEC_STATUSES,
  decisionBadgeClass,
  execStatusBadgeClass,
  formatAuditTime,
} from '../lib/gatewayAudit'
import PanelFilters from './PanelFilters'

const TEXT_FILTER_DEBOUNCE_MS = 300

function Badge({ text, className }) {
  if (!text) return <span className="text-muted">—</span>
  return (
    <span className={`text-[10px] font-semibold rounded-full px-2 py-0.5 whitespace-nowrap ${className}`}>
      {text}
    </span>
  )
}

function AuditDetail({ row, onCopy }) {
  if (!row) return null
  const scope = [row.project_key, row.service].filter(Boolean).join(' · ') || '—'
  const fields = [
    ['Time', formatAuditTime(row.ts)],
    [
      'Agent',
      row.agent_name && row.agent_name !== row.agent_id
        ? `${row.agent_name} (${row.agent_id})`
        : (row.agent_name || row.agent_id || '—'),
    ],
    ['Tool', row.tool],
    ['Project / service', scope],
    ['Tier', row.tier || '—'],
    ['Access level', row.access_level || '—'],
    ['Decision', row.decision || '—'],
    ['Code', row.code || '—'],
    ['HTTP status', row.status == null ? '—' : String(row.status)],
    ['Execution', row.exec_status || '—'],
    ['Duration (ms)', row.ms == null ? '—' : String(row.ms)],
    ['Approval id', row.approval_id || '—'],
    ['Argument keys', (row.args || []).length ? row.args.join(', ') : '—'],
  ]
  return (
    <div className="space-y-4 text-sm">
      <p className="text-xs text-muted">
        Policy checks and execution outcomes for outside agents. Entries older than 7 days are deleted; argument values
        are not stored.
      </p>
      <dl className="grid gap-2">
        {fields.map(([label, value]) => (
          <div key={label} className="grid grid-cols-1 sm:grid-cols-[10rem_1fr] gap-1">
            <dt className="text-muted text-xs uppercase tracking-wide">{label}</dt>
            <dd className="break-words font-mono text-xs sm:text-sm">{value}</dd>
          </div>
        ))}
      </dl>
      <button type="button" className="btn-secondary min-h-[44px] w-full sm:w-auto" onClick={() => onCopy(row)}>
        Copy as JSON
      </button>
    </div>
  )
}

export default function AuditLogPanel({ Section, Drawer, mobileTab, agents = [], showToast, gatewayEnabled }) {
  const [items, setItems] = useState([])
  const [loading, setLoading] = useState(true)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState('')
  const [agentId, setAgentId] = useState('')
  const [decision, setDecision] = useState('')
  const [execStatus, setExecStatus] = useState('')
  const [projectKeyInput, setProjectKeyInput] = useState('')
  const [serviceInput, setServiceInput] = useState('')
  const [projectKey, setProjectKey] = useState('')
  const [service, setService] = useState('')
  const [nextCursor, setNextCursor] = useState(null)
  const [detail, setDetail] = useState(null)
  const [filtersOpen, setFiltersOpen] = useState(false)
  const requestSeq = useRef(0)
  const abortRef = useRef(null)

  const filterSummary = useMemo(() => {
    const parts = []
    if (agentId) {
      const agent = agents.find((a) => a.id === agentId)
      parts.push(agent?.name || agentId)
    }
    if (decision) parts.push(decision)
    if (execStatus) parts.push(execStatus)
    if (projectKey) parts.push(projectKey)
    if (service) parts.push(service)
    return parts.join(' · ')
  }, [agentId, agents, decision, execStatus, projectKey, service])

  useEffect(() => {
    const id = setTimeout(() => setProjectKey(projectKeyInput), TEXT_FILTER_DEBOUNCE_MS)
    return () => clearTimeout(id)
  }, [projectKeyInput])

  useEffect(() => {
    const id = setTimeout(() => setService(serviceInput), TEXT_FILTER_DEBOUNCE_MS)
    return () => clearTimeout(id)
  }, [serviceInput])

  const loadPage = useCallback(
    async (cursor) => {
      if (!gatewayEnabled) {
        setItems([])
        setLoading(false)
        return
      }
      abortRef.current?.abort()
      const controller = new AbortController()
      abortRef.current = controller
      const seq = ++requestSeq.current
      const append = Boolean(cursor)
      if (append) setLoadingMore(true)
      else {
        setLoading(true)
        setItems([])
        setNextCursor(null)
      }
      setError('')
      try {
        const res = await fetchGatewayAudit({
          agent_id: agentId || undefined,
          decision: decision || undefined,
          exec_status: execStatus || undefined,
          project_key: projectKey || undefined,
          service: service || undefined,
          limit: 40,
          cursor: cursor || undefined,
          signal: controller.signal,
        })
        if (seq !== requestSeq.current) return
        const page = res.items || []
        setItems((prev) => (append ? [...prev, ...page] : page))
        setNextCursor(res.next_cursor || null)
      } catch (err) {
        if (seq !== requestSeq.current || err?.name === 'AbortError') return
        setError(err.message || 'Could not load audit log')
        if (!append) {
          setItems([])
          setNextCursor(null)
        }
      } finally {
        if (seq === requestSeq.current) {
          setLoading(false)
          setLoadingMore(false)
        }
      }
    },
    [agentId, decision, execStatus, projectKey, service, gatewayEnabled],
  )

  useEffect(() => {
    loadPage()
    return () => {
      abortRef.current?.abort()
      requestSeq.current += 1
    }
  }, [loadPage])

  const copyRow = async (row) => {
    try {
      await navigator.clipboard.writeText(JSON.stringify(row, null, 2))
      showToast?.('Copied audit entry')
    } catch {
      showToast?.('Could not copy')
    }
  }

  if (!gatewayEnabled) return null

  const body = (
    <>
      <p className="text-sm text-muted mb-3">
        Every outside-agent tool call and policy evaluation, newest first. Logs are read-only; entries older than 7
        days are deleted.
      </p>
      <PanelFilters
        open={filtersOpen}
        onToggle={() => setFiltersOpen((v) => !v)}
        summary={filterSummary}
      >
        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
          <label className="text-xs block">
            <span className="text-muted">Agent</span>
            <select
              value={agentId}
              onChange={(e) => setAgentId(e.target.value)}
              className="input-field mt-1 min-h-[44px] w-full"
            >
              <option value="">All agents</option>
              {agents.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name || a.id}
                </option>
              ))}
            </select>
          </label>
          <label className="text-xs block">
            <span className="text-muted">Policy decision</span>
            <select
              value={decision}
              onChange={(e) => setDecision(e.target.value)}
              className="input-field mt-1 min-h-[44px] w-full"
            >
              {DECISIONS.map((d) => (
                <option key={d || 'all'} value={d}>
                  {d || 'All decisions'}
                </option>
              ))}
            </select>
          </label>
          <label className="text-xs block">
            <span className="text-muted">Execution status</span>
            <select
              value={execStatus}
              onChange={(e) => setExecStatus(e.target.value)}
              className="input-field mt-1 min-h-[44px] w-full"
            >
              {EXEC_STATUSES.map((s) => (
                <option key={s || 'all'} value={s}>
                  {s || 'All statuses'}
                </option>
              ))}
            </select>
          </label>
          <label className="text-xs block">
            <span className="text-muted">Project</span>
            <input
              value={projectKeyInput}
              onChange={(e) => setProjectKeyInput(e.target.value.toUpperCase())}
              placeholder="BIG"
              className="input-field mt-1 min-h-[44px] w-full"
            />
          </label>
          <label className="text-xs block sm:col-span-2 lg:col-span-1">
            <span className="text-muted">Service</span>
            <input
              value={serviceInput}
              onChange={(e) => setServiceInput(e.target.value)}
              placeholder="jira"
              className="input-field mt-1 min-h-[44px] w-full"
            />
          </label>
        </div>
      </PanelFilters>
      {error && <p className="text-sm text-red-600 mb-2">{error}</p>}
      {loading && <p className="text-sm text-muted">Loading audit log…</p>}
      {!loading && items.length === 0 && (
        <p className="text-sm text-muted">
          {nextCursor
            ? 'No matches found in the scanned window. Load more to continue searching.'
            : 'No audit entries match these filters yet.'}
        </p>
      )}
      {!loading && items.length > 0 && (
        <div className="relative">
          <div className="overflow-x-auto -mx-1 px-1">
            <table className="w-full min-w-[36rem] text-sm">
              <thead>
                <tr className="text-left text-[11px] uppercase tracking-wide text-muted">
                  <th className="py-2 pr-2 font-semibold">Time</th>
                  <th className="py-2 pr-2 font-semibold">Agent</th>
                  <th className="py-2 pr-2 font-semibold">Tool</th>
                  <th className="py-2 pr-2 font-semibold hidden md:table-cell">Scope</th>
                  <th className="py-2 pr-2 font-semibold hidden lg:table-cell">Tier</th>
                  <th className="py-2 pr-2 font-semibold">Decision</th>
                  <th className="py-2 font-semibold">Exec</th>
                </tr>
              </thead>
              <tbody>
                {items.map((row) => {
                  const scope = [row.project_key, row.service].filter(Boolean).join(' · ') || '—'
                  return (
                    <tr key={`${row.agent_id}:${row.id}`} className="border-t border-border">
                      <td className="py-2 pr-2 align-top whitespace-nowrap text-xs text-muted">
                        <button
                          type="button"
                          className="text-left hover:text-accent min-h-[44px] py-2"
                          onClick={() => setDetail(row)}
                        >
                          {formatAuditTime(row.ts)}
                        </button>
                      </td>
                      <td className="py-2 pr-2 align-top">
                        <button
                          type="button"
                          className="text-left hover:text-accent min-h-[44px] py-1"
                          onClick={() => setDetail(row)}
                        >
                          <span className="font-medium block truncate max-w-[8rem] sm:max-w-[10rem]">
                            {row.agent_name || row.agent_id}
                          </span>
                        </button>
                      </td>
                      <td className="py-2 pr-2 align-top font-mono text-xs">
                        <button type="button" className="text-left hover:text-accent min-h-[44px] py-1" onClick={() => setDetail(row)}>
                          {row.tool}
                        </button>
                      </td>
                      <td className="py-2 pr-2 align-top text-xs text-muted hidden md:table-cell">{scope}</td>
                      <td className="py-2 pr-2 align-top text-xs hidden lg:table-cell">
                        {[row.tier, row.access_level].filter(Boolean).join(' / ') || '—'}
                      </td>
                      <td className="py-2 pr-2 align-top">
                        <Badge text={row.decision} className={decisionBadgeClass(row.decision)} />
                      </td>
                      <td className="py-2 align-top">
                        <Badge text={row.exec_status} className={execStatusBadgeClass(row.exec_status)} />
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
          <div
            className="pointer-events-none absolute inset-y-0 right-0 w-8 bg-gradient-to-l from-elevated to-transparent sm:hidden"
            aria-hidden="true"
          />
        </div>
      )}
      {nextCursor && !loading && (
        <button
          type="button"
          className="btn-secondary mt-3 min-h-[44px]"
          disabled={loadingMore}
          onClick={() => loadPage(nextCursor)}
        >
          {loadingMore ? 'Loading…' : 'Load more'}
        </button>
      )}
      <Drawer open={Boolean(detail)} title="Audit entry" onClose={() => setDetail(null)}>
        <AuditDetail row={detail} onCopy={copyRow} />
      </Drawer>
    </>
  )

  if (!Section) {
    return <div className="mt-4 border-t border-border pt-3">{body}</div>
  }

  return (
    <Section
      id="audit-log"
      pane="needs"
      title="Audit log"
      count={items.length || null}
      mobileTab={mobileTab}
      collapsible
      defaultCollapsed
    >
      {body}
    </Section>
  )
}