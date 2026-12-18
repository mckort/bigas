import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  deleteSocialPostImage,
  fetchSocialPostImageBlob,
  fetchSocialPosts,
  fetchSocialPostsSchedule,
  fetchSocialPostsSummary,
  patchSocialPost,
  seedSocialPosts,
  updateSocialPostsSchedule,
  uploadSocialPostImage,
} from '../lib/api'
import { fromDatetimeLocalValue, toDatetimeLocalValue } from '../lib/datetimeLocal'
import { SettingsButton } from './AgentSettings'
import ThemeToggle from './ThemeToggle'

const STATUSES = ['scheduled', 'publishing', 'posted', 'paused', 'failed', 'cancelled']
const MAX_IMAGES = 4
const IMAGE_ACCEPT = 'image/png,image/jpeg,image/gif,.png,.jpg,.jpeg,.gif'
const PHOTO_ACCEPT = 'image/png,image/jpeg,.png,.jpg,.jpeg'

/** Non-scheduled groups under expandable headlines (paused first, then the rest). */
const ARCHIVE_STATUS_ORDER = ['paused', 'publishing', 'failed', 'cancelled', 'posted']
const SOURCE_URLS_MAX = 20

function sourceUrlsError(urls) {
  if (urls.length > SOURCE_URLS_MAX) {
    return `source_urls accepts at most ${SOURCE_URLS_MAX} URLs`
  }
  const invalid = []
  for (const url of urls) {
    try {
      const parsed = new URL(url)
      if (parsed.protocol !== 'https:' || !parsed.hostname) invalid.push(url)
    } catch {
      invalid.push(url)
    }
  }
  if (!invalid.length) return ''
  const shown = invalid.slice(0, 5).join(', ')
  const extra = invalid.length - 5
  const suffix = extra > 0 ? ` (+${extra} more)` : ''
  return `source_urls must be https URLs with a host: ${shown}${suffix}`
}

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

function isGifFile(file) {
  const type = String(file?.type || '').toLowerCase()
  const name = String(file?.name || '').toLowerCase()
  return type === 'image/gif' || name.endsWith('.gif')
}

function isWebpFile(file) {
  const type = String(file?.type || '').toLowerCase()
  const name = String(file?.name || '').toLowerCase()
  return type === 'image/webp' || name.endsWith('.webp')
}

function isGifImage(image) {
  const type = String(image?.content_type || '').toLowerCase()
  const name = String(image?.filename || '').toLowerCase()
  return type === 'image/gif' || name.endsWith('.gif')
}

function formatImageSize(bytes) {
  const n = Math.max(0, Number(bytes) || 0)
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`
  return `${(n / (1024 * 1024)).toFixed(1)} MB`
}

function PostImagePreview({ postId, image }) {
  const [url, setUrl] = useState('')
  const [loadError, setLoadError] = useState(false)

  useEffect(() => {
    let cancelled = false
    let objectUrl = ''
    setUrl('')
    setLoadError(false)
    fetchSocialPostImageBlob(postId, image.id)
      .then((blob) => {
        if (cancelled) return
        objectUrl = URL.createObjectURL(blob)
        setUrl(objectUrl)
      })
      .catch(() => {
        if (!cancelled) setLoadError(true)
      })
    return () => {
      cancelled = true
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [postId, image.id])

  if (loadError) {
    return <p className="text-xs text-red-600">Could not load preview</p>
  }
  if (!url) return <p className="text-xs text-muted">Loading preview…</p>
  return (
    <img
      src={url}
      alt={image.alt_text || image.filename || 'Tweet image'}
      className="max-h-40 w-full object-contain rounded-lg bg-bg border border-border"
    />
  )
}

function PostCard({ post, onSaved, defaultCollapsed = false }) {
  const [text, setText] = useState(post.text || '')
  const [status, setStatus] = useState(post.status || 'scheduled')
  const [scheduledAt, setScheduledAt] = useState(toDatetimeLocalValue(post.scheduled_at))
  const [images, setImages] = useState(post.images || [])
  const [altText, setAltText] = useState('')
  const [saving, setSaving] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [error, setError] = useState('')
  const [expanded, setExpanded] = useState(!defaultCollapsed)
  const fileInputRef = useRef(null)
  const uploadingRef = useRef(false)
  const detailsId = `social-post-${post.post_id}`
  const canEditImages = status !== 'posted' && status !== 'publishing'
  const hasGif = images.some(isGifImage)

  useEffect(() => {
    setText(post.text || '')
    setStatus(post.status || 'scheduled')
    setScheduledAt(toDatetimeLocalValue(post.scheduled_at))
  }, [post.post_id, post.text, post.status, post.scheduled_at])

  useEffect(() => {
    setImages(post.images || [])
  }, [post.post_id, post.images])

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

  const uploadImages = async (fileList) => {
    const files = Array.from(fileList || []).filter(Boolean)
    if (!files.length || !canEditImages || uploadingRef.current) return
    if (files.some(isWebpFile)) {
      setError('WebP images are not supported on X. Use PNG, JPEG, or GIF.')
      if (fileInputRef.current) fileInputRef.current.value = ''
      return
    }
    const batchGifs = files.filter(isGifFile).length
    if (
      batchGifs > 1 ||
      (batchGifs === 1 && (files.length > 1 || images.length > 0)) ||
      (hasGif && files.length > 0)
    ) {
      setError('A GIF must be the only image on a post')
      if (fileInputRef.current) fileInputRef.current.value = ''
      return
    }
    uploadingRef.current = true
    setUploading(true)
    setError('')
    const next = [...images]
    const errors = []
    let pendingAlt = altText.trim().slice(0, 1000)
    let usedAlt = false
    try {
      for (const file of files) {
        if (next.length >= MAX_IMAGES) {
          errors.push(`At most ${MAX_IMAGES} images per tweet`)
          break
        }
        try {
          const data = await uploadSocialPostImage(post.post_id, file, { altText: pendingAlt })
          if (data.image) {
            next.push(data.image)
            if (pendingAlt) usedAlt = true
            pendingAlt = ''
          }
        } catch (e) {
          errors.push(e.message || `Could not upload ${file.name}`)
        }
      }
      setImages(next)
      if (usedAlt) setAltText('')
      onSaved({ ...post, images: next })
      if (errors.length) setError(errors.join('; '))
    } finally {
      uploadingRef.current = false
      setUploading(false)
      if (fileInputRef.current) fileInputRef.current.value = ''
    }
  }

  const removeImage = async (imageId) => {
    if (uploadingRef.current) return
    setError('')
    try {
      await deleteSocialPostImage(post.post_id, imageId)
      const next = images.filter((img) => img.id !== imageId)
      setImages(next)
      onSaved({ ...post, images: next })
    } catch (e) {
      setError(e.message || 'Could not remove image')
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
            {images.length ? ` · ${images.length} image${images.length === 1 ? '' : 's'}` : ''}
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
            className="w-full rounded-lg border border-border bg-bg px-3 py-2 text-sm min-h-[120px] disabled:opacity-60"
            value={text}
            onChange={(e) => setText(e.target.value)}
            maxLength={280}
            disabled={uploading}
          />
          <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
            <select
              className="rounded-lg border border-border bg-bg px-3 py-2 text-sm min-h-[44px] flex-1 disabled:opacity-60"
              value={status}
              onChange={(e) => setStatus(e.target.value)}
              disabled={uploading}
            >
              {STATUSES.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
            <label className="flex flex-col gap-1 text-sm flex-1 min-w-0">
              <span className="text-xs text-muted">Due date (time set by scheduler)</span>
              <input
                type="datetime-local"
                className="rounded-lg border border-border bg-bg px-3 py-2 text-sm min-h-[44px] w-full disabled:opacity-60"
                value={scheduledAt}
                onChange={(e) => setScheduledAt(e.target.value)}
                disabled={uploading}
              />
            </label>
          </div>
          <p className="text-[11px] text-muted">
            An external cron posts due rows on weekdays at the project post hour (UTC). The calendar date is what
            matters; any time that day is fine.
          </p>
          <div className="flex flex-col gap-2 pt-1 border-t border-border" aria-busy={uploading}>
            <p className="text-xs text-muted">
              Images ({images.length}/{MAX_IMAGES}) — PNG, JPEG, or one GIF. Attached when this post publishes.
            </p>
            {images.map((image) => (
              <div key={image.id} className="rounded-lg border border-border bg-bg p-2 flex flex-col gap-2">
                <div className="flex items-start justify-between gap-2 min-w-0">
                  <div className="min-w-0">
                    <p className="text-sm truncate">{image.filename}</p>
                    <p className="text-[11px] text-muted">{formatImageSize(image.size_bytes)}</p>
                    {image.alt_text ? (
                      <p className="text-[11px] text-muted line-clamp-2">{image.alt_text}</p>
                    ) : null}
                  </div>
                  {canEditImages ? (
                    <button
                      type="button"
                      onClick={() => removeImage(image.id)}
                      disabled={uploading}
                      className="text-xs text-muted hover:text-red-600 min-h-[32px] px-2 shrink-0 disabled:opacity-50"
                    >
                      Remove
                    </button>
                  ) : null}
                </div>
                <PostImagePreview postId={post.post_id} image={image} />
              </div>
            ))}
            {canEditImages && !hasGif && images.length < MAX_IMAGES ? (
              <>
                <label className="flex flex-col gap-1 text-xs text-muted">
                  Alt text
                  <input
                    type="text"
                    value={altText}
                    maxLength={1000}
                    disabled={uploading}
                    placeholder="Describe the next image for screen readers"
                    onChange={(e) => setAltText(e.target.value)}
                    className="rounded-lg border border-border bg-bg px-3 py-2 text-sm text-text min-h-[44px] disabled:opacity-60"
                  />
                </label>
                <label className="block w-full border border-dashed border-border rounded-lg px-3 py-3 text-center text-sm min-h-[44px] cursor-pointer hover:bg-bg">
                  <input
                    ref={fileInputRef}
                    type="file"
                    accept={images.length > 0 ? PHOTO_ACCEPT : IMAGE_ACCEPT}
                    multiple
                    className="sr-only"
                    disabled={uploading}
                    onChange={(e) => uploadImages(e.target.files)}
                  />
                  {uploading ? 'Uploading…' : 'Attach image'}
                </label>
              </>
            ) : null}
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
            disabled={saving || uploading}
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
  const [aiInstructions, setAiInstructions] = useState('')
  const [sourceUrlsText, setSourceUrlsText] = useState('')
  const [savingSchedule, setSavingSchedule] = useState(false)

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
      setAiInstructions(sched.ai_instructions || '')
      setSourceUrlsText(Array.isArray(sched.source_urls) ? sched.source_urls.join('\n') : '')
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
      else {
        if (!archive.cancelled) archive.cancelled = []
        archive.cancelled.push(post)
      }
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
    if (savingSchedule) return
    setError('')
    setNotice('')
    const source_urls = sourceUrlsText
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean)
    const urlError = sourceUrlsError(source_urls)
    if (urlError) {
      setError(urlError)
      return
    }
    setSavingSchedule(true)
    try {
      await updateSocialPostsSchedule(projectKey, {
        post_hour_utc: Number(scheduleHour),
        weekdays_only: weekdaysOnly,
        ai_instructions: aiInstructions,
        source_urls,
      })
      setNotice('Schedule and AI instructions saved.')
      await load()
    } catch (e) {
      setError(e.message || 'Could not save schedule')
    } finally {
      setSavingSchedule(false)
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
            Queued tips and announcements per project and X account. Edit copy, attach images, pause a slot, or adjust
            cadence before the cron posts. The external scheduler runs on a fixed weekday clock (see post hour below);
            picking the publish <em>date</em> is enough. Posted, failed, and cancelled rows drop off after 7 days;
            scheduled and paused stay.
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
                  <span className="text-xs text-muted">
                    Used when seeding catalog slots. Live publish still waits for the external weekday cron.
                  </span>
                </label>
                <label className="flex items-center gap-2 text-sm min-h-[44px]">
                  <input
                    type="checkbox"
                    checked={weekdaysOnly}
                    onChange={(e) => setWeekdaysOnly(e.target.checked)}
                  />
                  Weekdays only
                </label>
              </div>
              <label className="flex flex-col gap-1 text-sm">
                AI posting instructions
                <textarea
                  className="rounded-lg border border-border bg-bg px-3 py-2 min-h-[120px] w-full"
                  value={aiInstructions}
                  onChange={(e) => setAiInstructions(e.target.value)}
                  maxLength={4000}
                  placeholder="e.g. Mix case posts, advice from the site, and general product info. Start from the hub URLs, follow links to individual cases. Do not repeat recent posts verbatim."
                />
                <span className="text-xs text-muted">
                  Agents call get_social_posting_brief, fetch hub URLs, then follow same-site links before queueing.
                </span>
              </label>
              <label className="flex flex-col gap-1 text-sm">
                Source URLs — hubs / indexes (one https URL per line)
                <textarea
                  className="rounded-lg border border-border bg-bg px-3 py-2 min-h-[88px] w-full font-mono text-xs"
                  value={sourceUrlsText}
                  onChange={(e) => setSourceUrlsText(e.target.value)}
                  placeholder={'https://passorfund.com/\nhttps://passorfund.com/advice'}
                />
                <span className="text-xs text-muted">
                  Entry points only (home, case list, advice index). Agents discover individual pages by
                  following links on the same site—you do not need to add every case URL.
                </span>
              </label>
              <button
                type="button"
                onClick={saveSchedule}
                disabled={savingSchedule}
                className="px-4 py-2 rounded-lg bg-accent text-white text-sm min-h-[44px] self-start disabled:opacity-60"
              >
                {savingSchedule ? 'Saving…' : 'Save schedule and AI instructions'}
              </button>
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
