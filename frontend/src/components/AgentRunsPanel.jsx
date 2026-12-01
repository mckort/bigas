import { useCallback, useEffect, useState } from 'react'
import { fetchAgentRuns } from '../lib/api'
import RunReceiptCard from './RunReceiptCard'

const OUTCOMES = ['', 'PR opened', 'card moved', 'deploy done', 'failed', 'aborted', 'completed', 'timed out']

export default function AgentRunsPanel({ Section, mobileTab, agents = [] }) {
  const [runs, setRuns] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [agent, setAgent] = useState('')
  const [cardId, setCardId] = useState('')
  const [outcome, setOutcome] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await fetchAgentRuns({
        agent: agent || undefined,
        card_id: cardId || undefined,
        outcome: outcome || undefined,
        limit: 40,
      })
      setRuns(res.runs || [])
    } catch (err) {
      setError(err.message || 'Could not load agent runs')
      setRuns([])
    } finally {
      setLoading(false)
    }
  }, [agent, cardId, outcome])

  useEffect(() => {
    load()
  }, [load])

  return (
    <Section id="agent-runs" pane="needs" title="Agent runs" count={runs.length || null} mobileTab={mobileTab}>
      <p className="text-sm text-muted mb-3">
        One receipt per outside-agent run: who worked, which card, tools used, approvals, cost and outcome.
      </p>
      <div className="grid gap-2 sm:grid-cols-3 mb-3">
        <label className="text-xs block">
          <span className="text-muted">Agent</span>
          <select
            value={agent}
            onChange={(e) => setAgent(e.target.value)}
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
        <label className="text-xs block">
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
      {error && <p className="text-sm text-red-600 mb-2">{error}</p>}
      {loading && <p className="text-sm text-muted">Loading runs…</p>}
      {!loading && runs.length === 0 && <p className="text-sm text-muted">No runs match these filters yet.</p>}
      <ul className="grid gap-3 grid-cols-1 lg:grid-cols-2">
        {runs.map((run) => (
          <li key={run.id} className="min-w-0">
            <RunReceiptCard run={run} />
          </li>
        ))}
      </ul>
    </Section>
  )
}