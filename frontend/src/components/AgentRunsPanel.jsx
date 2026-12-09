import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { fetchAgentRuns } from '../lib/api'
import PanelFilters from './PanelFilters'
import RunReceiptCard from './RunReceiptCard'

const OUTCOMES = ['', 'PR opened', 'PR reviewed', 'card moved', 'claim released', 'deploy done', 'failed', 'aborted', 'completed', 'timed out']

export default function AgentRunsPanel({
  Section,
  mobileTab,
  agents = [],
  embedded = false,
  initialAgent = '',
  onAgentChange,
}) {
  const [runs, setRuns] = useState([])
  const [loading, setLoading] = useState(true)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState('')
  const [agent, setAgent] = useState(initialAgent || '')
  const [cardId, setCardId] = useState('')
  const [outcome, setOutcome] = useState('')
  const [nextCursor, setNextCursor] = useState(null)
  const [filtersOpen, setFiltersOpen] = useState(false)
  const requestSeq = useRef(0)
  const abortRef = useRef(null)

  const filterSummary = useMemo(() => {
    const parts = []
    if (agent) {
      const match = agents.find((a) => a.id === agent)
      parts.push(match?.name || agent)
    }
    if (cardId) parts.push(cardId)
    if (outcome) parts.push(outcome)
    return parts.join(' · ')
  }, [agent, agents, cardId, outcome])

  useEffect(() => {
    setAgent(initialAgent || '')
  }, [initialAgent])

  const loadPage = useCallback(async (cursor) => {
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    const seq = ++requestSeq.current
    const append = Boolean(cursor)
    if (append) setLoadingMore(true)
    else {
      setLoading(true)
      setRuns([])
      setNextCursor(null)
    }
    setError('')
    try {
      const res = await fetchAgentRuns({
        agent: agent || undefined,
        card_id: cardId || undefined,
        outcome: outcome || undefined,
        limit: embedded ? 20 : 40,
        cursor: cursor || undefined,
        signal: controller.signal,
      })
      if (seq !== requestSeq.current) return
      const page = res.runs || []
      setRuns((prev) => (append ? [...prev, ...page] : page))
      setNextCursor(res.next_cursor || null)
    } catch (err) {
      if (seq !== requestSeq.current || err?.name === 'AbortError') return
      setError(err.message || 'Could not load agent runs')
      if (!append) {
        setRuns([])
        setNextCursor(null)
      }
    } finally {
      if (seq === requestSeq.current) {
        setLoading(false)
        setLoadingMore(false)
      }
    }
  }, [agent, cardId, outcome, embedded])

  useEffect(() => {
    loadPage()
    return () => {
      abortRef.current?.abort()
      requestSeq.current += 1
    }
  }, [loadPage])

  const body = (
    <>
      {!embedded ? (
        <p className="text-sm text-muted mb-3">
          One receipt per outside-agent run: who worked, which card, tools used, approvals, cost and outcome.
        </p>
      ) : (
        <p className="text-[11px] text-muted mb-2">
          Outside-agent run receipts (gateway). Cost is unknown unless a tool reported SEK/USD spend.
        </p>
      )}
      <PanelFilters
        open={filtersOpen}
        onToggle={() => setFiltersOpen((v) => !v)}
        summary={filterSummary}
      >
        <div className={`grid gap-2 ${embedded ? 'sm:grid-cols-2' : 'sm:grid-cols-3'}`}>
          <label className="text-xs block">
            <span className="text-muted">Agent</span>
            <select
              value={agent}
              onChange={(e) => {
                const next = e.target.value
                setAgent(next)
                onAgentChange?.(next)
              }}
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
            <span className="text-muted">Card</span>
            <input
              value={cardId}
              onChange={(e) => setCardId(e.target.value.toUpperCase())}
              placeholder="BIG-236"
              className="input-field mt-1 min-h-[44px] w-full"
            />
          </label>
          <label className={`text-xs block ${embedded ? 'sm:col-span-2' : ''}`}>
            <span className="text-muted">Outcome</span>
            <select
              value={outcome}
              onChange={(e) => setOutcome(e.target.value)}
              className="input-field mt-1 min-h-[44px] w-full"
            >
              {OUTCOMES.map((o) => (
                <option key={o || 'all'} value={o}>
                  {o || 'All outcomes'}
                </option>
              ))}
            </select>
          </label>
        </div>
      </PanelFilters>
      {error && <p className="text-sm text-red-600 mb-2">{error}</p>}
      {loading && <p className="text-sm text-muted">Loading runs…</p>}
      {!loading && runs.length === 0 && <p className="text-sm text-muted">No runs match these filters yet.</p>}
      <ul className={`grid gap-2 grid-cols-1 ${embedded ? '' : 'lg:grid-cols-2'}`}>
        {runs.map((run) => (
          <li key={run.id} className="min-w-0">
            <RunReceiptCard run={run} compact={embedded} />
          </li>
        ))}
      </ul>
      {nextCursor && !loading && (
        <button
          type="button"
          className="btn-secondary mt-3"
          disabled={loadingMore}
          onClick={() => loadPage(nextCursor)}
        >
          {loadingMore ? 'Loading…' : 'Load more'}
        </button>
      )}
    </>
  )

  if (embedded || !Section) {
    return <div className="mt-4 border-t border-border pt-3">{body}</div>
  }

  return (
    <Section
      id="agent-runs"
      pane="needs"
      title="Agent runs"
      count={runs.length || null}
      mobileTab={mobileTab}
      collapsible
      defaultCollapsed
    >
      {body}
    </Section>
  )
}
