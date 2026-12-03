import { formatHours } from './cycleTime.js'

const FALLBACK_AGENTS = [
  { id: 'research', label: 'Research' },
  { id: 'design', label: 'Design' },
  { id: 'implement', label: 'Implement' },
  { id: 'autofix', label: 'Autofix' },
  { id: 'pr_review', label: 'PR review' },
]

/** Merge money agent cost/duration rows with week cycle/stage averages. */
export function mergeAgentStatus(week, money) {
  const fromMoney = Array.isArray(money?.ai?.agents) ? money.ai.agents : null
  const rows = (fromMoney && fromMoney.length ? fromMoney : FALLBACK_AGENTS).map((row) => ({
    id: row.id,
    label: row.label || row.id,
    cost_usd: row.cost_usd ?? null,
    calls: row.calls ?? null,
    cost_per_call: row.cost_per_call ?? null,
    budget_usd: row.budget_usd ?? null,
    avg_hours: row.avg_hours ?? null,
    avg_hours_to_pr: row.avg_hours_to_pr ?? null,
    avg_hours_to_merge: row.avg_hours_to_merge ?? null,
    cycle_sample_count: row.cycle_sample_count ?? null,
    cycle_pr_sample_count: row.cycle_pr_sample_count ?? null,
  }))
  return rows.map((row) => {
    if (!week) return row
    if (row.id === 'implement') {
      return {
        ...row,
        avg_hours_to_pr: week.avg_hours_to_pr ?? row.avg_hours_to_pr,
        avg_hours_to_merge: week.avg_hours_to_merge ?? row.avg_hours_to_merge,
        cycle_sample_count: week.cycle_sample_count ?? row.cycle_sample_count,
        cycle_pr_sample_count: week.cycle_pr_sample_count ?? row.cycle_pr_sample_count,
      }
    }
    if (row.id === 'research' && week.avg_research_hours != null) {
      return {
        ...row,
        avg_hours: week.avg_research_hours,
        cycle_sample_count: week.research_sample_count ?? row.cycle_sample_count,
      }
    }
    if (row.id === 'design' && week.avg_design_hours != null) {
      return {
        ...row,
        avg_hours: week.avg_design_hours,
        cycle_sample_count: week.design_sample_count ?? row.cycle_sample_count,
      }
    }
    return row
  })
}

export function agentTimeLabel(row) {
  if (!row) return ''
  if (row.id === 'implement') {
    const toPr = formatHours(row.avg_hours_to_pr)
    const toMerge = formatHours(row.avg_hours_to_merge)
    if (toPr && toMerge) return `PR ${toPr} · done ${toMerge}`
    if (toMerge) return `Done ${toMerge}`
    if (toPr) return `PR ${toPr}`
    return ''
  }
  return formatHours(row.avg_hours)
}

export function agentTileSummary(rows) {
  const implement = (rows || []).find((row) => row.id === 'implement')
  const time = agentTimeLabel(implement)
  const withCost = (rows || []).filter((row) => row.cost_usd != null && row.cost_usd > 0)
  const top = [...withCost].sort((a, b) => b.cost_usd - a.cost_usd)[0]
  const parts = []
  if (time) parts.push(time)
  if (top) parts.push(`${top.label} $${Number(top.cost_usd).toFixed(top.cost_usd < 10 ? 2 : 0)}`)
  return parts.join(' · ') || 'Averages for Research, Design, Implement…'
}
