import assert from 'node:assert/strict'
import test, { beforeEach } from 'node:test'
import {
  COCKPIT_CACHE_KEY,
  COCKPIT_CACHE_MAX_AGE_MS,
  clearCockpitCache,
  isRicherCockpitSnapshot,
  readCockpitCache,
  writeCockpitCache,
} from './cockpitCache.js'

const memory = new Map()

function installStorage() {
  const mockStorage = {
    getItem(key) {
      return memory.has(key) ? memory.get(key) : null
    },
    setItem(key, value) {
      memory.set(key, String(value))
    },
    removeItem(key) {
      memory.delete(key)
    },
    clear() {
      memory.clear()
    },
  }
  try {
    Object.defineProperty(globalThis, 'localStorage', {
      value: mockStorage,
      configurable: true,
      writable: true,
    })
  } catch {
    globalThis.localStorage = mockStorage
  }
}

beforeEach(() => {
  memory.clear()
  installStorage()
})

test('isRicherCockpitSnapshot prefers a full payload over a shell', () => {
  assert.equal(isRicherCockpitSnapshot({ partial: false }, { partial: true }), true)
  assert.equal(isRicherCockpitSnapshot({ partial: true }, { partial: false }), false)
  assert.equal(isRicherCockpitSnapshot({ partial: false }, null), true)
})

test('write and read round-trip the cockpit snapshot', () => {
  const data = { partial: false, working: [{ id: '1' }], ship: [{ key: 'BIG' }], week: { shipped: 2 } }
  const money = { ai: { week: 12 } }
  assert.equal(writeCockpitCache({ data, money, marketing: { projects: [] } }, 1_000), true)
  const hit = readCockpitCache(1_000)
  assert.deepEqual(hit.data, data)
  assert.deepEqual(hit.money, money)
  assert.deepEqual(hit.marketing, { projects: [] })
  assert.equal(hit.savedAt, 1_000)
})

test('write keeps a full snapshot when a later shell is poorer', () => {
  writeCockpitCache({ data: { partial: false, working: [{ id: 'a' }] } }, 1_000)
  writeCockpitCache({ data: { partial: true, working: [] } }, 2_000)
  const hit = readCockpitCache(2_000)
  assert.equal(hit.data.partial, false)
  assert.equal(hit.data.working[0].id, 'a')
})

test('read drops expired snapshots', () => {
  writeCockpitCache({ data: { partial: false, working: [] } }, 1_000)
  assert.equal(readCockpitCache(1_000 + COCKPIT_CACHE_MAX_AGE_MS + 1), null)
})

test('clearCockpitCache removes the key', () => {
  writeCockpitCache({ data: { partial: false } }, 1_000)
  clearCockpitCache()
  assert.equal(memory.has(COCKPIT_CACHE_KEY), false)
  assert.equal(readCockpitCache(1_000), null)
})

test('money-only write keeps the previous cockpit data', () => {
  writeCockpitCache({ data: { partial: false, ship: [{ key: 'VFA' }] } }, 1_000)
  writeCockpitCache({ money: { ai: { week: 9 } } }, 2_000)
  const hit = readCockpitCache(2_000)
  assert.equal(hit.data.ship[0].key, 'VFA')
  assert.equal(hit.money.ai.week, 9)
})
