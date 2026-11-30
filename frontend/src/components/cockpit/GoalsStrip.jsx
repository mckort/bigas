import { useState } from 'react'
import ProgressTrack, { MiniProgress } from '../okr/ProgressTrack'
import { healthLabel, percentLabel } from '../../lib/okr'

function healthClass(health) {
  if (health === 'on_track') return 'bg-emerald-50 text-emerald-900 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-200 dark:border-emerald-800'
  if (health === 'at_risk') return 'bg-amber-50 text-amber-900 border-amber-200 dark:bg-amber-950/40 dark:text-amber-200 dark:border-amber-800'
  if (health === 'off_track') return 'bg-red-50 text-red-800 border-red-200 dark:bg-red-950/40 dark:text-red-200 dark:border-red-800'
  return 'bg-surface text-muted border-border'
}

function verdictClass(verdict) {
  if (verdict === 'keep') return 'bg-emerald-50 text-emerald-800 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-200'
  if (verdict === 'kill') return 'bg-red-50 text-red-800 border-red-200 dark:bg-red-950/40 dark:text-red-200'
  return 'bg-surface text-muted border-border'
}

function formatRelative(iso) {
  if (!iso) return ''
  const when = new Date(iso)
  if (Number.isNaN(when.getTime())) return iso
  return when.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

function headlineKr(primary) {
  if (!primary) return '—'
  if (!primary.measurable) return primary.title || 'Not measurable yet'
  const unit = primary.unit ? ` ${primary.unit}` : ''
  const metric = primary.metric && primary.metric !== primary.title ? ` ${primary.metric}` : ''
  return `${primary.current} / ${primary.target}${unit}${metric}`
}

function daysLeftLabel(days) {
  const n = Number(days)
  if (!Number.isFinite(n)) return ''
  if (n < 0) {
    const overdue = Math.abs(n)
    return `Overdue by ${overdue} day${overdue === 1 ? '' : 's'}`
  }
  return `${n} day${n === 1 ? '' : 's'} left`
}

function openLinkedCard(url, onSwitchView, event) {
  if (!url || !onSwitchView) return
  if (
    event.defaultPrevented ||
    event.button !== 0 ||
    event.metaKey ||
    event.ctrlKey ||
    event.shiftKey ||
    event.altKey
  ) {
    return
  }
  event.preventDefault()
  onSwitchView('board', url)
}

function openObjective(objective, onSwitchView) {
  const key = encodeURIComponent(objective.key || '')
  window.history.pushState({}, '', key ? `/objectives?objective=${key}` : '/objectives')
  onSwitchView?.('objectives')
}

function NeedsYouItem({ card, onSwitchView }) {
  return (
    <a
      href={card.url || undefined}
      onClick={(event) => openLinkedCard(card.url, onSwitchView, event)}
      className="border border-amber-200 dark:border-amber-800 rounded-xl p-3 bg-amber-50/50 dark:bg-amber-950/20 flex flex-col gap-1 min-h-[44px] text-inherit no-underline"
    >
      <p className="text-sm font-medium leading-snug line-clamp-2">{card.title}</p>
      <p className="text-[11px] text-muted">
        {card.key} · {card.blocked_reason}
      </p>
    </a>
  )
}

function LinkedCardRow({ card, onSwitchView }) {
  return (
    <a
      href={card.url || undefined}
      onClick={(event) => openLinkedCard(card.url, onSwitchView, event)}
      className="border border-border rounded-lg p-2.5 flex flex-col gap-1 min-h-[44px] text-inherit no-underline"
    >
      <p className="text-sm leading-snug line-clamp-2">{card.title}</p>
      <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
        <span className="font-mono text-muted">{card.key}</span>
        {card.predicted_effect && <span className="text-muted">{card.predicted_effect}</span>}
        {card.verdict && (
          <span className={`px-1.5 py-0.5 rounded border ${verdictClass(card.verdict)}`}>{card.verdict}</span>
        )}
        {!card.verdict && !card.predicted_effect && card.status && (
          <span className="text-muted">{card.status}</span>
        )}
      </div>
    </a>
  )
}

function ObjectiveStripCard({ card, onSwitchView, className = '' }) {
  const [expanded, setExpanded] = useState(false)
  const primary = card.primary_kr
  const health = primary?.health || card.health
  const showTheater = card.activity_without_outcome || primary?.activity_without_outcome
  const forecastFooter =
    primary?.cycle_forecast != null && primary.measurable
      ? `Forecast at cycle end · ~${primary.cycle_forecast}${primary.unit ? ` ${primary.unit}` : ''}`
      : null
  const detailsId = `goals-details-${card.key}`

  const navigate = () => openObjective(card, onSwitchView)

  return (
    <article className={`card p-3 sm:p-4 flex flex-col gap-3 min-w-0 snap-start ${className}`}>
      <button type="button" onClick={navigate} className="text-left w-full min-w-0">
        <div className="flex flex-wrap items-center gap-2 mb-1">
          <span className="text-[11px] font-mono text-muted">{card.key}</span>
          {card.board_name && (
            <span className="text-[10px] px-1.5 py-0.5 rounded-md bg-surface border border-border text-muted">
              {card.board_name}
            </span>
          )}
          <span className={`text-[10px] px-1.5 py-0.5 rounded-md border ${healthClass(health)}`}>
            {healthLabel(health)}
          </span>
          {showTheater && (
            <span
              className="text-[10px] px-1.5 py-0.5 rounded-md border border-amber-300 bg-amber-50 text-amber-900 dark:bg-amber-950/40 dark:text-amber-200 dark:border-amber-700"
              title="Cards completed recently, but this key result has barely moved"
            >
              Activity without outcome
            </span>
          )}
        </div>
        <h3 className="font-semibold text-sm leading-snug line-clamp-2">{card.title}</h3>
        <p className="text-2xl sm:text-3xl font-semibold tracking-tight mt-2 leading-none break-words">
          {headlineKr(primary)}
        </p>
        {primary?.measurable && (
          <p className="text-[11px] text-muted mt-2">
            {primary.source}
            {primary.last_updated_at ? ` · updated ${formatRelative(primary.last_updated_at)}` : ''}
          </p>
        )}
      </button>

      <ProgressTrack
        value={primary?.progress ?? card.progress}
        expected={primary?.expected_progress ?? card.expected_progress}
        label="Pace vs cycle"
        footer={
          forecastFooter
            ? `${daysLeftLabel(card.days_remaining)} · ${forecastFooter}`
            : daysLeftLabel(card.days_remaining)
        }
      />

      <button
        type="button"
        aria-expanded={expanded}
        aria-controls={detailsId}
        onClick={() => setExpanded((v) => !v)}
        className="lg:hidden text-sm btn-secondary w-full min-h-[44px] flex items-center justify-center gap-2"
      >
        {expanded ? 'Hide details' : 'Key results & linked cards'}
        <span aria-hidden="true">{expanded ? '▴' : '▾'}</span>
      </button>

      <div id={detailsId} className={`space-y-3 min-w-0 ${expanded ? 'block' : 'hidden lg:block'}`}>
        {card.secondary_krs?.length > 0 && (
          <section className="space-y-2">
            <p className="text-xs font-medium text-muted">Key results</p>
            {card.secondary_krs.map((kr) => (
              <div key={kr.id} className="space-y-1">
                <div className="flex justify-between gap-2 text-[11px]">
                  <span className="truncate">{kr.title}</span>
                  <span className="text-muted flex-shrink-0">
                    {kr.measurable ? `${kr.current} / ${kr.target}` : '—'}
                    {kr.measurable ? ` · ${percentLabel(kr.progress)}` : ''}
                  </span>
                </div>
                <MiniProgress value={kr.progress} />
              </div>
            ))}
          </section>
        )}

        {card.top_linked_cards?.length > 0 && (
          <section className="space-y-2">
            <p className="text-xs font-medium text-muted">Top linked cards</p>
            {card.top_linked_cards.map((linked) => (
              <LinkedCardRow key={linked.key || linked.ticket_id} card={linked} onSwitchView={onSwitchView} />
            ))}
          </section>
        )}

        {card.needs_you_cards?.length > 0 && (
          <section className="space-y-2">
            <p className="text-xs text-muted">Needs you</p>
            <div className="grid gap-2">
              {card.needs_you_cards.map((need) => (
                <NeedsYouItem key={need.key || need.ticket_id} card={need} onSwitchView={onSwitchView} />
              ))}
            </div>
          </section>
        )}
      </div>

      <button type="button" onClick={navigate} className="hidden lg:inline-flex text-xs btn-ghost self-start min-h-[32px]">
        Open full objective
      </button>
    </article>
  )
}

export default function GoalsStrip({ goals, onSwitchView }) {
  if (!goals?.length) return null
  const multi = goals.length > 2
  return (
    <section aria-label="Goals" className="min-w-0">
      <div className="flex items-baseline justify-between gap-2 mb-2">
        <h3 className="text-sm font-semibold">Goals</h3>
        <button type="button" onClick={() => onSwitchView?.('objectives')} className="text-xs btn-ghost min-h-[32px] px-2">
          All objectives
        </button>
      </div>
      <div
        className={
          multi
            ? 'flex gap-3 overflow-x-auto snap-x snap-mandatory pb-1 -mx-1 px-1 scrollbar-hide'
            : 'grid gap-3 grid-cols-1 md:grid-cols-2'
        }
      >
        {goals.map((card) => (
          <ObjectiveStripCard
            key={card.key}
            card={card}
            onSwitchView={onSwitchView}
            className={multi ? 'flex-none w-[min(100%,20rem)]' : ''}
          />
        ))}
      </div>
    </section>
  )
}