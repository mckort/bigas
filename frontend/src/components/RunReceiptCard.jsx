import { useState } from 'react'

function formatDuration(seconds) {
  const s = Number(seconds)
  if (!Number.isFinite(s) || s <= 0) return '—'
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.round(s / 60)}m`
  return `${(s / 3600).toFixed(1)}h`
}

function formatTs(ts) {
  if (!ts) return '—'
  try {
    return new Date(ts * 1000).toLocaleString()
  } catch {
    return '—'
  }
}

export function runReceiptMarkdown(run) {
  const lines = [
    `## Agent run ${run.id}`,
    '',
    `- Agent: ${run.agent_name} (${run.agent_level || '—'})`,
    run.card_id ? `- Card: ${run.card_id}` : null,
    `- Outcome: ${run.outcome || run.status}`,
    `- Tools: ${run.tool_calls_count} calls`,
    `- Cost: ${run.cost_display || 'unknown'}`,
    `- Approvals: ${run.approvals?.requested || 0} requested / ${run.approvals?.granted || 0} granted / ${run.approvals?.denied || 0} denied`,
    run.artifacts?.pr_url ? `- PR: ${run.artifacts.pr_url}` : null,
    run.artifacts?.branch ? `- Branch: ${run.artifacts.branch}` : null,
  ].filter(Boolean)
  return lines.join('\n')
}

function CopyMarkdown({ run }) {
  const [done, setDone] = useState(false)
  const [copyError, setCopyError] = useState('')
  return (
    <button
      type="button"
      title={copyError || undefined}
      className="btn-secondary text-xs px-2.5 py-1 min-h-[44px] min-w-[44px]"
      onClick={async () => {
        try {
          if (!navigator.clipboard?.writeText) {
            throw new Error('Clipboard unavailable')
          }
          await navigator.clipboard.writeText(runReceiptMarkdown(run))
          setCopyError('')
          setDone(true)
          setTimeout(() => setDone(false), 1500)
        } catch {
          setDone(false)
          setCopyError('Could not copy')
        }
      }}
    >
      {copyError ? 'Copy failed' : done ? 'Copied' : 'Copy markdown'}
    </button>
  )
}

export default function RunReceiptCard({ run, compact = false }) {
  const tools = (run.tools_used || []).slice(0, compact ? 3 : 8)
  const extraTools = (run.tools_used || []).length - tools.length
  return (
    <article className="border border-border rounded-xl p-3 bg-elevated space-y-2 min-w-0">
      <div className="flex flex-wrap gap-2 items-start justify-between">
        <div className="min-w-0 flex-1">
          <p className="font-semibold text-sm truncate">
            {run.agent_name}
            {run.agent_level ? (
              <span className="text-muted font-normal text-xs ml-1">({run.agent_level})</span>
            ) : null}
          </p>
          {run.card_id ? (
            <p className="text-xs text-muted truncate">
              <span className="chip-accent text-[10px] mr-1">{run.card_id}</span>
              {run.card_title}
            </p>
          ) : (
            <p className="text-xs text-muted">Ad-hoc session</p>
          )}
        </div>
        <span className="text-[11px] uppercase tracking-wide text-muted flex-shrink-0">{run.outcome || run.status}</span>
      </div>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-xs">
        <dt className="text-muted">Started</dt>
        <dd className="truncate m-0">{formatTs(run.started_at)}</dd>
        <dt className="text-muted">Duration</dt>
        <dd className="m-0">{formatDuration(run.duration_seconds)}</dd>
        <dt className="text-muted">Tools</dt>
        <dd className="m-0">{run.tool_calls_count}</dd>
        <dt className="text-muted">Cost</dt>
        <dd className="m-0">{run.cost_display || 'unknown'}</dd>
      </dl>
      {tools.length > 0 && (
        <div className="flex flex-wrap gap-1">
          {tools.map((t) => (
            <span
              key={t.tool}
              className="text-[10px] rounded-full bg-surface px-2 py-0.5 truncate max-w-full"
              title={`${t.tool} × ${t.count}`}
            >
              {t.tool} ×{t.count}
            </span>
          ))}
          {extraTools > 0 && <span className="text-[10px] text-muted">+{extraTools} more</span>}
        </div>
      )}
      <div className="flex flex-wrap gap-2 items-center">
        {(run.approvals?.requested || 0) > 0 && (
          <span className="text-[10px] rounded bg-amber-500/15 px-1.5 py-0.5">
            {run.approvals.granted}/{run.approvals.requested} approved
          </span>
        )}
        {run.artifacts?.pr_url && (
          <a
            href={run.artifacts.pr_url}
            target="_blank"
            rel="noreferrer"
            className="text-xs text-accent hover:underline truncate max-w-full min-h-[44px] inline-flex items-center"
          >
            Pull request
          </a>
        )}
        {run.artifacts?.branch && !run.artifacts?.pr_url && (
          <span className="text-xs text-muted truncate max-w-full">{run.artifacts.branch}</span>
        )}
        {!compact && <CopyMarkdown run={run} />}
      </div>
    </article>
  )
}
