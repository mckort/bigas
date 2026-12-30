import assert from 'node:assert/strict'
import test from 'node:test'
import {
  briefingHeadlineFromStats,
  briefingLinesForCycle,
  cycleOptions,
  filterObjectivesByCycle,
  goalPaceRows,
  healthChartRows,
  healthCountsFromObjectives,
  krPaceRows,
  objectivePaceRows,
} from './okrOverview.js'

const objectives = [
  {
    key: 'BIG-44',
    cycle: '2026-Q4',
    title: 'Open source',
    progress: 0,
    expected_progress: 0.99,
    key_results: [
      { id: 'kr-a', title: 'Stars', measurable: true, progress: 0, expected_progress: 0.99, health: 'off_track' },
      { id: 'kr-b', title: 'Forks', measurable: true, progress: 0, expected_progress: 0.99, health: 'off_track', activity_without_outcome: true },
    ],
  },
  {
    key: 'MYL-23',
    cycle: '2027-Q1',
    title: 'Signups',
    progress: 0.34,
    expected_progress: 0.14,
    key_results: [
      { id: 'kr-c', title: 'Search', measurable: true, progress: 0.38, expected_progress: 0.14, health: 'on_track' },
      { id: 'kr-d', title: 'Signup rate', measurable: false, progress: null, health: 'unmeasured' },
    ],
  },
]

test('cycleOptions lists unique cycles', () => {
  assert.deepEqual(cycleOptions(objectives), ['2026-Q4', '2027-Q1'])
})

test('filterObjectivesByCycle keeps one cycle or all', () => {
  assert.equal(filterObjectivesByCycle(objectives, 'all').length, 2)
  assert.deepEqual(
    filterObjectivesByCycle(objectives, '2026-Q4').map((item) => item.key),
    ['BIG-44'],
  )
})

test('healthCountsFromObjectives counts KR health and theater', () => {
  const counts = healthCountsFromObjectives(objectives)
  assert.equal(counts.objectives, 2)
  assert.equal(counts.key_results, 4)
  assert.equal(counts.off_track, 2)
  assert.equal(counts.on_track, 1)
  assert.equal(counts.unmeasured, 1)
  assert.equal(counts.activity_without_outcome, 1)
})

test('healthChartRows keeps health order and drops empty buckets', () => {
  const rows = healthChartRows({ on_track: 1, at_risk: 0, off_track: 2, unmeasured: 1 })
  assert.deepEqual(
    rows.map((row) => row.name),
    ['on_track', 'off_track', 'unmeasured'],
  )
  assert.equal(rows[0].label, 'On track')
  assert.equal(rows[0].amount, 1)
  assert.equal(rows[1].label, 'Off track')
  assert.equal(rows[1].amount, 2)
  assert.equal(rows[2].label, 'Unmeasured')
  assert.equal(rows[2].amount, 1)
  assert.ok(rows.every((row) => row.color))
})

test('healthChartRows returns no rows when counts are empty', () => {
  assert.deepEqual(healthChartRows({}), [])
  assert.deepEqual(healthChartRows(null), [])
})

test('objectivePaceRows uses mean progress and expected pace', () => {
  const rows = objectivePaceRows(objectives)
  assert.equal(rows[0].actual, 0)
  assert.equal(rows[0].expected, 0.99)
  assert.equal(rows[0].label, 'BIG-44 · Open source')
  assert.equal(rows[1].actual, 0.34)
})

test('objectivePaceRows treats null progress as unmeasured', () => {
  const rows = objectivePaceRows([
    { key: 'BIG-1', title: 'Unmeasured', progress: null, expected_progress: 0.5 },
    { key: 'BIG-2', title: 'Empty', progress: '', expected_progress: '' },
  ])
  assert.equal(rows[0].measurable, false)
  assert.equal(rows[1].measurable, false)
  assert.equal(rows[0].actual, null)
  assert.equal(rows[1].actual, null)
})

test('krPaceRows skips unmeasured KRs and sorts by gap to expected', () => {
  const rows = krPaceRows(objectives)
  assert.equal(rows.length, 3)
  assert.equal(rows[0].title, 'Stars')
  assert.ok(rows[0].actual - rows[0].expected < rows[2].actual - rows[2].expected)
})

test('krPaceRows keys stay unique when KRs share a title and lack ids', () => {
  const rows = krPaceRows([
    {
      key: 'BIG-1',
      expected_progress: 0.5,
      key_results: [
        { title: 'Shared', measurable: true, progress: 0.1, expected_progress: 0.5 },
        { title: 'Shared', measurable: true, progress: 0.2, expected_progress: 0.5 },
      ],
    },
  ])
  assert.equal(rows.length, 2)
  assert.notEqual(rows[0].key, rows[1].key)
})

test('krPaceRows skips measurable KRs with null progress and falls back expected pace', () => {
  const rows = krPaceRows([
    {
      key: 'BIG-1',
      expected_progress: 0.5,
      key_results: [
        { id: 'missing', title: 'Missing', measurable: true, progress: null, expected_progress: null },
        { id: 'live', title: 'Live', measurable: true, progress: 0.2, expected_progress: null },
      ],
    },
  ])
  assert.equal(rows.length, 1)
  assert.equal(rows[0].title, 'Live')
  assert.equal(rows[0].expected, 0.5)
})

test('goalPaceRows averages measurable cockpit KRs when mean is missing', () => {
  const rows = goalPaceRows([
    {
      key: 'VFA-367',
      title: 'System of record',
      primary_kr: { measurable: true, progress: 0, expected_progress: 0.29 },
      secondary_krs: [{ measurable: true, progress: 0.2, expected_progress: 0.29 }],
    },
  ])
  assert.equal(rows[0].actual, 0.1)
  assert.equal(rows[0].expected, 0.29)
})

test('goalPaceRows falls back to KR mean when goal progress is null', () => {
  const rows = goalPaceRows([
    {
      key: 'VFA-367',
      title: 'System of record',
      progress: null,
      expected_progress: null,
      primary_kr: { measurable: true, progress: 0.4, expected_progress: 0.2 },
      secondary_krs: [{ measurable: true, progress: null, expected_progress: 0.2 }],
    },
  ])
  assert.equal(rows[0].actual, 0.4)
  assert.equal(rows[0].expected, 0.2)
  assert.equal(rows[0].measurable, true)
})

test('goalPaceRows marks goals without measurable progress as unmeasured', () => {
  const rows = goalPaceRows([
    {
      key: 'VFA-1',
      title: 'No score yet',
      progress: null,
      expected_progress: 0.4,
      primary_kr: { measurable: false, progress: null, expected_progress: 0.4 },
    },
  ])
  assert.equal(rows[0].measurable, false)
  assert.equal(rows[0].actual, null)
})

test('goalPaceRows averages expected pace only across KRs that have it', () => {
  const rows = goalPaceRows([
    {
      key: 'VFA-367',
      title: 'System of record',
      progress: null,
      expected_progress: null,
      primary_kr: { measurable: true, progress: 0.4, expected_progress: 0.4 },
      secondary_krs: [{ measurable: true, progress: 0.2, expected_progress: null }],
    },
  ])
  assert.ok(Math.abs(rows[0].actual - 0.3) < 1e-9)
  assert.equal(rows[0].expected, 0.4)
  assert.equal(rows[0].measurable, true)
})

test('briefingHeadlineFromStats matches the dashboard headline shape', () => {
  assert.equal(
    briefingHeadlineFromStats({ off_track: 5, unmeasured: 4 }),
    '5 KR(s) off track · 4 still unmeasured.',
  )
  assert.equal(briefingHeadlineFromStats({}), 'Cycle is roughly on the expected path.')
})

test('briefingLinesForCycle keeps lines for visible objectives', () => {
  const lines = ['BIG-44: Share on X', 'MYL-23: Directories', 'Unrelated']
  assert.deepEqual(briefingLinesForCycle(lines, filterObjectivesByCycle(objectives, '2026-Q4')), [
    'BIG-44: Share on X',
  ])
})

test('briefingLinesForCycle does not match prefix ticket keys', () => {
  const lines = ['BIG-44: Share on X', 'BIG-4: Old item', 'BIG-10: Ten', 'BIG-1: One']
  assert.deepEqual(briefingLinesForCycle(lines, [{ key: 'BIG-4' }, { key: 'BIG-1' }]), [
    'BIG-4: Old item',
    'BIG-1: One',
  ])
})
