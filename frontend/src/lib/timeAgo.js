/** Short relative time. Future timestamps read as "in 2h"; past ones stay "2h" / "now". */
export function timeAgo(iso, now = Date.now()) {
  if (!iso) return ''
  const t = new Date(iso).getTime()
  if (Number.isNaN(t)) return ''
  const deltaSec = Math.round((now - t) / 1000)
  const future = deltaSec < 0
  const sec = Math.abs(deltaSec)
  let label = 'now'
  if (sec >= 60) {
    const min = Math.round(sec / 60)
    if (min < 60) label = `${min}m`
    else {
      const hrs = Math.round(min / 60)
      label = hrs < 48 ? `${hrs}h` : `${Math.round(hrs / 24)}d`
    }
  } else if (future) {
    label = '1m'
  }
  return future ? `in ${label}` : label
}
