function shipKey(row) {
  return String(row?.key || '').trim().toUpperCase()
}

/**
 * Keep Next deploy rows when the new payload has not compared git yet.
 * Shell and timed-out freshness send ahead=null with an empty pending list;
 * that must not wipe a list the user already has on screen or in cache.
 */
export function mergeShipPending(prevShip, nextShip) {
  const prevRows = Array.isArray(prevShip) ? prevShip : []
  const nextRows = Array.isArray(nextShip) ? nextShip : []
  if (!nextRows.length) return nextRows
  const prevByKey = new Map(prevRows.map((row) => [shipKey(row), row]))
  return nextRows.map((row) => {
    const prev = prevByKey.get(shipKey(row))
    if (!prev) return row
    if (row.ahead === false || row.ahead === true) return row
    const nextPending = Array.isArray(row.pending) ? row.pending : []
    const prevPending = Array.isArray(prev.pending) ? prev.pending : []
    if (nextPending.length > 0 || prevPending.length === 0) return row
    return {
      ...row,
      pending: prevPending,
      pending_count: prev.pending_count ?? prevPending.length,
      deploy_ready: Boolean(prev.deploy_ready || row.deploy_ready),
      ahead: row.ahead ?? null,
    }
  })
}

/** Apply a cockpit payload without dropping known Next deploy lists. */
export function mergeCockpitShipData(prev, next) {
  if (!next || typeof next !== 'object') return next
  if (!prev || typeof prev !== 'object') return next
  return {
    ...next,
    ship: mergeShipPending(prev.ship, next.ship),
  }
}

/**
 * Overlay a freshness payload onto the current cockpit snapshot.
 * Keeps Needs you / working from ``prev``; updates ship ahead/pending only.
 */
export function mergeCockpitFreshness(prev, freshness) {
  if (!freshness || typeof freshness !== 'object' || !Array.isArray(freshness.ship)) {
    return prev
  }
  if (!prev || typeof prev !== 'object') {
    return { ...freshness, partial: true }
  }
  return {
    ...prev,
    ship: mergeShipPending(prev.ship, freshness.ship),
  }
}
