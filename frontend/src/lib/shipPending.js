function shipKey(row) {
  return String(row?.key || '').trim().toUpperCase()
}

/**
 * Keep Next deploy rows when the new payload has not compared git yet.
 * Shell and needs send ahead=null. That must not wipe a pending list already
 * on screen, or a known ahead flag (true or false) and its latest deploy.
 */
export function mergeShipPending(prevShip, nextShip) {
  const prevRows = Array.isArray(prevShip) ? prevShip : []
  const nextRows = Array.isArray(nextShip) ? nextShip : []
  if (!nextRows.length) return nextRows
  const prevByKey = new Map(prevRows.map((row) => [shipKey(row), row]))
  return nextRows.map((row) => {
    const prev = prevByKey.get(shipKey(row))
    if (!prev) return row
    // A payload that already compared git wins, including ahead=false.
    if (row.ahead === false || row.ahead === true) return row
    const nextPending = Array.isArray(row.pending) ? row.pending : []
    const prevPending = Array.isArray(prev.pending) ? prev.pending : []
    const keepPending = nextPending.length === 0 && prevPending.length > 0
    const keepAhead = prev.ahead === true || prev.ahead === false
    if (!keepPending && !keepAhead) return row
    const merged = { ...row }
    if (keepPending) {
      merged.pending = prevPending
      merged.pending_count = prev.pending_count ?? prevPending.length
      merged.deploy_ready = Boolean(prev.deploy_ready || row.deploy_ready)
    }
    if (keepAhead) {
      merged.ahead = prev.ahead
      if (row.latest == null && prev.latest != null) merged.latest = prev.latest
      if (row.latest_deploy == null && prev.latest_deploy != null) {
        merged.latest_deploy = prev.latest_deploy
      }
    }
    return merged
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
