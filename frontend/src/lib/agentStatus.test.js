import assert from 'node:assert/strict'
import test from 'node:test'
import { agentTimeLabel, mergeAgentStatus } from './agentStatus.js'

test('agentTimeLabel shows cycle stamps for Implement and hours for others', () => {
  assert.equal(
    agentTimeLabel({
      id: 'implement',
      avg_hours_to_pr: 1,
      avg_hours_to_merge: 1.1,
    }),
    'PR 1h · done 1.1h',
  )
  assert.equal(agentTimeLabel({ id: 'autofix', avg_hours: 0.5 }), '30m')
  assert.equal(agentTimeLabel({ id: 'research', avg_hours: null }), '')
})

test('mergeAgentStatus overlays week stage averages onto Research and Design', () => {
  const rows = mergeAgentStatus(
    {
      avg_hours_to_pr: 2,
      avg_hours_to_merge: 3,
      cycle_sample_count: 4,
      cycle_pr_sample_count: 4,
      avg_research_hours: 0.2,
      research_sample_count: 5,
      avg_design_hours: 0.4,
      design_sample_count: 3,
    },
    {
      ai: {
        agents: [
          { id: 'research', label: 'Research', avg_hours: 0.01, cost_usd: 1 },
          { id: 'design', label: 'Design', avg_hours: 0.02, cost_usd: 1 },
          { id: 'implement', label: 'Implement' },
          { id: 'autofix', label: 'Autofix', avg_hours: 0.5 },
          { id: 'pr_review', label: 'PR review', avg_hours: 0.05 },
        ],
      },
    },
  )
  const byId = Object.fromEntries(rows.map((row) => [row.id, row]))
  assert.equal(byId.research.avg_hours, 0.2)
  assert.equal(byId.design.avg_hours, 0.4)
  assert.equal(byId.implement.avg_hours_to_pr, 2)
  assert.equal(byId.autofix.avg_hours, 0.5)
})
