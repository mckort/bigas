import { useCallback, useEffect, useState } from 'react'
import { fetchCockpitHeartbeats, toggleCockpitHeartbeat } from '../../lib/api'
import { timeAgo } from '../../lib/cockpit'

function statusClass(status, enabled, monitored) {
  if (!enabled) return 'bg-surface-muted text-muted'
  if (!monitored) return 'bg-surface-muted text-muted'
  if (status === 'failed') return 'bg-red-500/15 text-red-700 dark:text-red-300'
  if (status === 'skipped') return 'bg-surface-muted text-muted'
  if (status === 'success' || status === 'active') return 'bg-green-500/15 text-green-700 dark:text-green-300'
  return 'bg-amber-500/15 text-amber-700 dark:text-amber-300'
}

function statusLabel(row) {
  if (!row.enabled) return 'Disabled'
  if (!row.monitored) return 'Not monitored'
  if (!row.last_run_at) return 'No run yet'
  if (row.last_status === 'failed') return 'Failed'
  if (row.last_status === 'skipped') return 'Skipped'
  if (row.type === 'external_agent') return 'Active'
  return 'Success'
}

function formatWhen(iso, now) {
  if (!iso) return '—'
  const stamp = Date.parse(iso)
  if (Number.isNaN(stamp)) return iso.replace('T', ' ').replace('Z', ' UTC')
  return timeAgo(iso, now)
}

function HeartbeatCard({ row, now, busy, onToggle }) {
  return (
    <div className="border border-border rounded-xl p-3.5 bg-bg min-w-0">
      <div className="flex items-start gap-2 min-w-0">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2 min-w-0">
            <h3 className="font-semibold text-sm truncate">{row.name}</h3>
            <span className={`text-[10px] font-semibold rounded-full px-2 py-0.5 flex-none ${statusClass(row.last_status, row.enabled, row.monitored)}`}>
              {statusLabel(row)}
            </span>
          </div>
          <p className="text-xs text-muted mt-1 line-clamp-2">{row.role}</p>
        </div>
        {row.can_toggle ? (
          <label className="flex items-center gap-2 flex-none min-h-[44px] pl-2">
            <span className="text-[11px] text-muted">On</span>
            <input
              type="checkbox"
              className="w-5 h-5 accent-accent"
              checked={Boolean(row.enabled)}
              disabled={busy}
              onChange={(e) => onToggle(row.id, e.target.checked)}
            />
          </label>
        ) : null}
      </div>
      <dl className="grid grid-cols-1 min-[400px]:grid-cols-2 gap-x-3 gap-y-1.5 mt-3 text-xs">
        <div className="min-w-0">
          <dt className="text-muted">Cadence</dt>
          <dd className="break-words" title={row.schedule_label || row.schedule}>
            {row.interval_label || row.schedule}
          </dd>
        </div>
        <div className="min-w-0">
          <dt className="text-muted">Last run</dt>
          <dd className="break-words">{formatWhen(row.last_run_at, now)}</dd>
        </div>
        <div className="min-w-0">
          <dt className="text-muted">Next run</dt>
          <dd className="break-words">{row.next_run_at ? formatWhen(row.next_run_at, now) : '—'}</dd>
        </div>
        <div className="min-w-0">
          <dt className="text-muted">Type</dt>
          <dd className="break-words">{row.type === 'external_agent' ? 'Outside agent' : 'Scheduler'}</dd>
        </div>
      </dl>
      {row.last_error ? (
        <p className="text-[11px] text-red-600 dark:text-red-400 mt-2 truncate" title={row.last_error}>
          {row.last_error}
        </p>
      ) : null}
    </div>
  )
}

export default function HeartbeatsPanel({ Section, mobileTab, showToast }) {
  const [rows, setRows] = useState([])
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [busyId, setBusyId] = useState('')
  const [now, setNow] = useState(() => Date.now())

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const data = await fetchCockpitHeartbeats()
      setRows(data.heartbeats || [])
      setNow(Date.now())
    } catch (err) {
      setError(err.message || 'Could not load heartbeats')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  const onToggle = async (id, enabled) => {
    setBusyId(id)
    try {
      await toggleCockpitHeartbeat(id, enabled)
      showToast?.(enabled ? 'Scheduled job enabled' : 'Scheduled job disabled')
      await load()
    } catch (err) {
      showToast?.(err.message || 'Could not update job')
    } finally {
      setBusyId('')
    }
  }

  if (!Section) {
    return null
  }

  return (
    <Section id="heartbeats" title="Heartbeats" pane="week" mobileTab={mobileTab}>
      <p className="text-xs text-muted mb-3">
        Cloud Scheduler jobs and monitored outside agents. Needs you warns when an enabled job misses two intervals.
      </p>
      {error ? <p className="text-sm text-red-600 dark:text-red-400 mb-2">{error}</p> : null}
      {loading ? <p className="text-sm text-muted">Loading…</p> : null}
      {!loading && rows.length === 0 ? <p className="text-sm text-muted">No heartbeats configured.</p> : null}
      <div className="hidden md:block overflow-x-auto">
        <table className="w-full text-sm min-w-[640px]">
          <thead className="text-xs text-muted text-left">
            <tr>
              <th className="py-1 pr-3 font-semibold">Agent / job</th>
              <th className="py-1 pr-3 font-semibold">Role</th>
              <th className="py-1 pr-3 font-semibold">Cadence</th>
              <th className="py-1 pr-3 font-semibold">Last run</th>
              <th className="py-1 pr-3 font-semibold">Next run</th>
              <th className="py-1 pr-3 font-semibold">Status</th>
              <th className="py-1 font-semibold">On</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.id} className="border-t border-border">
                <td className="py-2 pr-3 font-medium max-w-[10rem] truncate" title={row.name}>
                  {row.name}
                </td>
                <td className="py-2 pr-3 text-muted max-w-[12rem] truncate" title={row.role}>
                  {row.role}
                </td>
                <td className="py-2 pr-3 text-muted whitespace-nowrap">{row.interval_label || row.schedule}</td>
                <td className="py-2 pr-3 whitespace-nowrap">{formatWhen(row.last_run_at, now)}</td>
                <td className="py-2 pr-3 whitespace-nowrap">
                  {row.next_run_at ? formatWhen(row.next_run_at, now) : '—'}
                </td>
                <td className="py-2 pr-3">
                  <span className={`text-[10px] font-semibold rounded-full px-2 py-0.5 ${statusClass(row.last_status, row.enabled, row.monitored)}`}>
                    {statusLabel(row)}
                  </span>
                </td>
                <td className="py-2">
                  {row.can_toggle ? (
                    <label className="inline-flex items-center min-h-[44px] min-w-[44px] justify-center">
                      <input
                        type="checkbox"
                        className="w-5 h-5 accent-accent"
                        checked={Boolean(row.enabled)}
                        disabled={busyId === row.id}
                        onChange={(e) => onToggle(row.id, e.target.checked)}
                      />
                    </label>
                  ) : (
                    <span className="text-muted text-xs">{row.enabled ? 'Active' : 'Paused'}</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="md:hidden grid gap-3">
        {rows.map((row) => (
          <HeartbeatCard key={row.id} row={row} now={now} busy={busyId === row.id} onToggle={onToggle} />
        ))}
      </div>
    </Section>
  )
}