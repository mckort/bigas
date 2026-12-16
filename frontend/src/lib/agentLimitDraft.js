/** Saved cap for a limit row: permanent override, otherwise the level default. */
export function permanentLimit(row) {
  return row.permanent_max ?? row.default
}

/** The field still shows the loaded effective max, boost included. */
export function limitDraftUnchanged(row, value) {
  return value === Number(row.max)
}

/**
 * Permanent `limits` patch. Untouched rows keep their saved override.
 * An active 24h boost (`row.max`) is not written back as that override.
 * Omit a key to use the level default.
 */
export function permanentLimitsPayload(limits, values) {
  const payload = {}
  for (const row of limits || []) {
    const value = values[row.key]
    if (value === undefined) continue
    if (limitDraftUnchanged(row, value)) {
      if (row.boosted) {
        const permanent = permanentLimit(row)
        if (row.overridden && permanent !== row.default) payload[row.key] = permanent
      } else if (value !== row.default) {
        payload[row.key] = value
      }
      continue
    }
    if (value !== row.default) payload[row.key] = value
  }
  return payload
}

/**
 * 24h raise patch. Only keys the user changed to a max above the saved
 * permanent value. Untouched boosts are left alone so their timer is not reset.
 * Returns an empty object when nothing qualifies.
 */
export function boostLimitsPayload(limits, values) {
  const payload = {}
  for (const row of limits || []) {
    const value = values[row.key]
    if (value === undefined || limitDraftUnchanged(row, value)) continue
    if (value > permanentLimit(row)) payload[row.key] = value
  }
  return payload
}
