export function isActor(value) {
  return Boolean(value && typeof value === 'object' && value.type && value.id)
}

export function actorLabel(actor) {
  if (!isActor(actor)) {
    const text = String(actor || '').trim()
    return text || 'Unassigned'
  }
  return String(actor.display_name || actor.id || 'Unknown')
}

export function actorKey(actor) {
  if (!isActor(actor)) return ''
  return String(actor.id || '').trim().toLowerCase()
}

export function actorInitials(actor) {
  const label = actorLabel(actor)
  const parts = label.split(/[\s_-]+/).filter(Boolean)
  if (!parts.length) return '?'
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase()
  return `${parts[0][0] || ''}${parts[1][0] || ''}`.toUpperCase()
}

export function ticketMatchesAssigneeFilter(ticket, filter) {
  const wanted = String(filter || '').trim().toLowerCase()
  if (!wanted || wanted === 'all') return true
  if (wanted === 'unassigned') return !isActor(ticket?.assignee)
  const assignee = ticket?.assignee
  if (!isActor(assignee)) return false
  const id = actorKey(assignee)
  const name = actorLabel(assignee).toLowerCase()
  return wanted === id || wanted === name
}

export const ASSIGNEE_FILTER_OPTIONS = [
  { value: '', label: 'All assignees' },
  { value: 'unassigned', label: 'Unassigned' },
  { value: 'marcus', label: 'Marcus' },
  { value: 'cursor', label: 'Cursor' },
  { value: 'claude', label: 'Claude' },
  { value: 'grok', label: 'Grok' },
  { value: 'pm', label: 'Product' },
]

export const ASSIGNEE_PICKER_OPTIONS = [
  { value: '', label: 'Unassigned', actor: null },
  { value: 'marcus', label: 'Marcus', actor: { type: 'human', id: 'marcus', display_name: 'Marcus' } },
  { value: 'cursor', label: 'Cursor', actor: { type: 'agent', id: 'cursor', display_name: 'Cursor' } },
  { value: 'claude', label: 'Claude', actor: { type: 'agent', id: 'claude', display_name: 'Claude' } },
  { value: 'grok', label: 'Grok', actor: { type: 'agent', id: 'grok', display_name: 'Grok' } },
  { value: 'pm', label: 'Product', actor: { type: 'agent', id: 'pm', display_name: 'Product' } },
  { value: 'cto', label: 'CTO', actor: { type: 'agent', id: 'cto', display_name: 'CTO' } },
]

export function assigneeFormValue(assignee) {
  if (!isActor(assignee)) return ''
  return actorKey(assignee) || actorLabel(assignee).toLowerCase()
}

export function assigneeFromFormValue(value) {
  const wanted = String(value || '').trim()
  if (!wanted) return null
  const match = ASSIGNEE_PICKER_OPTIONS.find((row) => row.value === wanted)
  if (match) return match.actor
  return { type: 'human', id: wanted, display_name: wanted }
}