import assert from 'node:assert/strict'
import test, { beforeEach } from 'node:test'
import {
  COCKPIT_CACHE_KEY,
  COCKPIT_CACHE_MAX_AGE_MS,
  clearCockpitCache,
  clearOtherCockpitCaches,
  cockpitCacheStorageKey,
  cockpitCacheUserId,
  isRicherCockpitSnapshot,
  readCockpitCache,
  writeCockpitCache,
} from './cockpitCache.js'

const memory = new Map()
const USER = 'founder'

function installStorage() {
  const mockStorage = {
    get length() {
      return memory.size
    },
    key(index) {
      return Array.from(memory.keys())[index] ?? null
    },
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
  assert.equal(isRicherCockpitSnapshot([], null), false)
})

test('cockpitCacheUserId prefers uid, then id, then email', () => {
  assert.equal(cockpitCacheUserId({ uid: 'u1', id: 'i1', email: 'a@b.c' }), 'u1')
  assert.equal(cockpitCacheUserId({ id: 'i1', email: 'a@b.c' }), 'i1')
  assert.equal(cockpitCacheUserId({ email: 'dev@bigas.local' }), 'dev@bigas.local')
  assert.equal(cockpitCacheUserId({ email: 'signed-in' }), '')
  assert.equal(cockpitCacheUserId(null), '')
})

test('write and read round-trip the cockpit snapshot', () => {
  const data = { partial: false, working: [{ id: '1' }], ship: [{ key: 'BIG' }], week: { shipped: 2 } }
  const money = { ai: { week: 12 } }
  assert.equal(writeCockpitCache({ userId: USER, data, money, marketing: { projects: [] } }, 1_000), true)
  const hit = readCockpitCache(1_000, USER)
  assert.equal(hit.userId, USER)
  assert.deepEqual(hit.data, data)
  assert.deepEqual(hit.money, money)
  assert.deepEqual(hit.marketing, { projects: [] })
  assert.equal(hit.savedAt, 1_000)
  assert.equal(memory.has(COCKPIT_CACHE_KEY), false)
  assert.equal(memory.has(cockpitCacheStorageKey(USER)), true)
})

test('snapshots are scoped to the user and ignore the old shared key', () => {
  memory.set(
    COCKPIT_CACHE_KEY,
    JSON.stringify({
      version: 1,
      savedAt: 1_000,
      data: { partial: false, ship: [{ key: 'SECRET' }] },
      money: { ai: { week: 99 } },
    }),
  )
  writeCockpitCache({ userId: 'user-a', data: { partial: false, ship: [{ key: 'A' }] } }, 1_000)
  writeCockpitCache({ userId: 'user-b', data: { partial: false, ship: [{ key: 'B' }] } }, 1_000)
  assert.equal(memory.has(COCKPIT_CACHE_KEY), false)
  assert.equal(readCockpitCache(1_000, 'user-a').data.ship[0].key, 'A')
  assert.equal(readCockpitCache(1_000, 'user-b').data.ship[0].key, 'B')
  assert.equal(readCockpitCache(1_000, 'user-c'), null)
})

test('write keeps a full snapshot when a later shell is poorer', () => {
  writeCockpitCache({ userId: USER, data: { partial: false, working: [{ id: 'a' }] } }, 1_000)
  writeCockpitCache({ userId: USER, data: { partial: true, working: [] } }, 2_000)
  const hit = readCockpitCache(2_000, USER)
  assert.equal(hit.data.partial, false)
  assert.equal(hit.data.working[0].id, 'a')
})

test('write refuses a partial shell when nothing complete is cached', () => {
  assert.equal(writeCockpitCache({ userId: USER, data: { partial: true, working: [] } }, 1_000), false)
  assert.equal(readCockpitCache(1_000, USER), null)
  assert.equal(memory.size, 0)
})

test('write without a user does not create a shared snapshot', () => {
  assert.equal(writeCockpitCache({ data: { partial: false, ship: [] } }, 1_000), false)
  assert.equal(memory.has(COCKPIT_CACHE_KEY), false)
})

test('read drops expired snapshots', () => {
  writeCockpitCache({ userId: USER, data: { partial: false, working: [] } }, 1_000)
  const key = cockpitCacheStorageKey(USER)
  assert.equal(memory.has(key), true)
  assert.equal(readCockpitCache(1_000 + COCKPIT_CACHE_MAX_AGE_MS + 1, USER), null)
  assert.equal(memory.has(key), false)
})

test('read removes a snapshot with no saved time', () => {
  const key = cockpitCacheStorageKey(USER)
  memory.set(
    key,
    JSON.stringify({
      version: 1,
      userId: USER,
      data: { partial: false, ship: [{ key: 'BIG' }] },
    }),
  )
  assert.equal(readCockpitCache(1_000, USER), null)
  assert.equal(memory.has(key), false)
})

test('read rejects an array payload', () => {
  writeCockpitCache({ userId: USER, data: { partial: false, ship: [] } }, 1_000)
  const key = cockpitCacheStorageKey(USER)
  const parsed = JSON.parse(memory.get(key))
  parsed.data = ['not', 'a', 'cockpit']
  memory.set(key, JSON.stringify(parsed))
  assert.equal(readCockpitCache(1_000, USER), null)
})

test('clearCockpitCache removes every account when called from logout', () => {
  writeCockpitCache({ userId: 'user-a', data: { partial: false } }, 1_000)
  writeCockpitCache({ userId: 'user-b', data: { partial: false } }, 1_000)
  memory.set(COCKPIT_CACHE_KEY, '{}')
  clearCockpitCache()
  assert.equal(memory.has(COCKPIT_CACHE_KEY), false)
  assert.equal(readCockpitCache(1_000, 'user-a'), null)
  assert.equal(readCockpitCache(1_000, 'user-b'), null)
  assert.equal(memory.size, 0)
})

test('clearOtherCockpitCaches keeps only the signed-in user', () => {
  writeCockpitCache({ userId: 'user-a', data: { partial: false, ship: [{ key: 'A' }] } }, 1_000)
  writeCockpitCache({ userId: 'user-b', data: { partial: false, ship: [{ key: 'B' }] } }, 1_000)
  memory.set(COCKPIT_CACHE_KEY, '{}')
  clearOtherCockpitCaches('user-b')
  assert.equal(readCockpitCache(1_000, 'user-a'), null)
  assert.equal(memory.has(COCKPIT_CACHE_KEY), false)
  assert.equal(readCockpitCache(1_000, 'user-b').data.ship[0].key, 'B')
})

test('clearCockpitCache with a user id leaves other accounts in place', () => {
  writeCockpitCache({ userId: 'user-a', data: { partial: false, ship: [{ key: 'A' }] } }, 1_000)
  writeCockpitCache({ userId: 'user-b', data: { partial: false, ship: [{ key: 'B' }] } }, 1_000)
  clearCockpitCache('user-a')
  assert.equal(readCockpitCache(1_000, 'user-a'), null)
  assert.equal(readCockpitCache(1_000, 'user-b').data.ship[0].key, 'B')
})

test('money-only write keeps the previous cockpit data', () => {
  writeCockpitCache({ userId: USER, data: { partial: false, ship: [{ key: 'VFA' }] } }, 1_000)
  writeCockpitCache({ userId: USER, money: { ai: { week: 9 } } }, 2_000)
  const hit = readCockpitCache(2_000, USER)
  assert.equal(hit.data.ship[0].key, 'VFA')
  assert.equal(hit.money.ai.week, 9)
})

test('omitted money and marketing keep the previous values', () => {
  writeCockpitCache({
    userId: USER,
    data: { partial: false, ship: [{ key: 'VFA' }] },
    money: { ai: { week: 4 } },
    marketing: { projects: [1] },
  }, 1_000)
  assert.equal(
    writeCockpitCache({ userId: USER, data: { partial: false, ship: [{ key: 'BIG' }] } }, 2_000),
    true,
  )
  const hit = readCockpitCache(2_000, USER)
  assert.equal(hit.data.ship[0].key, 'BIG')
  assert.equal(hit.money.ai.week, 4)
  assert.deepEqual(hit.marketing.projects, [1])
})
