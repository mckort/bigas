import assert from 'node:assert/strict'
import test from 'node:test'
import { mergeCockpitFreshness, mergeCockpitShipData, mergeShipPending } from './shipPending.js'

test('mergeShipPending keeps prior Next deploy while ahead is unknown', () => {
  const prev = [
    {
      key: 'BIG',
      ahead: true,
      deploy_ready: true,
      pending: [{ key: 'BIG-1', title: 'Cache paint' }],
      pending_count: 1,
    },
  ]
  const next = [{ key: 'BIG', ahead: null, deploy_ready: false, pending: [], pending_count: 0 }]
  const merged = mergeShipPending(prev, next)
  assert.equal(merged[0].pending[0].key, 'BIG-1')
  assert.equal(merged[0].pending_count, 1)
  assert.equal(merged[0].deploy_ready, true)
  assert.equal(merged[0].ahead, null)
})

test('mergeShipPending clears Next deploy when ahead is false', () => {
  const prev = [{ key: 'BIG', ahead: true, pending: [{ key: 'BIG-1', title: 'Old' }], pending_count: 1 }]
  const next = [{ key: 'BIG', ahead: false, pending: [], pending_count: 0, deploy_ready: false }]
  const merged = mergeShipPending(prev, next)
  assert.deepEqual(merged[0].pending, [])
  assert.equal(merged[0].ahead, false)
})

test('mergeShipPending trusts a fresh ahead=true payload', () => {
  const prev = [{ key: 'BIG', ahead: true, pending: [{ key: 'BIG-1', title: 'Old' }], pending_count: 1 }]
  const next = [
    {
      key: 'BIG',
      ahead: true,
      pending: [{ key: 'BIG-2', title: 'New' }],
      pending_count: 1,
      deploy_ready: true,
    },
  ]
  const merged = mergeShipPending(prev, next)
  assert.equal(merged[0].pending[0].key, 'BIG-2')
})

test('mergeCockpitShipData only rewrites ship pending fields', () => {
  const prev = {
    partial: false,
    working: [{ id: 'w1' }],
    ship: [{ key: 'BIG', ahead: true, pending: [{ key: 'BIG-1', title: 'Keep' }], pending_count: 1 }],
  }
  const next = {
    partial: false,
    working: [{ id: 'w2' }],
    ship: [{ key: 'BIG', ahead: null, pending: [], pending_count: 0 }],
  }
  const merged = mergeCockpitShipData(prev, next)
  assert.equal(merged.working[0].id, 'w2')
  assert.equal(merged.ship[0].pending[0].key, 'BIG-1')
})

test('mergeCockpitFreshness keeps board rows and updates ship ahead', () => {
  const prev = {
    partial: false,
    needs: [{ id: 'n1' }],
    ship: [{ key: 'BIG', ahead: null, pending: [], pending_count: 0 }],
  }
  const freshness = {
    partial: true,
    needs: null,
    ship: [
      {
        key: 'BIG',
        ahead: true,
        pending: [{ key: 'BIG-2', title: 'From git' }],
        pending_count: 1,
        deploy_ready: true,
      },
    ],
  }
  const merged = mergeCockpitFreshness(prev, freshness)
  assert.equal(merged.needs[0].id, 'n1')
  assert.equal(merged.ship[0].pending[0].key, 'BIG-2')
  assert.equal(merged.ship[0].ahead, true)
})
