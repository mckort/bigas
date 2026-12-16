import assert from 'node:assert/strict'
import test from 'node:test'
import { boostLimitsPayload, permanentLimitsPayload } from './agentLimitDraft.js'

const limits = [
  {
    key: 'proposals_per_day',
    label: 'proposals per day',
    max: 200,
    default: 20,
    permanent_max: 40,
    overridden: true,
    boosted: true,
  },
  {
    key: 'calls_per_hour',
    label: 'calls per hour',
    max: 300,
    default: 300,
    permanent_max: 300,
    overridden: false,
    boosted: false,
  },
]

test('saving one limit does not promote an untouched 24h boost', () => {
  const payload = permanentLimitsPayload(limits, {
    proposals_per_day: 200,
    calls_per_hour: 400,
  })
  assert.deepEqual(payload, {
    proposals_per_day: 40,
    calls_per_hour: 400,
  })
})

test('saving keeps an unboosted custom override the user did not edit', () => {
  const rows = [
    {
      key: 'proposals_per_day',
      max: 40,
      default: 20,
      permanent_max: 40,
      overridden: true,
      boosted: false,
    },
    {
      key: 'calls_per_hour',
      max: 300,
      default: 300,
      permanent_max: 300,
      overridden: false,
      boosted: false,
    },
  ]
  assert.deepEqual(
    permanentLimitsPayload(rows, { proposals_per_day: 40, calls_per_hour: 100 }),
    { proposals_per_day: 40, calls_per_hour: 100 },
  )
})

test('saving omits a boost that has no permanent override', () => {
  const rows = [
    {
      key: 'proposals_per_day',
      max: 200,
      default: 20,
      permanent_max: 20,
      overridden: false,
      boosted: true,
    },
    limits[1],
  ]
  assert.deepEqual(
    permanentLimitsPayload(rows, { proposals_per_day: 200, calls_per_hour: 400 }),
    { calls_per_hour: 400 },
  )
})

test('raise ignores values at or below the permanent baseline', () => {
  const payload = boostLimitsPayload(limits, {
    proposals_per_day: 20,
    calls_per_hour: 300,
  })
  assert.deepEqual(payload, {})
})

test('raise does not resubmit an untouched boost', () => {
  const payload = boostLimitsPayload(limits, {
    proposals_per_day: 200,
    calls_per_hour: 400,
  })
  assert.deepEqual(payload, { calls_per_hour: 400 })
})

test('raise includes a value edited above the saved permanent max', () => {
  const payload = boostLimitsPayload(limits, {
    proposals_per_day: 250,
    calls_per_hour: 300,
  })
  assert.deepEqual(payload, { proposals_per_day: 250 })
})
