import { useState } from 'react'
import ProgressTrack, { MiniProgress } from '../okr/ProgressTrack'
import { healthLabel, percentLabel } from '../../lib/okr'

const PREVIEW_LINKED = 2
const PREVIEW_NEEDS = 2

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
  const metric =
    primary.metric && primary.metric !== primary.title && primary.metric !== primary.unit
      ? ` ${primary.metric}`
      : ''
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
      className="border border-amber-200 dark:border-amber-800 rounded-lg px-2.5 py-1.5 bg-amber-50/50 dark:bg-amber-950/20 flex flex-col gap-0.5 min-h-[40px] text-inherit no-underline"
    >
      <p className="text-xs font-medium leading-snug line-clamp-1">{card.title}</p>
      <p className="text-[10px] text-muted truncate">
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
      className="border border-border rounded-lg px-2.5 py-1.5 flex items-center gap-2 min-h-[36px] text-inherit no-underline"
    >
      <p className="text-xs leading-snug line-clamp-1 min-w-0 flex-1">{card.title}</p>
      <div className="flex flex-wrap items-center gap-1 text-[10px] flex-shrink-0">
        <span className="font-mono text-muted">{card.key}</span>
        {card.verdict && (
          <span className={`px-1.5 py-0.5 rounded border ${verdictClass(card.verdict)}`}>{card.verdict}</span>
        )}
      </div>
    </a>
  )
}

function detailSummary(card) {
  const parts = []
  const krCount = card.secondary_krs?.length || 0
  const linkedCount = card.top_linked_cards?.length || 0
  const needsCount = card.needs_you_cards?.length || 0
  if (krCount) parts.push(`${krCount} KR${krCount === 1 ? '' : 's'}`)
  if (linkedCount) parts.push(`${linkedCount} linked`)
  if (needsCount) parts.push(`${needsCount} need${needsCount === 1 ? 's' : ''} you`)
  return parts.join(' · ')
}

function ObjectiveStripCard({ card, onSwitchView, className = '' }) {
  const [expanded, setExpanded] = useState(false)
  const primary = card.primary_kr
  const health = primary?.health || card.health
  const showTheater = card.activity_without_outcome || primary?.activity_without_outcome
  const forecastFooter =
    primary?.cycle_forecast != null && primary.measurable
      ? `Forecast · ~${primary.cycle_forecast}${primary.unit ? ` ${primary.unit}` : ''}`
      : null
  const detailsId = `goals-details-${card.key}`
  const summary = detailSummary(card)
  const hasDetails =
    (card.secondary_krs?.length || 0) + (card.top_linked_cards?.length || 0) + (card.needs_you_cards?.length || 0) > 0

  const navigate = () => openObjective(card, onSwitchView)
  const linkedPreview = (card.top_linked_cards || []).slice(0, PREVIEW_LINKED)
  const linkedExtra = Math.max(0, (card.top_linked_cards?.length || 0) - PREVIEW_LINKED)
  const needsPreview = (card.needs_you_cards || []).slice(0, PREVIEW_NEEDS)
  const needsExtra = Math.max(0, (card.needs_you_cards?.length || 0) - PREVIEW_NEEDS)

  return (
    <article className={`card p-2.5 sm:p-3 flex flex-col gap-2 min-w-0 snap-start ${className}`}>
      <button type="button" onClick={navigate} className="text-left w-full min-w-0">
        <div className="flex flex-wrap items-center gap-1.5 mb-1">
          <span className="text-[10px] font-mono text-muted">{card.key}</span>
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
        <p className="text-lg sm:text-xl font-semibold tracking-tight mt-1.5 leading-tight break-words">
          {headlineKr(primary)}
        </p>
        {primary?.measurable && (
          <p className="text-[10px] text-muted mt-1">
            {primary.source}
            {primary.last_updated_at ? ` · ${formatRelative(primary.last_updated_at)}` : ''}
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

      {hasDetails && (
        <button
          type="button"
          aria-expanded={expanded}
          aria-controls={detailsId}
          onClick={() => setExpanded((v) => !v)}
          className="text-xs btn-ghost w-full min-h-[36px] flex items-center justify-between gap-2 px-1"
        >
          <span className="truncate text-left text-muted">{summary || 'Details'}</span>
          <span aria-hidden="true" className="flex-shrink-0 text-muted">
            {expanded ? '▴' : '▾'}
          </span>
        </button>
      )}

      {hasDetails && (
        <div id={detailsId} className={`space-y-2 min-w-0 ${expanded ? 'block' : 'hidden'}`}>
          {card.secondary_krs?.length > 0 && (
            <section className="space-y-1.5">
              <p className="text-[10px] font-medium text-muted uppercase tracking-wide">Key results</p>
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

          {linkedPreview.length > 0 && (
            <section className="space-y-1.5">
              <p className="text-[10px] font-medium text-muted uppercase tracking-wide">Top linked cards</p>
              {linkedPreview.map((linked) => (
                <LinkedCardRow key={linked.key || linked.ticket_id} card={linked} onSwitchView={onSwitchView} />
              ))}
              {linkedExtra > 0 && (
                <button
                  type="button"
                  onClick={navigate}
                  className="text-[10px] text-muted underline underline-offset-2 hover:text-text px-0.5 py-1 text-left self-start min-h-[32px]"
                >
                  +{linkedExtra} more
                </button>
              )}
            </section>
          )}

          {needsPreview.length > 0 && (
            <section className="space-y-1.5">
              <p className="text-[10px] font-medium text-muted uppercase tracking-wide">Needs you</p>
              <div className="grid gap-1.5">
                {needsPreview.map((need) => (
                  <NeedsYouItem key={need.key || need.ticket_id} card={need} onSwitchView={onSwitchView} />
                ))}
              </div>
              {needsExtra > 0 && (
                <button
                  type="button"
                  onClick={navigate}
                  className="text-[10px] text-muted underline underline-offset-2 hover:text-text px-0.5 py-1 text-left self-start min-h-[32px]"
                >
                  +{needsExtra} more
                </button>
              )}
            </section>
          )}
        </div>
      )}

      <button type="button" onClick={navigate} className="text-xs btn-ghost self-start min-h-[32px] px-1">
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
      <div className="flex items-baseline justify-between gap-2 mb-1.5">
        <h3 className="text-sm font-semibold">Goals</h3>
        <button type="button" onClick={() => onSwitchView?.('objectives')} className="text-xs btn-ghost min-h-[32px] px-2">
          All objectives
        </button>
      </div>
      <div
        className={
          multi
            ? 'flex gap-2 overflow-x-auto snap-x snap-mandatory pb-1 -mx-1 px-1 scrollbar-hide'
            : 'grid gap-2 grid-cols-1 md:grid-cols-2'
        }
      >
        {goals.map((card) => (
          <ObjectiveStripCard
            key={card.key}
            card={card}
            onSwitchView={onSwitchView}
            className={multi ? 'flex-none w-[min(100%,18rem)]' : ''}
          />
        ))}
      </div>
    </section>
  )
}
