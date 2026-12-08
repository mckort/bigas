export const DECISIONS = ['', 'allowed', 'approved', 'held', 'denied', 'denied_by_owner']
export const EXEC_STATUSES = ['', 'success', 'failure', 'aborted', 'pending', 'pending_approval']

export function decisionBadgeClass(decision) {
  if (decision === 'allowed' || decision === 'approved') {
    return 'bg-green-500/15 text-green-700 dark:text-green-300'
  }
  if (decision === 'denied' || decision === 'denied_by_owner') {
    return 'bg-red-500/15 text-red-700 dark:text-red-300'
  }
  if (decision === 'held') {
    return 'bg-amber-500/15 text-amber-800 dark:text-amber-200'
  }
  return 'bg-surface-muted text-muted'
}

export function execStatusBadgeClass(execStatus) {
  if (execStatus === 'success') {
    return 'bg-green-500/15 text-green-700 dark:text-green-300'
  }
  if (execStatus === 'failure' || execStatus === 'aborted') {
    return 'bg-red-500/15 text-red-700 dark:text-red-300'
  }
  if (execStatus === 'pending' || execStatus === 'pending_approval') {
    return 'bg-amber-500/15 text-amber-800 dark:text-amber-200'
  }
  return 'bg-surface-muted text-muted'
}

export function formatAuditTime(ts) {
  if (!ts) return '—'
  try {
    return new Date(Number(ts) * 1000).toLocaleString()
  } catch {
    return '—'
  }
}