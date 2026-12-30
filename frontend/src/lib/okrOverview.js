import { healthLabel } from './okr.js'

export const HEALTH_ORDER = ['on_track', 'at_risk', 'off_track', 'unmeasured']

export const HEALTH_CHART_COLOR = {
  on_track: '#059669',
  at_risk: '#d97706',
  off_track: '#dc2626',
  unmeasured: '#64748b',
}

function asRatio(value) {
  if (value == null || value === '' || typeof value === 'boolean') return null
  const num = Number(value)
  if (!Number.isFinite(num)) return null
  return Math.max(0, Math.min(1, num))
}

function isKeyChar(ch) {
  return Boolean(ch) && /[0-9A-Za-z]/.test(ch)
}

function textMentionsKey(text, key) {
  if (!key) return false
  let start = 0
  while (start <= text.length - key.length) {
    const index = text.indexOf(key, start)
    if (index === -1) return false
    const before = index > 0 ? text[index - 1] : ''
    const after = index + key.length < text.length ? text[index + key.length] : ''
    if (!isKeyChar(before) && !isKeyChar(after)) return true
    start = index + 1
  }
  return false
}

export function cycleOptions(objectives) {
  const seen = new Set()
  const cycles = []
  for (const objective of objectives || []) {
    const cycle = String(objective?.cycle || '').trim()
    if (!cycle || seen.has(cycle)) continue
    seen.add(cycle)
    cycles.push(cycle)
  }
  return cycles.sort((a, b) => a.localeCompare(b))
}

export function filterObjectivesByCycle(objectives, cycle) {
  const wanted = String(cycle || '').trim()
  if (!wanted || wanted === 'all') return [...(objectives || [])]
  return (objectives || []).filter((objective) => String(objective?.cycle || '').trim() === wanted)
}

export function healthCountsFromObjectives(objectives) {
  const counts = {
    objectives: (objectives || []).length,
    key_results: 0,
    on_track: 0,
    at_risk: 0,
    off_track: 0,
    unmeasured: 0,
    activity_without_outcome: 0,
  }
  for (const objective of objectives || []) {
    for (const kr of objective.key_results || []) {
      counts.key_results += 1
      const health = kr.health || 'unmeasured'
      if (health in counts) counts[health] += 1
      else counts.unmeasured += 1
      if (kr.activity_without_outcome) counts.activity_without_outcome += 1
    }
  }
  return counts
}

export function healthChartRows(counts) {
  return HEALTH_ORDER.map((health) => ({
    name: health,
    label: healthLabel(health),
    amount: Number(counts?.[health] || 0),
    color: HEALTH_CHART_COLOR[health],
  })).filter((row) => row.amount > 0)
}

export function objectivePaceRows(objectives) {
  return (objectives || []).map((objective) => {
    const actual = asRatio(objective.progress)
    const expected = asRatio(objective.expected_progress)
    const title = objective.title || objective.key
    return {
      key: objective.key,
      label: title && title !== objective.key ? `${objective.key} · ${title}` : objective.key,
      title,
      actual,
      expected: expected == null ? 0 : expected,
      measurable: actual != null,
    }
  })
}

function measurableKrsFromGoal(goal) {
  const rows = []
  if (goal?.primary_kr) rows.push(goal.primary_kr)
  for (const kr of goal?.secondary_krs || []) rows.push(kr)
  return rows.filter((kr) => kr && kr.measurable && asRatio(kr.progress) != null)
}

export function goalPaceRows(goals) {
  return (goals || []).map((goal) => {
    const krs = measurableKrsFromGoal(goal)
    const goalProgress = asRatio(goal.progress)
    const measurable = krs.length > 0 || goalProgress != null
    const actual =
      goalProgress ??
      (krs.length ? krs.reduce((sum, kr) => sum + asRatio(kr.progress), 0) / krs.length : null)
    const expectedKrs = krs.filter((kr) => asRatio(kr.expected_progress) != null)
    const expected =
      asRatio(goal.expected_progress) ??
      (expectedKrs.length
        ? expectedKrs.reduce((sum, kr) => sum + asRatio(kr.expected_progress), 0) / expectedKrs.length
        : 0)
    return {
      key: goal.key,
      label: goal.key,
      title: goal.title || goal.key,
      actual: measurable ? actual : null,
      expected: expected || 0,
      measurable,
    }
  })
}

export function krPaceRows(objectives) {
  const rows = []
  for (const objective of objectives || []) {
    for (const [krIndex, kr] of (objective.key_results || []).entries()) {
      if (!kr?.measurable) continue
      const actual = asRatio(kr.progress)
      if (actual == null) continue
      rows.push({
        key: `${objective.key}:${kr.id || kr.title || 'kr'}:${krIndex}`,
        objectiveKey: objective.key,
        label: `${objective.key} · ${kr.title}`,
        title: kr.title,
        actual,
        expected: asRatio(kr.expected_progress) ?? asRatio(objective.expected_progress) ?? 0,
        health: kr.health || 'unmeasured',
      })
    }
  }
  rows.sort((a, b) => a.actual - a.expected - (b.actual - b.expected))
  return rows
}

export function briefingHeadlineFromStats(stats) {
  const parts = []
  if (stats?.off_track) parts.push(`${stats.off_track} KR(s) off track`)
  if (stats?.unmeasured) parts.push(`${stats.unmeasured} still unmeasured`)
  if (stats?.activity_without_outcome) parts.push('work is shipping without moving outcomes')
  if (!parts.length) parts.push('Cycle is roughly on the expected path')
  const text = parts.join(' · ')
  return `${text.charAt(0).toUpperCase()}${text.slice(1)}.`
}

export function briefingLinesForCycle(lines, objectives) {
  const keys = new Set((objectives || []).map((objective) => objective.key).filter(Boolean))
  if (!keys.size) return []
  return (lines || []).filter((line) => {
    const text = String(line || '')
    for (const key of keys) {
      if (textMentionsKey(text, key)) return true
    }
    return false
  })
}
