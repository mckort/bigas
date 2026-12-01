import { useEffect, useState } from 'react'
import { fetchTicketAgentRuns } from '../lib/api'
import RunReceiptCard from './RunReceiptCard'

export default function TicketAgentRuns({ issueKey }) {
  const [runs, setRuns] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!issueKey) return undefined
    let cancelled = false
    setLoading(true)
    fetchTicketAgentRuns(issueKey)
      .then((res) => {
        if (!cancelled) {
          setRuns(res.runs || [])
          setError('')
        }
      })
      .catch((err) => {
        if (!cancelled) setError(err.message || 'Could not load runs')
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [issueKey])

  if (!issueKey) return null
  if (loading) return <p className="text-sm text-muted">Loading agent runs…</p>
  if (error) return <p className="text-sm text-red-600">{error}</p>
  if (runs.length === 0) return <p className="text-sm text-muted">No outside-agent runs on this card yet.</p>

  return (
    <div className="space-y-2">
      {runs.map((run) => (
        <RunReceiptCard key={run.id} run={run} compact />
      ))}
    </div>
  )
}