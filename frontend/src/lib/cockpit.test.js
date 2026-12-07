import assert from 'node:assert/strict'
import test from 'node:test'
import { timeAgo } from './timeAgo.js'

const now = Date.parse('2026-06-15T12:00:00.000Z')

test('timeAgo formats past timestamps', () => {
  assert.equal(timeAgo('2026-06-15T11:59:30.000Z', now), 'now')
  assert.equal(timeAgo('2026-06-15T11:00:00.000Z', now), '1h')
  assert.equal(timeAgo('', now), '')
})

test('timeAgo formats a future scheduled time', () => {
  assert.equal(timeAgo('2026-06-15T12:00:30.000Z', now), 'in 1m')
  assert.equal(timeAgo('2026-06-15T14:00:00.000Z', now), 'in 2h')
  assert.equal(timeAgo('2026-06-18T12:00:00.000Z', now), 'in 3d')
})
