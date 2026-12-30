import { useEffect, useRef, useState } from 'react'
import {
  createTicket,
  deleteTicket,
  evaluateObjective,
  fetchObjectives,
  fetchTicket,
  updateTicket,
} from '../lib/api'
import { SettingsButton } from './AgentSettings'
import ThemeToggle from './ThemeToggle'
import { healthLabel, openTicketsForKr, percentLabel } from '../lib/okr'
import {
  briefingHeadlineFromStats,
  briefingLinesForCycle,
  cycleOptions,
  filterObjectivesByCycle,
  healthCountsFromObjectives,
} from '../lib/okrOverview'
import ProgressTrack from './okr/ProgressTrack'
import { OkrOverviewCharts } from './okr/OkrOverviewCharts'

function healthClass(health) {
  if (health === 'on_track') return 'bg-emerald-50 text-emerald-900 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-200 dark:border-emerald-800'
  if (health === 'at_risk') return 'bg-amber-50 text-amber-900 border-amber-200 dark:bg-amber-950/40 dark:text-amber-200 dark:border-amber-800'
  if (health === 'off_track') return 'bg-red-50 text-red-800 border-red-200 dark:bg-red-950/40 dark:text-red-200 dark:border-red-800'
  return 'bg-surface text-muted border-border'
}

function StatusCard({ label, value, tone = 'default' }) {
  const tones = {
    default: 'border-border bg-elevated',
    good: 'border-emerald-200 bg-emerald-50 dark:bg-emerald-950/30 dark:border-emerald-800',
    warn: 'border-amber-200 bg-amber-50 dark:bg-amber-950/30 dark:border-amber-800',
    bad: 'border-red-200 bg-red-50 dark:bg-red-950/30 dark:border-red-800',
    muted: 'border-border bg-surface',
  }
  return (
    <div className={`rounded-xl border p-4 min-h-[5.5rem] transition-all duration-150 ${tones[tone] || tones.default}`}>
      <p className="text-2xl font-semibold leading-none">{value}</p>
      <p className="text-xs text-muted mt-2">{label}</p>
    </div>
  )
}

function linkedTicketCount(objective) {
  const keys = new Set()
  for (const kr of objective.key_results || []) {
    for (const ticket of kr.tickets || []) {
      if (ticket.key) keys.add(ticket.key)
    }
  }
  for (const ticket of objective.unlinked_tickets || []) {
    if (ticket.key) keys.add(ticket.key)
  }
  return keys.size
}

function DeleteObjectiveDialog({ objective, onCancel, onConfirm, busy }) {
  const [deleteChildren, setDeleteChildren] = useState(false)
  const count = linkedTicketCount(objective)
  return (
    <div className="fixed inset-0 z-[60] flex items-end sm:items-center justify-center p-0 sm:p-4">
      <div className="absolute inset-0 modal-overlay" onClick={busy ? undefined : onCancel} aria-hidden="true" />
      <div className="relative bg-elevated w-full sm:max-w-md rounded-t-xl sm:rounded-xl shadow-card p-5 space-y-4">
        <h3 className="font-semibold">Delete {objective.key}?</h3>
        <p className="text-sm text-muted leading-relaxed">
          This removes the Objective. Linked tasks stay on the board unless you choose to delete them too.
        </p>
        {count > 0 && (
          <label className="flex items-start gap-2 text-sm">
            <input
              type="checkbox"
              checked={deleteChildren}
              onChange={(e) => setDeleteChildren(e.target.checked)}
              className="mt-1"
            />
            <span>Also delete {count} linked task{count === 1 ? '' : 's'}</span>
          </label>
        )}
        <div className="flex flex-wrap gap-2 justify-end">
          <button
            type="button"
            onClick={onCancel}
            disabled={busy}
            className="text-sm btn-secondary px-3 py-2 disabled:opacity-50"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => onConfirm(deleteChildren)}
            disabled={busy}
            className="text-sm px-3 py-2 rounded-xl bg-red-600 text-white min-h-[44px] disabled:opacity-50"
          >
            {busy ? 'Deleting…' : 'Delete'}
          </button>
        </div>
      </div>
    </div>
  )
}

function formatSignedOff(kr) {
  if (!kr?.signed_off_at) return ''
  const when = new Date(kr.signed_off_at)
  if (Number.isNaN(when.getTime())) return kr.signed_off_at
  const who = kr.signed_off_by ? ` by ${kr.signed_off_by}` : ''
  return `${when.toLocaleDateString()} ${when.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}${who}`
}

function formatProgressPointAt(at) {
  if (!at) return ''
  const when = new Date(at)
  if (Number.isNaN(when.getTime())) return String(at || '')
  return `${when.toLocaleDateString()} ${when.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`
}

function KeyResultPanel({ objective, kr, user, onClose, onReload, onShowOnBoard }) {
  const [current, setCurrent] = useState(kr.measurable ? String(kr.current ?? '') : '')
  const [taskTitle, setTaskTitle] = useState('')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')

  const signOff = async () => {
    if (!objective.ticket_id) return
    setBusy('sign')
    setError('')
    try {
      const live = await fetchTicket(objective.ticket_id)
      const existing = live.ticket?.key_results || objective.key_results || []
      const next = existing.map((item) =>
        item.id === kr.id
          ? {
              ...item,
              current: Number(current),
              measurable: true,
              signed_off_at: new Date().toISOString(),
              signed_off_by: user?.email || '',
            }
          : item,
      )
      await updateTicket(objective.ticket_id, { key_results: next })
      await onReload()
    } catch (err) {
      setError(err.message || 'Could not sign off')
    } finally {
      setBusy('')
    }
  }

  const createLinkedTask = async () => {
    const title = taskTitle.trim()
    if (!title || !objective.board_id) return
    setBusy('create')
    setError('')
    try {
      await createTicket(objective.board_id, {
        title,
        description: `Created from KR “${kr.title}” on ${objective.key}.`,
        issue_type: 'Task',
        status: 'To Do',
        parent_key: objective.key,
        parent_kr_id: kr.id,
        labels: ['okr'],
      })
      setTaskTitle('')
      await onReload()
    } catch (err) {
      setError(err.message || 'Could not create task')
    } finally {
      setBusy('')
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-end sm:items-center justify-center p-0 sm:p-4">
      <div className="absolute inset-0 modal-overlay" onClick={onClose} aria-hidden="true" />
      <div className="relative bg-elevated w-full sm:max-w-2xl rounded-t-xl sm:rounded-xl shadow-card max-h-[92vh] flex flex-col">
        <div className="p-4 border-b border-border flex items-start gap-3">
          <div className="flex-1 min-w-0">
            <p className="text-[11px] font-mono text-muted">
              {objective.key} · Key Result
            </p>
            <h3 className="font-semibold leading-snug mt-0.5">{kr.title}</h3>
          </div>
          <span className={`text-[10px] px-1.5 py-0.5 rounded-md border flex-shrink-0 ${healthClass(kr.health)}`}>
            {healthLabel(kr.health)}
          </span>
          <button type="button" onClick={onClose} className="p-2 min-w-[44px] min-h-[44px]" aria-label="Close">
            ✕
          </button>
        </div>

        <div className="p-4 overflow-y-auto flex-1 space-y-5">
          {error && <p className="text-sm text-red-600">{error}</p>}

          <section className="card p-4 space-y-3">
            <p className="text-sm text-muted">
              {kr.metric}
              {kr.unit ? ` · ${kr.unit}` : ''} · {kr.source}
            </p>
            {kr.measurable ? (
              <p className="text-lg font-semibold">
                {kr.current} / {kr.target}
              </p>
            ) : (
              <p className="text-sm">{kr.measurement_gap || 'Not measurable yet.'}</p>
            )}
            <ProgressTrack
              value={kr.progress}
              expected={kr.expected_progress}
              label={kr.measurable ? 'Progress vs expected pace' : 'Cannot score yet'}
            />
            {kr.activity_without_outcome && (
              <p className="text-sm">Tickets closed, metric barely moved.</p>
            )}
            {kr.ai_note && <p className="text-[11px] text-muted">{kr.ai_note}</p>}
          </section>

          <section className="card p-4 space-y-3">
            <p className="text-xs font-medium">Human sign-off</p>
            <p className="text-[11px] text-muted">
              Current is signed by a person. Closed tasks are not a score.
            </p>
            {kr.signed_off_at && (
              <p className="text-[11px] text-muted">Last signed {formatSignedOff(kr)}</p>
            )}
            <div className="flex flex-col sm:flex-row gap-2">
              <input
                type="number"
                value={current}
                onChange={(e) => setCurrent(e.target.value)}
                className="flex-1 input-field"
                placeholder="Current value"
              />
              <button
                type="button"
                onClick={signOff}
                disabled={busy === 'sign' || current === ''}
                className="px-4 py-2 rounded-lg btn-accent disabled:opacity-50"
              >
                {busy === 'sign' ? 'Saving…' : 'Sign off'}
              </button>
            </div>
          </section>

          <section className="card p-4 space-y-3">
            <p className="text-xs font-medium">Progress history</p>
            <p className="text-[11px] text-muted">
              Every measurement is kept, including unchanged values.
            </p>
            {Array.isArray(kr.progress_history) && kr.progress_history.length > 0 ? (
              <ul className="space-y-1.5 max-h-48 overflow-y-auto">
                {[...kr.progress_history].reverse().map((point, index) => (
                  <li
                    key={`${point.at || 'at'}-${point.value}-${index}`}
                    className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 text-sm min-w-0"
                  >
                    <span className="text-muted text-[11px] font-mono min-w-0 break-words">
                      {formatProgressPointAt(point.at)}
                    </span>
                    <span className="font-medium tabular-nums min-w-0 break-all">{point.value}</span>
                    <span className="text-[11px] text-muted min-w-0">
                      {point.source || '—'}
                    </span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-[11px] text-muted">No measurements yet.</p>
            )}
          </section>

          <section className="card p-4 space-y-3">
            <div className="flex items-center justify-between gap-3">
              <p className="text-xs font-medium">Linked tasks</p>
              <p className="text-[11px] text-muted">
                {kr.linked_done || 0} done · {kr.linked_open || 0} open
              </p>
            </div>
            <p className="text-[11px] text-muted">
              Work for this KR lives on the board. Filter there to move cards.
            </p>
            <button
              type="button"
              onClick={() => onShowOnBoard(objective, kr)}
              className="w-full text-sm btn-secondary px-3 py-2"
            >
              Show on board
            </button>
          </section>

          <section className="border border-dashed border-border rounded-2xl p-4 space-y-2">
            <p className="text-xs font-medium">Create task</p>
            <p className="text-[11px] text-muted">Lands in To Do on {objective.board_name || 'the board'}.</p>
            <div className="flex flex-col sm:flex-row gap-2">
              <input
                value={taskTitle}
                onChange={(e) => setTaskTitle(e.target.value)}
                placeholder="Task title"
                className="flex-1 input-field"
              />
              <button
                type="button"
                onClick={createLinkedTask}
                disabled={busy === 'create' || !taskTitle.trim()}
                className="px-4 py-2 rounded-lg btn-secondary disabled:opacity-50"
              >
                {busy === 'create' ? 'Creating…' : 'Add to To Do'}
              </button>
            </div>
          </section>
        </div>
      </div>
    </div>
  )
}

function objectiveGoalPhase(status) {
  const key = String(status || '').trim().toLowerCase()
  if (!key) return ''
  if (key === 'research' || key === 'research and describe (ai)' || key.includes('research')) return 'research'
  if (key === 'plan' || key === 'design and plan (ai)' || key.includes('plan') || key.includes('design')) return 'plan'
  if (key === 'in progress' || key === 'in progress (ai)' || key.includes('in progress')) return 'in_progress'
  return ''
}

function canEvaluateObjective(objective) {
  if (!objective?.ticket_id) return false
  if (objectiveGoalPhase(objective.status) !== 'in_progress') return false
  return (objective.key_results || []).length > 0
}

function KeyResultRow({ objective, kr, onOpenKr, onOpenBoard }) {
  const [expanded, setExpanded] = useState(false)
  const openTickets = openTicketsForKr(kr)

  return (
    <div className="border border-border rounded-lg overflow-hidden">
      <div className="flex items-stretch">
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          className="flex-1 text-left p-3 hover:bg-surface transition-all duration-150 min-w-0"
          aria-expanded={expanded}
        >
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0 flex items-start gap-2">
              <span className="text-muted text-xs mt-0.5 flex-shrink-0" aria-hidden="true">
                {expanded ? '▾' : '▸'}
              </span>
              <div className="min-w-0">
                <p className="text-sm font-medium leading-snug">{kr.title}</p>
                <p className="text-[11px] text-muted mt-1">
                  {kr.measurable ? `${kr.current} / ${kr.target}` : 'Not measurable'}
                  {` · ${kr.linked_done || 0} done / ${kr.linked_open || 0} open`}
                </p>
              </div>
            </div>
            <span className={`text-[10px] px-1.5 py-0.5 rounded-md border flex-shrink-0 ${healthClass(kr.health)}`}>
              {healthLabel(kr.health)}
            </span>
          </div>
          <div className="mt-2 pl-4">
            <ProgressTrack
              value={kr.progress}
              expected={kr.expected_progress}
              label={kr.measurable ? 'Progress vs expected pace' : 'Cannot score'}
            />
          </div>
        </button>
        <button
          type="button"
          onClick={() => onOpenKr(objective, kr)}
          className="px-2 text-[11px] text-muted border-l border-border hover:bg-surface min-h-[44px] min-w-[44px]"
          title="Manage Key Result"
        >
          Manage
        </button>
      </div>
      {expanded && (
        <div className="border-t border-border bg-surface/40 px-3 py-2 space-y-1.5">
          <p className="text-[10px] uppercase tracking-wide text-muted">Open tickets</p>
          {openTickets.length === 0 ? (
            <p className="text-[11px] text-muted py-1">No open tickets under this KR.</p>
          ) : (
            openTickets.map((ticket) => (
              <button
                type="button"
                key={ticket.key || ticket.ticket_id}
                onClick={() => onOpenBoard(objective, kr)}
                className="w-full text-left rounded-md px-2 py-1.5 hover:bg-elevated transition-colors min-h-[44px]"
              >
                <span className="font-mono text-[11px] text-muted">{ticket.key}</span>
                <span className="text-sm ml-2">{ticket.title}</span>
                <span className="text-[10px] text-muted ml-2">{ticket.status}</span>
              </button>
            ))
          )}
        </div>
      )}
    </div>
  )
}

function ObjectiveCard({
  objective,
  onOpenKr,
  onOpenBoard,
  onDiscuss,
  onDelete,
  onEvaluate,
  evaluating,
  evaluateLocked,
  evaluateNote,
}) {
  const eligible = canEvaluateObjective(objective)
  return (
    <article
      id={`objective-${objective.key}`}
      className="card overflow-hidden flex flex-col h-full min-w-[18rem] transition-all duration-150 hover:shadow-card"
    >
      <div className="p-4 sm:p-5 flex-1">
        <div className="flex flex-wrap items-center gap-2 mb-2">
          <span className="text-[11px] font-mono text-muted">{objective.key}</span>
          {objective.board_name && (
            <span className="text-[10px] px-1.5 py-0.5 rounded-md bg-surface border border-border text-muted">
              {objective.board_name}
            </span>
          )}
          <span className={`text-[10px] px-1.5 py-0.5 rounded-md border ${healthClass(objective.health)}`}>
            {healthLabel(objective.health)}
          </span>
          {objective.phase && (
            <span className="text-[10px] px-1.5 py-0.5 rounded-md bg-surface border border-border text-muted">
              {objective.phase}
            </span>
          )}
          {objective.owner && <span className="text-[10px] text-muted">{objective.owner}</span>}
        </div>
        <h3 className="font-semibold leading-snug">{objective.title}</h3>
        {objective.briefing && (
          <p className="text-sm text-muted mt-2 leading-relaxed line-clamp-4">{objective.briefing}</p>
        )}
        <div className="mt-4">
          <ProgressTrack
            value={objective.progress}
            expected={objective.expected_progress}
            label="Objective (mean of measurable KRs)"
          />
        </div>
        <div className="mt-4 space-y-2">
          {(objective.key_results || []).map((kr) => (
            <KeyResultRow
              key={kr.id}
              objective={objective}
              kr={kr}
              onOpenKr={onOpenKr}
              onOpenBoard={onOpenBoard}
            />
          ))}
          {!(objective.key_results || []).length && (
            <p className="text-sm text-muted">
              No Key Results yet. Drag this Objective to Research and describe on the board.
            </p>
          )}
        </div>
        {(objective.learning_log || []).length > 0 && (
          <div className="mt-4 border-t border-border pt-3 space-y-2">
            <p className="text-xs font-medium">Impact learnings</p>
            {(objective.learning_log || []).slice(0, 3).map((row) => (
              <p key={row.id || row.card_key} className="text-[11px] text-muted break-words">
                <span className="uppercase font-medium text-text">{(row.effective_verdict || row.verdict) || 'unclear'}</span>
                {' · '}
                {row.card_title || row.card_key}: {row.override_reason || row.reason}
              </p>
            ))}
          </div>
        )}
        {evaluateNote && (
          <p className="text-[11px] text-muted mt-3 leading-relaxed">{evaluateNote}</p>
        )}
      </div>
      <div className="px-4 sm:px-5 py-3 border-t border-border bg-surface/50 flex flex-wrap gap-2">
        <button
          type="button"
          onClick={() => onOpenBoard(objective)}
          className="text-xs px-3 py-2 rounded-lg border border-border min-h-[44px] bg-elevated hover:bg-surface transition-colors duration-150"
        >
          Open on board
        </button>
        <button
          type="button"
          onClick={() => onDiscuss(objective)}
          className="text-xs px-3 py-2 rounded-lg border border-border min-h-[44px] bg-elevated hover:bg-surface transition-colors duration-150"
        >
          Discuss with Chief of Staff
        </button>
        <button
          type="button"
          onClick={() => onEvaluate(objective)}
          disabled={evaluateLocked || !eligible}
          title={eligible ? undefined : 'Evaluate runs on In Progress Objectives that have Key Results.'}
          className="text-xs px-3 py-2 rounded-lg border border-border min-h-[44px] bg-elevated hover:bg-surface transition-colors duration-150 disabled:opacity-50"
        >
          {evaluating ? 'Evaluating…' : 'Evaluate'}
        </button>
        <button
          type="button"
          onClick={() => onDelete(objective)}
          className="text-xs px-3 py-2 rounded-lg border border-red-200 text-red-700 dark:text-red-300 dark:border-red-800 min-h-[44px] bg-elevated ml-auto hover:bg-red-50 dark:hover:bg-red-950/30 transition-colors duration-150"
        >
          Delete
        </button>
      </div>
    </article>
  )
}

export default function ObjectivesLayout({ user, onLogout, onSwitchView, onDiscussTicket, onOpenSettings }) {
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [activeKr, setActiveKr] = useState(null)
  const [pendingDelete, setPendingDelete] = useState(null)
  const [deleting, setDeleting] = useState(false)
  const [evaluatingId, setEvaluatingId] = useState('')
  const [evaluateNotes, setEvaluateNotes] = useState({})
  const [cycleFilter, setCycleFilter] = useState('all')
  const mountedRef = useRef(true)
  const evaluatingRef = useRef('')

  const load = async () => {
    if (!mountedRef.current) return null
    setError('')
    const payload = await fetchObjectives()
    if (!mountedRef.current) return null
    setData(payload)
    return payload
  }

  useEffect(() => {
    mountedRef.current = true
    load()
      .catch((err) => {
        if (!mountedRef.current) return
        setError(err.message || 'Could not load objectives')
      })
      .finally(() => {
        if (!mountedRef.current) return
        setLoading(false)
      })
    return () => {
      mountedRef.current = false
    }
  }, [])

  useEffect(() => {
    if (!data?.objectives?.length) return
    const params = new URLSearchParams(window.location.search)
    const wanted = (params.get('objective') || params.get('id') || '').trim()
    if (!wanted) return
    const wantedKey = wanted.toLowerCase()
    const match = data.objectives.find((item) => {
      const key = String(item?.key || '')
      const ticketId = String(item?.ticket_id || '')
      return key === wanted || key.toLowerCase() === wantedKey || ticketId === wanted
    })
    const el = document.getElementById(`objective-${match?.key || wanted}`)
    el?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
  }, [data])

  const openBoard = (objective, kr) => {
    const params = new URLSearchParams()
    if (objective?.board_id) params.set('board', objective.board_id)
    if (kr?.id) params.set('kr', kr.id)
    else if (objective?.key) params.set('objective', objective.key)
    const qs = params.toString()
    window.history.replaceState({}, '', qs ? `/board?${qs}` : '/board')
    onSwitchView?.('board')
  }

  const reloadAndKeepKr = async () => {
    const payload = await load()
    if (!activeKr || !payload) return
    const nextObj = (payload.objectives || []).find((item) => item.key === activeKr.objective.key)
    const nextKr = (nextObj?.key_results || []).find((item) => item.id === activeKr.kr.id)
    if (nextObj && nextKr) setActiveKr({ objective: nextObj, kr: nextKr })
  }

  const discuss = (objective) => {
    onDiscussTicket?.({
      ...objective,
      issue_type: 'Objective',
      title: objective.title,
    })
  }

  const handleEvaluate = async (objective) => {
    const ticketId = objective?.ticket_id
    if (!ticketId || evaluatingRef.current || !canEvaluateObjective(objective)) return
    evaluatingRef.current = ticketId
    setEvaluatingId(ticketId)
    setError('')
    setEvaluateNotes((prev) => ({ ...prev, [ticketId]: '' }))
    try {
      const result = await evaluateObjective(ticketId)
      if (!mountedRef.current) return
      const created = result?.tasks_created || []
      const createdKeys = created.map((row) => row.key).filter(Boolean)
      const note = createdKeys.length
        ? `Evaluate done. Opened ${createdKeys.length} To Do: ${createdKeys.join(', ')}.`
        : 'Evaluate done. No new To Do cards (WIP cap or no new steps).'
      setEvaluateNotes((prev) => ({ ...prev, [ticketId]: note }))
      await load()
    } catch (err) {
      if (!mountedRef.current) return
      setError(err.message || 'Evaluate failed')
      setEvaluateNotes((prev) => ({
        ...prev,
        [ticketId]: err.message || 'Evaluate failed',
      }))
    } finally {
      if (evaluatingRef.current === ticketId) evaluatingRef.current = ''
      if (mountedRef.current) setEvaluatingId('')
    }
  }

  const handleDelete = async (deleteChildren) => {
    if (!pendingDelete?.ticket_id) return
    setDeleting(true)
    setError('')
    try {
      await deleteTicket(pendingDelete.ticket_id, { deleteChildren })
      setPendingDelete(null)
      await load()
    } catch (err) {
      setError(err.message || 'Could not delete objective')
    } finally {
      setDeleting(false)
    }
  }

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-bg text-muted">
        Loading objectives…
      </div>
    )
  }

  const briefing = data?.briefing || {}
  const allObjectives = data?.objectives || []
  const cycles = cycleOptions(allObjectives)
  const activeCycle = cycles.length > 1 && cycles.includes(cycleFilter) ? cycleFilter : 'all'
  const objectives = filterObjectivesByCycle(allObjectives, activeCycle)
  const stats = activeCycle === 'all' ? data?.stats || {} : healthCountsFromObjectives(objectives)
  const thisWeek =
    activeCycle === 'all' ? briefing.this_week || [] : briefingLinesForCycle(briefing.this_week, objectives)
  const risks =
    activeCycle === 'all' ? briefing.risks || [] : briefingLinesForCycle(briefing.risks, objectives)
  const unmeasured =
    activeCycle === 'all' ? briefing.unmeasured || [] : briefingLinesForCycle(briefing.unmeasured, objectives)
  const theater =
    activeCycle === 'all'
      ? briefing.activity_without_outcome || []
      : briefingLinesForCycle(briefing.activity_without_outcome, objectives)
  const cycleLabel = activeCycle === 'all' ? data?.cycle || 'Current cycle' : activeCycle
  const headline =
    activeCycle === 'all' ? briefing.headline || 'No objectives yet.' : briefingHeadlineFromStats(stats)

  return (
    <div className="min-h-screen-safe bg-bg text-text flex flex-col mobile-nav-offset">
      <header className="header-bar px-4 py-3 flex items-center gap-2">
        <SettingsButton onClick={onOpenSettings} />
        <ThemeToggle />
        <div className="flex-1 min-w-0">
          <p className="text-[11px] uppercase tracking-wide text-muted">OKR prototype</p>
          <h1 className="font-bold truncate">Objectives · {cycleLabel}</h1>
        </div>
        <button
          type="button"
          onClick={() => onSwitchView('cockpit')}
          className="text-sm btn-secondary px-3 py-2 hidden lg:inline-flex"
        >
          Cockpit
        </button>
        <button
          type="button"
          onClick={() => onSwitchView('chat')}
          className="text-sm btn-secondary px-3 py-2 hidden lg:inline-flex"
        >
          Chat
        </button>
        <button
          type="button"
          onClick={() => onSwitchView('board')}
          className="text-sm btn-secondary px-3 py-2 hidden lg:inline-flex"
        >
          Board
        </button>
        <button
          type="button"
          onClick={() => onSwitchView('learnings')}
          className="text-sm btn-secondary px-3 py-2 min-h-[44px]"
        >
          Learnings
        </button>
        <button type="button" onClick={onLogout} className="text-sm text-muted px-2 min-h-[44px]">
          Log out
        </button>
      </header>

      <main className="flex-1 overflow-y-auto">
        <div className="max-w-7xl mx-auto px-4 py-6 space-y-8">
          {error && <p className="text-sm text-red-600">{error}</p>}

          <section className="space-y-4">
            <div>
              <p className="text-xs text-muted mb-1">
                Chief of Staff briefing · {user?.email || 'local'}
              </p>
              <h2 className="text-xl font-semibold leading-snug">{headline}</h2>
              <p className="text-sm text-muted mt-2 max-w-2xl">{briefing.principle}</p>
            </div>
            {cycles.length > 1 && (
              <div className="flex flex-wrap gap-2" role="group" aria-label="Filter by cycle">
                <button
                  type="button"
                  aria-pressed={activeCycle === 'all'}
                  onClick={() => setCycleFilter('all')}
                  className={`text-xs px-3 py-2 rounded-lg border min-h-[36px] ${
                    activeCycle === 'all' ? 'btn-accent' : 'btn-secondary'
                  }`}
                >
                  All cycles
                </button>
                {cycles.map((cycle) => (
                  <button
                    key={cycle}
                    type="button"
                    aria-pressed={activeCycle === cycle}
                    onClick={() => setCycleFilter(cycle)}
                    className={`text-xs px-3 py-2 rounded-lg border min-h-[36px] ${
                      activeCycle === cycle ? 'btn-accent' : 'btn-secondary'
                    }`}
                  >
                    {cycle}
                  </button>
                ))}
              </div>
            )}
            {objectives.length > 0 && <OkrOverviewCharts objectives={objectives} />}
            <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-3">
              <StatusCard label="Objectives" value={stats.objectives || 0} />
              <StatusCard label="On track" value={stats.on_track || 0} tone="good" />
              <StatusCard label="At risk" value={stats.at_risk || 0} tone="warn" />
              <StatusCard label="Off track" value={stats.off_track || 0} tone="bad" />
              <StatusCard label="Unmeasured" value={stats.unmeasured || 0} tone="muted" />
              <StatusCard label="Busy but stuck" value={stats.activity_without_outcome || 0} tone="warn" />
            </div>
            {(thisWeek.length > 0 || risks.length > 0 || unmeasured.length > 0 || theater.length > 0) && (
              <div className="grid md:grid-cols-2 gap-4">
                <div className="card p-4">
                  <p className="text-xs font-medium mb-2">This week</p>
                  <ul className="space-y-1.5 text-sm">
                    {thisWeek.length === 0 && <li className="text-muted">No next steps in this cycle.</li>}
                    {thisWeek.map((item, index) => (
                      <li key={`week-${index}-${item}`} className="leading-snug">
                        {item}
                      </li>
                    ))}
                  </ul>
                </div>
                <div className="card p-4">
                  <p className="text-xs font-medium mb-2">Watch</p>
                  <ul className="space-y-1.5 text-sm text-muted">
                    {risks.slice(0, 4).map((item, index) => (
                      <li key={`r-${index}-${item}`}>{item}</li>
                    ))}
                    {unmeasured.slice(0, 2).map((item, index) => (
                      <li key={`u-${index}-${item}`}>Unmeasured · {item}</li>
                    ))}
                    {theater.map((item, index) => (
                      <li key={`a-${index}-${item}`}>Activity without outcome · {item}</li>
                    ))}
                    {!risks.length && !unmeasured.length && !theater.length && (
                      <li>No active risks in this snapshot.</li>
                    )}
                  </ul>
                </div>
              </div>
            )}
          </section>

          {objectives.length === 0 && (
            <section className="border border-dashed border-border rounded-xl p-8 text-center bg-surface">
              <h3 className="font-semibold">No objectives on your boards yet</h3>
              <p className="text-sm text-muted mt-2 max-w-xl mx-auto">
                Create a ticket with type Objective on a board, then drag it to Research and describe.
              </p>
            </section>
          )}

          {objectives.length > 0 && (
            <div className="grid gap-4 grid-cols-1 md:grid-cols-2 xl:grid-cols-3">
              {objectives.map((objective) => (
                <ObjectiveCard
                  key={objective.key}
                  objective={objective}
                  onOpenKr={(obj, kr) => setActiveKr({ objective: obj, kr })}
                  onOpenBoard={openBoard}
                  onDiscuss={discuss}
                  onDelete={setPendingDelete}
                  onEvaluate={handleEvaluate}
                  evaluating={evaluatingId === objective.ticket_id}
                  evaluateLocked={Boolean(evaluatingId)}
                  evaluateNote={evaluateNotes[objective.ticket_id] || ''}
                />
              ))}
            </div>
          )}
        </div>
      </main>

      {activeKr && (
        <KeyResultPanel
          objective={activeKr.objective}
          kr={activeKr.kr}
          user={user}
          onClose={() => setActiveKr(null)}
          onReload={reloadAndKeepKr}
          onShowOnBoard={openBoard}
        />
      )}
      {pendingDelete && (
        <DeleteObjectiveDialog
          objective={pendingDelete}
          busy={deleting}
          onCancel={() => !deleting && setPendingDelete(null)}
          onConfirm={handleDelete}
        />
      )}
    </div>
  )
}
