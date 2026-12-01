import assert from 'node:assert/strict'
import test from 'node:test'
import { cycleTimeLabel, formatHours, hoursBetween } from './cycleTime.js'

test('formatHours formats minutes, hours, and days', () => {
  assert.equal(formatHours(0.5), '30m')
  assert.equal(formatHours(2.4), '2.4h')
  assert.equal(formatHours(50), '2d 2h')
})

test('cycleTimeLabel shows elapsed while in progress', () => {
  const now = new Date('2026-06-15T12:00:00.000Z')
  const start = new Date(now.getTime() - 2 * 3600000).toISOString()
  const label = cycleTimeLabel(
    { status: 'In Progress', in_progress_at: start },
    { nowIso: now.toISOString() },
  )
  assert.equal(label, 'In progress 2h')
})

test('cycleTimeLabel does not invent PR and done labels without milestone stamps', () => {
  const now = new Date()
  const start = new Date(now.getTime() - 3 * 24 * 3600000).toISOString()
  const label = cycleTimeLabel(
    { status: 'In Progress (AI)', in_progress_at: start },
    { nowIso: now.toISOString() },
  )
  assert.equal(label, 'In progress 3d')
})

test('cycleTimeLabel hides elapsed time once the card leaves in progress', () => {
  const now = new Date('2026-06-15T12:00:00.000Z')
  const start = new Date(now.getTime() - 18 * 24 * 3600000).toISOString()
  const nowIso = now.toISOString()
  for (const status of ['Done', 'To Do', 'Backlog']) {
    assert.equal(cycleTimeLabel({ status, in_progress_at: start }, { nowIso }), '')
  }
  assert.equal(
    cycleTimeLabel({ status: 'In Progress', done_at: start, in_progress_at: start }, { nowIso }),
    '',
  )
})

test('cycleTimeLabel shows PR and merge durations from stamps', () => {
  const label = cycleTimeLabel({
    in_progress_at: '2026-11-11T08:00:00.000Z',
    pr_created_at: '2026-11-11T10:00:00.000Z',
    pr_merged_at: '2026-11-11T14:00:00.000Z',
  })
  assert.equal(label, 'PR 2h · done 6h')
})

test('hoursBetween requires an explicit end and rejects an inverted range', () => {
  assert.equal(hoursBetween('2026-11-11T10:00:00.000Z'), null)
  assert.equal(hoursBetween('2026-11-11T10:00:00.000Z', undefined), null)
  assert.equal(hoursBetween('2026-11-11T12:00:00Z', '2026-11-11T10:00:00Z'), null)
  assert.equal(hoursBetween('2026-11-11T10:00:00Z', '2026-11-11T12:00:00Z'), 2)
})
