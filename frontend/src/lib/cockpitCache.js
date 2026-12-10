/** Client snapshot for Cockpit This week / AI working / Ship (stale-while-revalidate). */

export const COCKPIT_CACHE_KEY = 'bigas_cockpit_snapshot_v1'
export const COCKPIT_CACHE_VERSION = 1
/** Drop snapshots older than this so a stale board does not linger forever. */
export const COCKPIT_CACHE_MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000

function storage() {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage
  } catch {
    return null
  }
}

/** Prefer a complete snapshot over a partial shell paint. */
export function isRicherCockpitSnapshot(next, prev) {
  if (!next || typeof next !== 'object' || Array.isArray(next)) return false
  if (!prev || typeof prev !== 'object' || Array.isArray(prev)) return true
  if (prev.partial && !next.partial) return true
  if (!prev.partial && next.partial) return false
  return true
}

/** Firebase `uid`, else `id`, else a real email. The post-login `{email:'signed-in'}` placeholder is not an identity. */
export function cockpitCacheUserId(user) {
  if (!user || typeof user !== 'object') return ''
  const uid = String(user.uid || user.id || '').trim()
  if (uid) return uid
  const email = String(user.email || '').trim()
  if (!email || email === 'signed-in') return ''
  return email
}

export function cockpitCacheStorageKey(userId) {
  const id = String(userId || '').trim()
  if (!id) return ''
  return `${COCKPIT_CACHE_KEY}:${encodeURIComponent(id)}`
}

function listStorageKeys(store) {
  if (typeof store.length !== 'number' || typeof store.key !== 'function') return []
  const keys = []
  for (let i = 0; i < store.length; i += 1) {
    const key = store.key(i)
    if (key) keys.push(key)
  }
  return keys
}

function dropLegacySnapshot(store) {
  try {
    if (store.getItem(COCKPIT_CACHE_KEY) != null) store.removeItem(COCKPIT_CACHE_KEY)
  } catch {
    /* ignore quota / private mode */
  }
}

function isCompleteCockpitData(data) {
  return Boolean(data) && typeof data === 'object' && !Array.isArray(data) && !data.partial
}

export function readCockpitCache(now = Date.now(), userId = '') {
  const store = storage()
  if (!store) return null
  dropLegacySnapshot(store)
  const id = String(userId || '').trim()
  const key = cockpitCacheStorageKey(id)
  if (!key) return null
  try {
    const raw = store.getItem(key)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (!parsed || parsed.version !== COCKPIT_CACHE_VERSION) return null
    if (String(parsed.userId || '') !== id) {
      store.removeItem(key)
      return null
    }
    const savedAt = Number(parsed.savedAt) || 0
    if (!savedAt || now - savedAt > COCKPIT_CACHE_MAX_AGE_MS) {
      store.removeItem(key)
      return null
    }
    const data = parsed.data
    if (!data || typeof data !== 'object' || Array.isArray(data) || data.partial) {
      store.removeItem(key)
      return null
    }
    const money = parsed.money ?? null
    const marketing = parsed.marketing ?? null
    return { data, money, marketing, savedAt, userId: id }
  } catch {
    return null
  }
}

export function writeCockpitCache({ data, money, marketing, userId } = {}, now = Date.now()) {
  const store = storage()
  if (!store) return false
  const id = String(userId || '').trim()
  const key = cockpitCacheStorageKey(id)
  if (!key) return false
  try {
    dropLegacySnapshot(store)
    const prev = readCockpitCache(now, id)
    const candidate =
      data != null && isRicherCockpitSnapshot(data, prev?.data) ? data : prev?.data || null
    const nextData = isCompleteCockpitData(candidate) ? candidate : null
    // A shell (or a missing board) must not create or replace the stored snapshot.
    if (!nextData) return false
    const payload = {
      version: COCKPIT_CACHE_VERSION,
      savedAt: now,
      userId: id,
      data: nextData,
      money: money !== undefined ? money : prev?.money ?? null,
      marketing: marketing !== undefined ? marketing : prev?.marketing ?? null,
    }
    store.setItem(key, JSON.stringify(payload))
    return true
  } catch {
    return false
  }
}

function cockpitStorageKeys(store) {
  const keys = []
  for (const key of listStorageKeys(store)) {
    if (key === COCKPIT_CACHE_KEY || key.startsWith(`${COCKPIT_CACHE_KEY}:`)) keys.push(key)
  }
  return keys
}

/**
 * Remove cockpit snapshots on this browser.
 * No user id (logout) drops every account. A user id drops that account and the old shared key.
 */
export function clearCockpitCache(userId) {
  const store = storage()
  if (!store) return
  try {
    const doomed = new Set([COCKPIT_CACHE_KEY])
    const id = userId == null ? '' : String(userId).trim()
    if (id) {
      const scoped = cockpitCacheStorageKey(id)
      if (scoped) doomed.add(scoped)
    } else {
      for (const key of cockpitStorageKeys(store)) doomed.add(key)
    }
    for (const key of doomed) store.removeItem(key)
  } catch {
    /* ignore quota / private mode */
  }
}

/** Drop every snapshot except this viewer's, including the old unscoped key. */
export function clearOtherCockpitCaches(userId) {
  const store = storage()
  if (!store) return
  const keep = cockpitCacheStorageKey(userId)
  if (!keep) {
    clearCockpitCache()
    return
  }
  try {
    for (const key of cockpitStorageKeys(store)) {
      if (key !== keep) store.removeItem(key)
    }
  } catch {
    /* ignore quota / private mode */
  }
}
