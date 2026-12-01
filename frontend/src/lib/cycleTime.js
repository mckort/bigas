/** Format cycle-time hours from the board / cockpit API. */

export function formatHours(hours) {
  if (hours == null || Number.isNaN(Number(hours))) return ''
  const h = Number(hours)
  if (h < 0) return ''
  if (h < 1) {
    const mins = Math.max(1, Math.round(h * 60))
    return `${mins}m`
  }
  if (h < 48) {
    const rounded = h < 10 ? Math.round(h * 10) / 10 : Math.round(h)
    return `${rounded}h`
  }
  const days = Math.floor(h / 24)
  const rem = Math.round(h - days * 24)
  if (rem <= 0) return `${days}d`
  return `${days}d ${rem}h`
}

export function hoursBetween(startIso, endIso) {
  if (!startIso || !endIso) return null
  const start = Date.parse(startIso)
  const end = Date.parse(endIso)
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return null
  return (end - start) / 3600000
}

function resolveHours(ticket, field, endIso) {
  if (ticket?.[field] != null) return Number(ticket[field])
  if (!endIso) return null
  return hoursBetween(ticket?.in_progress_at, endIso)
}

/** Statuses that are not an open In Progress stretch, even if the stamp remains. */
const IDLE_CYCLE_STATUSES = new Set(['Done', 'To Do', 'Backlog'])

/** One-line summary for a card: to PR and/or to merge (or elapsed while open). */
export function cycleTimeLabel(ticket, { nowIso } = {}) {
  if (!ticket) return ''
  const toPr = formatHours(resolveHours(ticket, 'hours_to_pr', ticket.pr_created_at))
  const toMerge = formatHours(resolveHours(ticket, 'hours_to_merge', ticket.pr_merged_at))
  if (toPr && toMerge) return `PR ${toPr} · done ${toMerge}`
  if (toMerge) return `Done ${toMerge}`
  if (toPr) return `PR ${toPr}`
  if (
    ticket.in_progress_at &&
    !ticket.pr_merged_at &&
    !ticket.done_at &&
    !IDLE_CYCLE_STATUSES.has(ticket.status)
  ) {
    const elapsed = formatHours(hoursBetween(ticket.in_progress_at, nowIso || new Date().toISOString()))
    return elapsed ? `In progress ${elapsed}` : ''
  }
  return ''
}
