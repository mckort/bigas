import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  fetchSocialPosts,
  fetchSocialPostsSchedule,
  fetchSocialPostsSummary,
  patchSocialPost,
  seedSocialPosts,
  updateSocialPostsSchedule,
} from '../lib/api'
import { fromDatetimeLocalValue, toDatetimeLocalValue } from '../lib/datetimeLocal'
import { SettingsButton } from './AgentSettings'
import ThemeToggle from './ThemeToggle'

const STATUSES = ['scheduled', 'publishing', 'posted', 'paused', 'failed', 'cancelled']

/** Non-scheduled groups under expandable headlines (paused first, then the rest). */
const ARCHIVE_STATUS_ORDER = ['paused', 'publishing', 'failed', 'cancelled', 'posted']

function formatWhen(iso) {
  if (!iso) return '—'
  try {
    return new Date(iso).toLocaleString(undefined, {
      weekday: 'short',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    })
  } catch {
    return iso
  }
}

function compareScheduledAsc(a, b) {
  const aAt = a.scheduled_at || ''
  const bAt = b.scheduled_at || ''
  if (aAt && bAt && aAt !== bAt) return aAt < bAt ? -1 : 1
  if (aAt && !bAt) return -1
  if (!aAt && bAt) return 1
  return (a.sort_order || 0) - (b.sort_order || 0)
}

function compareArchiveDesc(a, b) {
  const aAt = a.status_changed_at || a.posted_at || a.updated_at || a.scheduled_at || ''
  const bAt = b.status_changed_at || b.posted_at || b.updated_at || b.scheduled_at || ''
  if (aAt && bAt && aAt !== bAt) return aAt > bAt ? -1 : 1
  if (aAt && !bAt) return -1
  if (!aAt && bAt) return 1
  return (b.sort_order || 0) - (a.sort_order || 0)
}

function statusHeadline(status) {
  if (status === 'paused') return 'Paused'
  if (status === 'publishing') return 'Publishing'
  if (status === 'failed') return 'Failed'
  if (status === 'cancelled') return 'Cancelled'
  if (status === 'posted') return 'Posted'
  return status
}

function PostCard({ post, onSaved, defaultCollapsed = false }) {
  const [text, setText] = useState(post.text || '')
  const [status, setStatus] = useState(post.status || 'scheduled')
  const [scheduledAt, setScheduledAt] = useState(toDatetimeLocalValue(post.scheduled_at))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [expanded, setExpanded] = useState(!defaultCollapsed)
  const detailsId = `social-post-${post.post_id}`

  useEffect(() => {
    setText(post.text || '')
    setStatus(post.status || 'scheduled')
    setScheduledAt(toDatetimeLocalValue(post.scheduled_at))
  }, [post.post_id, post.text, post.status, post.scheduled_at])

  useEffect(() => {
    setExpanded(!defaultCollapsed)
  }, [post.post_id, defaultCollapsed])

  const save = async () => {
    setSaving(true)
    setError('')
    try {
      const body = { text, status }
      const iso = fromDatetimeLocalValue(scheduledAt)
      if (iso) body.scheduled_at = iso
      const data = await patchSocialPost(post.post_id, body)
      onSaved(data.post)
    } catch (e) {
      setError(e.message || 'Could not save')
    } finally {
      setSaving(false)
    }
  }

  return (
    <article className="rounded-xl border border-border bg-elevated p-3 sm:p-4 flex flex-col gap-2 min-w-0">
      <button
        type="button"
        aria-expanded={expanded}
        aria-controls={detailsId}
        onClick={() => setExpanded((v) => !v)}
        className="w-full min-h-[44px] text-left flex flex-wrap items-start gap-2 justify-between min-w-0"
      >
        <span className="min-w-0 flex-1 block">
          <span className="text-xs text-muted block">
            {post.catalog_id || post.post_id} · {post.pillar || 'Tip'} · {text.length} chars
          </span>
          <span className="text-[11px] text-muted block">
            @{post.account || '?'} · {formatWhen(post.scheduled_at)}
          </span>
          {!expanded && text ? (
            <span className="text-sm text-muted mt-1 line-clamp-2 block">{text}</span>
          ) : null}
        </span>
        <span className="shrink-0 flex items-center gap-2">
          <span className="px-2 py-1 rounded-md border border-border text-xs uppercase">{status}</span>
          <span aria-hidden="true" className="text-muted text-xs">
            {expanded ? '▴' : '▾'}
          </span>
        </span>
      </button>
      {expanded ? (
        <div id={detailsId} className="flex flex-col gap-2">
          <textarea
            className="w-full rounded-lg border border-border bg-bg px-3 py-2 text-sm min-h-[120px]"
            value={text}
            onChange={(e) => setText(e.target.value)}
            maxLength={280}
          />
          <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
            <select
              className="rounded-lg border border-border bg-bg px-3 py-2 text-sm min-h-[44px] flex-1"
              value={status}
              onChange={(e) => setStatus(e.target.value)}
            >
              {STATUSES.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
            <input
              type="datetime-local"
              className="rounded-lg border border-border bg-bg px-3 py-2 text-sm min-h-[44px] flex-1"
              value={scheduledAt}
              onChange={(e) => setScheduledAt(e.target.value)}
            />
          </div>
          {post.x_url && (
            <a href={post.x_url} className="text-sm text-accent break-all" target="_blank" rel="noreferrer">
              View on X
            </a>
          )}
          {error && <p className="text-xs text-red-600">{error}</p>}
          <button
            type="button"
            onClick={save}
            disabled={saving}
            className="self-start px-4 py-2 rounded-lg bg-accent text-white text-sm font-medium min-h-[44px] disabled:opacity-50"
          >
            {saving ? 'Saving…' : 'Save post'}
          </button>
        </div>
      ) : (
        <div id={detailsId} hidden />
      )}
    </article>
  )
}

function StatusArchiveSection({ status, posts, onSaved }) {
  const [open, setOpen] = useState(false)
  const sectionId = `social-status-${status}`
  if (!posts.length) return null
  return (
    <section className="flex flex-col gap-2">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={sectionId}
        onClick={() => setOpen((v) => !v)}
        className="w-full min-h-[44px] text-left flex items-center justify-between gap-2 rounded-lg border border-border bg-elevated px-3 py-2"
      >
        <span className="text-sm font-semibold">
          {statusHeadline(status)}
          <span className="text-muted font-normal"> · {posts.length}</span>
        </span>
        <span aria-hidden="true" className="text-muted text-xs">
          {open ? '▴' : '▾'}
        </span>
      </button>
      {open ? (
        <div id={sectionId} className="grid gap-3">
          {posts.map((post) => (
            <PostCard key={post.post_id} post={post} onSaved={onSaved} defaultCollapsed />
          ))}
        </div>
      ) : (
        <div id={sectionId} hidden />
      )}
    </section>
  )
}

export default function SocialPostsLayout({ onLogout, onSwitchView, onOpenSettings }) {
  const [posts, setPosts] = useState([])
  const [projectSummaries, setProjectSummaries] = useState([])
  const [schedule, setSchedule] = useState(null)
  const [projectKey, setProjectKey] = useState('BIG')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [seedingSeries, setSeedingSeries] = useState('')
  const [scheduleHour, setScheduleHour] = useState(14)
  const [weekdaysOnly, setWeekdaysOnly] = useState(true)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const [list, sched, summary] = await Promise.all([
        fetchSocialPosts({ projectKey, ensureCatalog: true }),
        fetchSocialPostsSchedule(projectKey),
        fetchSocialPostsSummary(),
      ])
      setPosts(list.posts || [])
      setProjectSummaries(summary.projects || [])
      setSchedule(sched)
      setScheduleHour(sched.post_hour_utc ?? 14)
      setWeekdaysOnly(sched.weekdays_only !== false)
    } catch (e) {
      setError(e.message || 'Failed to load')
    } finally {
      setLoading(false)
    }
  }, [projectKey])

  useEffect(() => {
    load()
  }, [load])

  const projectOptions = useMemo(() => {
    const keys = new Set(projectSummaries.map((p) => p.project_key).filter(Boolean))
    for (const post of posts) {
      if (post.project_key) keys.add(post.project_key)
    }
    keys.add(projectKey)
    return Array.from(keys).sort()
  }, [projectSummaries, posts, projectKey])

  const { scheduledPosts, archiveByStatus } = useMemo(() => {
    const scheduled = []
    const archive = Object.fromEntries(ARCHIVE_STATUS_ORDER.map((s) => [s, []]))
    for (const post of posts) {
      const status = post.status || 'scheduled'
      if (status === 'scheduled') scheduled.push(post)
      else if (archive[status]) archive[status].push(post)
    }
    scheduled.sort(compareScheduledAsc)
    for (const status of ARCHIVE_STATUS_ORDER) {
      archive[status].sort(compareArchiveDesc)
    }
    return { scheduledPosts: scheduled, archiveByStatus: archive }
  }, [posts])

  const runSeed = async (series) => {
    setSeedingSeries(series)
    setError('')
    setNotice('')
    try {
      const result = await seedSocialPosts(series)
      const nextKey =
        series === 'vfa-product-updates'
          ? 'VFA'
          : series === 'ai-team-tips'
            ? 'BIG'
            : series === 'myl-product-updates'
              ? 'MYL'
              : series === 'pof-product-updates'
                ? 'POF'
                : ''
      if (nextKey && nextKey !== projectKey) {
        setLoading(true)
        setPosts([])
        setProjectKey(nextKey)
      } else {
        await load()
      }
      const label =
        series === 'vfa-product-updates'
          ? 'VFA product updates'
          : series === 'ai-team-tips'
            ? 'AI team tips'
            : series === 'myl-product-updates'
              ? 'MYL product updates'
              : series === 'pof-product-updates'
                ? 'POF product updates'
                : series
      if (result?.skipped) {
        setNotice(`${label} are already loaded.`)
      } else if (result?.seeded) {
        setNotice(`Loaded ${result.seeded} ${label}.`)
      }
    } catch (e) {
      setError(e.message || 'Seed failed')
    } finally {
      setSeedingSeries('')
    }
  }

  const saveSchedule = async () => {
    setError('')
    setNotice('')
    try {
      await updateSocialPostsSchedule(projectKey, {
        post_hour_utc: Number(scheduleHour),
        weekdays_only: weekdaysOnly,
      })
      await load()
    } catch (e) {
      setError(e.message || 'Could not save schedule')
    }
  }

  const onSaved = (row) => {
    setPosts((prev) => prev.map((p) => (p.post_id === row.post_id ? row : p)))
  }

  return (
    <div className="min-h-screen-safe bg-bg text-text flex flex-col mobile-nav-offset">
      <header className="header-bar px-4 py-3 flex items-center gap-2">
        <SettingsButton onClick={onOpenSettings} />
        <ThemeToggle />
        <div className="flex-1 min-w-0">
          <p className="text-[11px] uppercase tracking-wide text-muted">Marketing</p>
          <h1 className="font-bold truncate">Social posts</h1>
        </div>
        <button
          type="button"
          onClick={() => onSwitchView?.('cockpit')}
          className="text-sm btn-secondary px-3 py-2 min-h-[44px]"
        >
          Cockpit
        </button>
        <button type="button" onClick={onLogout} className="text-sm text-muted px-2 min-h-[44px]">
          Log out
        </button>
      </header>
      <main className="flex-1 overflow-y-auto">
        <div className="min-h-0 flex flex-col gap-4 p-4 pb-24 lg:pb-6 max-w-3xl mx-auto w-full">
          <p className="text-sm text-muted max-w-prose">
            Queued tips and announcements per project and X account. Edit copy, pause a slot, or adjust cadence before the
            cron posts. Posted, failed, and cancelled rows drop off after 7 days; scheduled and paused stay.
          </p>
          <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-end">
            <label className="flex flex-col gap-1 text-sm flex-1 min-w-[8rem]">
              Project
              <select
                className="rounded-lg border border-border bg-bg px-3 py-2 min-h-[44px]"
                value={projectKey}
                onChange={(e) => {
                  setNotice('')
                  setProjectKey(e.target.value)
                }}
              >
                {projectOptions.map((k) => (
                  <option key={k} value={k}>
                    {k}
                  </option>
                ))}
              </select>
            </label>
            <button
              type="button"
              onClick={() => runSeed('ai-team-tips')}
              disabled={Boolean(seedingSeries)}
              className="px-4 py-2 rounded-lg btn-secondary text-sm min-h-[44px]"
            >
              {seedingSeries === 'ai-team-tips' ? 'Loading catalog…' : 'Load AI team tips'}
            </button>
            <button
              type="button"
              onClick={() => runSeed('vfa-product-updates')}
              disabled={Boolean(seedingSeries)}
              className="px-4 py-2 rounded-lg btn-secondary text-sm min-h-[44px]"
            >
              {seedingSeries === 'vfa-product-updates' ? 'Loading catalog…' : 'Load VFA product updates'}
            </button>
            <button
              type="button"
              onClick={() => runSeed('myl-product-updates')}
              disabled={Boolean(seedingSeries)}
              className="px-4 py-2 rounded-lg btn-secondary text-sm min-h-[44px]"
            >
              {seedingSeries === 'myl-product-updates' ? 'Loading catalog…' : 'Load MYL product updates'}
            </button>
            <button
              type="button"
              onClick={() => runSeed('pof-product-updates')}
              disabled={Boolean(seedingSeries)}
              className="px-4 py-2 rounded-lg btn-secondary text-sm min-h-[44px]"
            >
              {seedingSeries === 'pof-product-updates' ? 'Loading catalog…' : 'Load POF product updates'}
            </button>
          </div>
          {schedule && (
            <section className="rounded-xl border border-border bg-elevated p-3 sm:p-4 flex flex-col gap-3">
              <h2 className="text-sm font-semibold">Schedule for @{schedule.account || 'x'}</h2>
              <div className="flex flex-col gap-2 sm:flex-row sm:items-end sm:flex-wrap">
                <label className="flex flex-col gap-1 text-sm">
                  Post hour (UTC)
                  <input
                    type="number"
                    min={0}
                    max={23}
                    className="rounded-lg border border-border bg-bg px-3 py-2 w-full sm:w-24 min-h-[44px]"
                    value={scheduleHour}
                    onChange={(e) => setScheduleHour(e.target.value)}
                  />
                </label>
                <label className="flex items-center gap-2 text-sm min-h-[44px]">
                  <input
                    type="checkbox"
                    checked={weekdaysOnly}
                    onChange={(e) => setWeekdaysOnly(e.target.checked)}
                  />
                  Weekdays only
                </label>
                <button type="button" onClick={saveSchedule} className="px-4 py-2 rounded-lg bg-accent text-white text-sm min-h-[44px]">
                  Save cadence
                </button>
              </div>
            </section>
          )}
          {loading && <p className="text-sm text-muted">Loading…</p>}
          {notice && <p className="text-sm text-muted">{notice}</p>}
          {error && <p className="text-sm text-red-600">{error}</p>}
          {!loading && !error && posts.length === 0 && (
            <p className="text-sm text-muted">
              No posts yet. Load a catalog (AI team tips, VFA, MYL, or POF) to fill the queue.
            </p>
          )}
          {!loading && !error && posts.length > 0 && scheduledPosts.length === 0 && (
            <section className="flex flex-col gap-2">
              <h2 className="text-sm font-semibold">
                Scheduled
                <span className="text-muted font-normal"> · 0</span>
              </h2>
              <p className="text-sm text-muted">Nothing scheduled right now.</p>
            </section>
          )}
          {!loading && scheduledPosts.length > 0 && (
            <section className="flex flex-col gap-3">
              <h2 className="text-sm font-semibold">
                Scheduled
                <span className="text-muted font-normal"> · {scheduledPosts.length}</span>
              </h2>
              <div className="grid gap-3">
                {scheduledPosts.map((post) => (
                  <PostCard key={post.post_id} post={post} onSaved={onSaved} />
                ))}
              </div>
            </section>
          )}
          {!loading &&
            ARCHIVE_STATUS_ORDER.map((status) => (
              <StatusArchiveSection
                key={status}
                status={status}
                posts={archiveByStatus[status] || []}
                onSaved={onSaved}
              />
            ))}
        </div>
      </main>
    </div>
  )
}
