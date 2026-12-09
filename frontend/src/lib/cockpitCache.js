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
  if (!next || typeof next !== 'object') return false
  if (!prev || typeof prev !== 'object') return true
  if (prev.partial && !next.partial) return true
  if (!prev.partial && next.partial) return false
  return true
}

export function readCockpitCache(now = Date.now()) {
  const store = storage()
  if (!store) return null
  try {
    const raw = store.getItem(COCKPIT_CACHE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (!parsed || parsed.version !== COCKPIT_CACHE_VERSION) return null
    const savedAt = Number(parsed.savedAt) || 0
    if (!savedAt || now - savedAt > COCKPIT_CACHE_MAX_AGE_MS) return null
    const data = parsed.data
    const money = parsed.money ?? null
    const marketing = parsed.marketing ?? null
    if (!data || typeof data !== 'object') return null
    return { data, money, marketing, savedAt }
  } catch {
    return null
  }
}

export function writeCockpitCache({ data, money, marketing } = {}, now = Date.now()) {
  const store = storage()
  if (!store) return false
  try {
    const prev = readCockpitCache(now)
    const nextData =
      data != null && isRicherCockpitSnapshot(data, prev?.data) ? data : prev?.data || null
    if (!nextData && money == null && marketing == null) return false
    if (!nextData) return false
    const payload = {
      version: COCKPIT_CACHE_VERSION,
      savedAt: now,
      data: nextData,
      money: money !== undefined ? money : prev?.money ?? null,
      marketing: marketing !== undefined ? marketing : prev?.marketing ?? null,
    }
    store.setItem(COCKPIT_CACHE_KEY, JSON.stringify(payload))
    return true
  } catch {
    return false
  }
}

export function clearCockpitCache() {
  const store = storage()
  if (!store) return
  try {
    store.removeItem(COCKPIT_CACHE_KEY)
  } catch {
    /* ignore quota / private mode */
  }
}
