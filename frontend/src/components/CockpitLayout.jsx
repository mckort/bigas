import { useCallback, useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import {
  addTicketComment,
  fetchCockpit,
  fetchCockpitFreshness,
  backToDevelopment,
  fetchCockpitMarketing,
  fetchCockpitMoney,
  fetchProductionPlan,
  fetchMessages,
  fetchTicket,
  goToProduction,
  pollDeployPostcheck,
  sendMessage,
  signOffTickets,
  updateTicket,
} from '../lib/api'
import {
  applyDeployUpdate,
  canReuseShipProgressRun,
  commandForShipRow,
  deployConfirmForFinishedPrepare,
  deployProgressLines,
  emptyDeployRun,
  isPrepareDeployCommand,
  isTrackedShipRun,
  pipelineForProject,
  shipCommandText,
  shipConfirmPrompt,
} from '../lib/deployProgress'
import { WEEKLY_ACTIONS, cursorPrompt, openAgentThread, sendToAgent, timeAgo } from '../lib/cockpit'
import { mergeCockpitFreshness, mergeCockpitShipData } from '../lib/shipPending'
import { currentAuthIdentity, isDevMode } from '../lib/auth'
import { clearOtherCockpitCaches, cockpitCacheUserId, readCockpitCache, writeCockpitCache } from '../lib/cockpitCache'
import { agentTileSummary, agentTimeLabel, mergeAgentStatus } from '../lib/agentStatus'
import { cycleTimeLabel, formatHours } from '../lib/cycleTime'
import { featureEnabled } from '../lib/features'
import { linkify } from '../lib/linkify'
import { SettingsButton } from './AgentSettings'
import ThemeToggle from './ThemeToggle'
import AgentRunsPanel from './AgentRunsPanel'
import AuditLogPanel from './AuditLogPanel'
import OutsideAgents, { GatewayApprovals, useGateway } from './OutsideAgents'
import TicketAgentRuns from './TicketAgentRuns'
import GoalsStrip from './cockpit/GoalsStrip'
import { CockpitGoalPaceChart } from './okr/OkrOverviewCharts'
import HeartbeatsPanel from './cockpit/HeartbeatsPanel'
import ActorBadge from './ActorBadge'

function RefreshSpinner({ label = 'Updating' }) {
  return (
    <span
      className="inline-flex items-center gap-1 text-[11px] text-muted"
      role="status"
      aria-live="polite"
      aria-label={label}
      title={label}
    >
      <span
        className="inline-block h-3 w-3 rounded-full border border-muted border-t-transparent animate-spin"
        aria-hidden="true"
      />
      <span className="sr-only">{label}</span>
    </span>
  )
}

const POLL_MS = 15000
// One blip while a deploy is running should not abandon tracking. After this
// many polls in a row fail, tell the user DevOps cannot be reached.
const COMMAND_POLL_ERROR_LIMIT = 3
const SWIPE_PX = 90
// The click that follows a touch swipe must not open the row. It arrives after pointerup.
const SWIPE_CLICK_MS = 400
const SYSTEM_COMMENT_MARKER = '[bigas-jira-ai]'

function isSystemComment(comment) {
  return (comment?.body || '').includes(SYSTEM_COMMENT_MARKER)
}

function commentText(comment) {
  return (comment?.body || '').replaceAll(SYSTEM_COMMENT_MARKER, '').trim()
}

const KIND_STYLE = {
  description: { icon: '✎', cls: 'bg-amber-500/15 text-amber-600 dark:text-amber-400', verb: 'Approve' },
  design: { icon: '◇', cls: 'bg-accent-muted text-accent', verb: 'Approve' },
  final: { icon: '✓', cls: 'bg-green-500/15 text-green-600 dark:text-green-400', verb: 'Done' },
  ship: { icon: '🚀', cls: 'bg-violet-500/15 text-violet-600 dark:text-violet-400', verb: 'Review' },
  heartbeat: { icon: '♥', cls: 'bg-rose-500/15 text-rose-600 dark:text-rose-400', verb: 'Details' },
}

const TABS = [
  { id: 'week', label: 'Week' },
  { id: 'working', label: 'Working' },
  { id: 'ship', label: 'Ship' },
  { id: 'needs', label: 'Needs you' },
]

// Phone: one column. From sm, add columns as the viewport grows so a card stays about 18rem and the row uses the screen.
const CARD_GRID =
  'grid gap-3 grid-cols-1 sm:grid-cols-[repeat(auto-fill,minmax(min(100%,18rem),1fr))]'

function greeting() {
  const h = new Date().getHours()
  if (h < 10) return 'Good morning'
  if (h < 18) return 'Good afternoon'
  return 'Good evening'
}

function Section({
  id,
  title,
  count,
  accent,
  right,
  children,
  mobileTab,
  className = '',
  pane,
  collapsible = false,
  defaultCollapsed = false,
  refreshing = false,
}) {
  const tabId = pane || id
  const [open, setOpen] = useState(!defaultCollapsed)
  // Mount on first expand, then keep the subtree so collapse does not reset scroll or focus.
  const [bodyMounted, setBodyMounted] = useState(!collapsible || !defaultCollapsed)
  const bodyId = `cockpit-${id}-body`
  const showBody = !collapsible || open
  return (
    <section
      aria-labelledby={`cockpit-${id}`}
      className={`card p-4 lg:p-5 min-w-0 ${accent ? 'border-accent/40 ring-2 ring-accent/10' : ''} ${
        mobileTab === tabId ? '' : 'hidden'
      } lg:block ${className}`}
    >
      <div className={`flex items-center gap-2 min-w-0 ${showBody ? 'mb-3' : ''}`}>
        {collapsible ? (
          <h2 id={`cockpit-${id}`} className="font-semibold text-[15px] flex-1 min-w-0">
            <button
              type="button"
              aria-expanded={open}
              aria-controls={bodyId}
              onClick={() => {
                setOpen((v) => !v)
                setBodyMounted(true)
              }}
              className="min-h-[44px] w-full min-w-0 flex items-center gap-2 text-left -my-1 py-1 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent"
            >
              <span className="min-w-0">{title}</span>
              {refreshing && <RefreshSpinner label={`Updating ${title}`} />}
              {count != null && (
                <span
                  className={`text-xs font-semibold rounded-full px-2 py-0.5 ${
                    accent && count ? 'bg-accent text-accent-fg' : 'bg-surface-muted text-muted'
                  }`}
                >
                  {count}
                </span>
              )}
              <span aria-hidden="true" className="ml-auto text-muted text-xs flex-shrink-0">
                {open ? '▴' : '▾'}
              </span>
            </button>
          </h2>
        ) : (
          <>
            <h2 id={`cockpit-${id}`} className="font-semibold text-[15px]">
              {title}
            </h2>
            {refreshing && <RefreshSpinner label={`Updating ${title}`} />}
            {count != null && (
              <span
                className={`text-xs font-semibold rounded-full px-2 py-0.5 ${
                  accent && count ? 'bg-accent text-accent-fg' : 'bg-surface-muted text-muted'
                }`}
              >
                {count}
              </span>
            )}
          </>
        )}
        {right && <div className={`${collapsible ? '' : 'ml-auto'} flex items-center gap-2`}>{right}</div>}
      </div>
      <div id={bodyId} hidden={!showBody}>
        {bodyMounted ? children : null}
      </div>
    </section>
  )
}

const PROJECT_COLORS = [
  'bg-sky-500/15 text-sky-700 dark:text-sky-300',
  'bg-violet-500/15 text-violet-700 dark:text-violet-300',
  'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300',
  'bg-amber-500/15 text-amber-700 dark:text-amber-300',
  'bg-rose-500/15 text-rose-700 dark:text-rose-300',
  'bg-teal-500/15 text-teal-700 dark:text-teal-300',
  'bg-indigo-500/15 text-indigo-700 dark:text-indigo-300',
  'bg-orange-500/15 text-orange-700 dark:text-orange-300',
]

function projectColor(project) {
  const text = String(project || '')
  let hash = 0
  for (let i = 0; i < text.length; i += 1) hash = (hash * 31 + text.charCodeAt(i)) >>> 0
  return PROJECT_COLORS[hash % PROJECT_COLORS.length]
}

export function projectOf(item) {
  if (!item) return ''
  if (item.type === 'ticket') return (item.ticket?.project_key || '').toUpperCase()
  return (item.project_key || item.key || '').toUpperCase()
}

function ProjectTag({ project, label }) {
  return (
    <span
      className={`inline-block font-mono text-[11px] font-semibold rounded px-1.5 py-px mr-1.5 align-[1px] ${projectColor(project)}`}
    >
      {label || project}
    </span>
  )
}

function KindIcon({ kind }) {
  const style = KIND_STYLE[kind] || KIND_STYLE.design
  return (
    <span
      aria-hidden="true"
      className={`w-9 h-9 flex-none rounded-lg flex items-center justify-center text-base ${style.cls}`}
    >
      {style.icon}
    </span>
  )
}

function itemTitle(item) {
  if (item.type === 'ticket') return item.ticket.title
  if (item.type === 'heartbeat') return item.title
  return item.title
}

function itemKey(item) {
  if (item.type === 'ticket') return item.ticket.key
  if (item.type === 'heartbeat') return 'HB'
  return item.project_key
}

function itemSub(item) {
  if (item.type === 'heartbeat') return [item.label, item.message].filter(Boolean).join(' · ')
  if (item.type === 'ticket') {
    const parts = [item.label, item.ticket.board_name]
    return parts.filter(Boolean).join(' · ')
  }
  const parts = [item.label]
  if (item.risk_level) parts.push(`risk ${item.risk_level}`)
  const open = item.open_ticket_keys?.length || 0
  if (open) parts.push(`${open} open card${open === 1 ? '' : 's'}`)
  return parts.join(' · ')
}

function NeedRow({ item, now, busy, onOpen, onPrimary, onSendBack, embedded = false }) {
  const rowRef = useRef(null)
  const drag = useRef({ x0: null, dx: 0, moved: false, suppressUntil: 0 })
  const style = KIND_STYLE[item.kind] || KIND_STYLE.design
  const canSendBack = item.type === 'ticket'
  const isHeartbeat = item.type === 'heartbeat'

  const reset = () => {
    const moved = drag.current.moved
    drag.current.x0 = null
    drag.current.dx = 0
    drag.current.moved = false
    if (moved) drag.current.suppressUntil = Date.now() + SWIPE_CLICK_MS
    if (rowRef.current) {
      rowRef.current.style.transition = ''
      rowRef.current.style.transform = ''
    }
  }
  const swallowClick = () => {
    if (drag.current.moved || Date.now() < drag.current.suppressUntil) {
      drag.current.moved = false
      drag.current.suppressUntil = 0
      return true
    }
    return false
  }
  const onPointerDown = (e) => {
    if (e.pointerType === 'mouse' || busy) return
    drag.current.x0 = e.clientX
    drag.current.dx = 0
    drag.current.moved = false
    if (rowRef.current) rowRef.current.style.transition = 'none'
  }
  const onPointerMove = (e) => {
    const d = drag.current
    if (d.x0 == null) return
    d.dx = e.clientX - d.x0
    if (Math.abs(d.dx) > 8) {
      if (!d.moved) {
        // Capture only once it is a swipe, so taps still reach the row's buttons.
        try {
          e.currentTarget.setPointerCapture(e.pointerId)
        } catch {
          /* pointer already released */
        }
      }
      d.moved = true
      if (rowRef.current) rowRef.current.style.transform = `translateX(${d.dx}px)`
    }
  }
  const onPointerEnd = () => {
    const d = drag.current
    if (d.x0 == null) return
    const dx = d.dx
    reset()
    if (dx > SWIPE_PX) onPrimary(item)
    else if (dx < -SWIPE_PX && canSendBack) onSendBack(item)
  }

  return (
    <li className="relative overflow-hidden border-t border-border first:border-t-0">
      <div className="absolute inset-0 flex items-center justify-between px-4 text-sm font-semibold lg:hidden" aria-hidden="true">
        <span className="text-green-600 dark:text-green-400">✓ {style.verb}</span>
        {canSendBack && <span className="text-amber-600 dark:text-amber-400">Send back ↩</span>}
      </div>
      <div
        ref={rowRef}
        onClick={() => {
          if (swallowClick()) return
          onOpen(item)
        }}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerEnd}
        onPointerCancel={onPointerEnd}
        className={`relative ${embedded ? 'bg-bg' : 'bg-elevated'} py-2.5 cursor-pointer transition-transform duration-200 group ${
          embedded ? '' : 'flex items-center gap-3'
        }`}
        style={{ touchAction: 'pan-y' }}
      >
        <div className={embedded ? 'flex items-start gap-3' : 'contents'}>
          <KindIcon kind={item.kind} />
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation()
              if (swallowClick()) return
              onOpen(item)
            }}
            className="min-w-0 flex-1 text-left rounded focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
          >
            <span
              className={`block font-medium group-hover:text-accent transition-colors ${
                embedded ? 'line-clamp-2' : 'truncate'
              }`}
            >
              <ProjectTag project={projectOf(item)} label={itemKey(item)} />
              {itemTitle(item)}
            </span>
            <span className="block truncate text-xs text-muted">{itemSub(item)}</span>
          </button>
          <span className="text-[11px] text-muted w-9 text-right flex-none">{timeAgo(item.since, now)}</span>
        </div>
        <div className={embedded ? 'hidden sm:flex gap-1.5 mt-2 pl-12' : 'hidden sm:flex gap-1.5 flex-none'}>
          {!isHeartbeat && canSendBack && item.kind !== 'final' && (
            <button
              type="button"
              disabled={busy}
              onClick={(e) => {
                e.stopPropagation()
                onSendBack(item)
              }}
              className="btn-secondary text-xs px-2.5 py-1 min-h-[32px]"
            >
              Send back
            </button>
          )}
          {!isHeartbeat ? (
            <button
              type="button"
              disabled={busy}
              onClick={(e) => {
                e.stopPropagation()
                onPrimary(item)
              }}
              className={`${item.kind === 'ship' ? 'btn-accent' : 'btn-secondary'} text-xs px-2.5 py-1 min-h-[32px]`}
            >
              {busy ? '…' : style.verb}
            </button>
          ) : null}
        </div>
      </div>
    </li>
  )
}

const NEED_PREVIEW = 4

function boardNameOf(item) {
  if (item?.type === 'ticket') return item.ticket?.board_name || ''
  return ''
}

function groupNeedsByProject(items, shipRows) {
  const names = {}
  for (const row of shipRows || []) {
    const key = String(row.key || '').toUpperCase()
    if (key) names[key] = row.name || key
  }
  const groups = new Map()
  for (const item of items) {
    const key =
      item.type === 'heartbeat' ? 'HEARTBEAT' : projectOf(item) || 'Other'
    if (!groups.has(key)) {
      const label =
        key === 'HEARTBEAT'
          ? 'Heartbeats'
          : names[key] || boardNameOf(item) || key
      groups.set(key, { key, name: label, items: [] })
    }
    groups.get(key).items.push(item)
  }
  return [...groups.values()].sort((a, b) => b.items.length - a.items.length || a.key.localeCompare(b.key))
}

function NeedProjectCard({ group, now, busyIds, onOpen, onPrimary, onSendBack }) {
  const [expanded, setExpanded] = useState(false)
  const shown = expanded ? group.items : group.items.slice(0, NEED_PREVIEW)
  const hidden = group.items.length - shown.length
  return (
    <div className="border border-border rounded-xl p-3.5 bg-bg min-w-0 flex flex-col">
      <div className="flex items-center gap-2 min-w-0">
        <span className="font-semibold truncate">{group.name}</span>
        {group.name !== group.key && (
          <span className="font-mono text-[11px] text-muted truncate">{group.key}</span>
        )}
        <span className="ml-auto text-[11px] rounded-md px-2 py-0.5 flex-none bg-amber-500/15 text-amber-700 dark:text-amber-300">
          {group.items.length} waiting
        </span>
      </div>
      <ul className="mt-1">
        {shown.map((item) => (
          <NeedRow
            key={item.id}
            item={item}
            now={now}
            busy={busyIds.has(item.id)}
            embedded
            onOpen={onOpen}
            onPrimary={onPrimary}
            onSendBack={onSendBack}
          />
        ))}
      </ul>
      {hidden > 0 && (
        <button
          type="button"
          onClick={() => setExpanded(true)}
          className="btn-ghost text-xs px-2.5 py-1 min-h-[32px] mt-2 self-start"
        >
          Show {hidden} more
        </button>
      )}
      {expanded && group.items.length > NEED_PREVIEW && (
        <button
          type="button"
          onClick={() => setExpanded(false)}
          className="btn-ghost text-xs px-2.5 py-1 min-h-[32px] mt-2 self-start"
        >
          Show less
        </button>
      )}
    </div>
  )
}

function workingExternalLinks(item) {
  const isTicket = item.type === 'ticket'
  if (isTicket) {
    const links = []
    if (item.ticket?.pr_url) links.push({ href: item.ticket.pr_url, label: 'PR' })
    if (item.ticket?.agent_url) links.push({ href: item.ticket.agent_url, label: 'Agent' })
    return links
  }
  const links = []
  const prUrl = String(item.pr_url || '').trim()
  const agentUrl = String(item.agent_url || '').trim()
  const runUrl = String(item.run_url || '').trim()
  if (prUrl) links.push({ href: prUrl, label: 'PR' })
  if (agentUrl) links.push({ href: agentUrl, label: 'Fix agent' })
  if (runUrl && runUrl !== prUrl && runUrl !== agentUrl) links.push({ href: runUrl, label: 'Run' })
  return links
}

function WorkingRow({ item, now, onOpenChat, onOpenTicket, onOpenPipeline, onRetry, busy }) {
  const isTicket = item.type === 'ticket'
  const links = workingExternalLinks(item)
  const open = () => {
    if (isTicket) return onOpenTicket(item)
    if (item.type === 'pipeline' && onOpenPipeline) return onOpenPipeline(item)
    return onOpenChat('devops')
  }
  return (
    <li className="flex items-center gap-3 py-2.5 border-t border-border first:border-t-0">
      {item.stuck ? (
        <span className="h-2.5 w-2.5 flex-none rounded-full bg-amber-500" aria-hidden="true" />
      ) : (
        <span className="relative flex h-2.5 w-2.5 flex-none" aria-hidden="true">
          <span className="absolute inline-flex h-full w-full rounded-full bg-green-500 opacity-60 animate-ping" />
          <span className="relative inline-flex h-2.5 w-2.5 rounded-full bg-green-500" />
        </span>
      )}
      <button
        type="button"
        onClick={open}
        className="min-w-0 flex-1 text-left group rounded focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
        title={isTicket ? 'Open the card' : 'Show deploy progress'}
      >
        <span className="block truncate font-medium group-hover:text-accent transition-colors">
          <ProjectTag project={projectOf(item)} label={isTicket ? item.ticket.key : item.project_key} />
          {isTicket ? item.ticket.title : item.version ? `Version ${item.version}` : 'Deploy pipeline'}
        </span>
        <span className="block truncate text-xs text-muted">
          {item.stuck ? `Stuck in ${item.stage.toLowerCase()} for ${timeAgo(item.since, now)}` : item.stage}
        </span>
      </button>
      {links.map((link) => (
        <a
          key={`${link.label}:${link.href}`}
          href={link.href}
          target="_blank"
          rel="noreferrer"
          className="text-xs text-accent hover:underline flex-none"
        >
          {link.label}
        </a>
      ))}
      {item.stuck && isTicket && (
        <button
          type="button"
          disabled={busy}
          onClick={() => onRetry(item)}
          className="btn-secondary text-xs px-2.5 py-1 min-h-[30px] flex-none"
          title="Move the card to To Do and back, so the AI step starts again"
        >
          {busy ? '…' : 'Retry'}
        </button>
      )}
      {!item.stuck && <span className="text-[11px] text-muted w-9 text-right flex-none">{timeAgo(item.since, now)}</span>}
    </li>
  )
}

const STATE_BADGE = {
  waiting: 'bg-amber-500/15 text-amber-700 dark:text-amber-300',
  running: 'bg-green-500/15 text-green-700 dark:text-green-300',
  idle: 'bg-surface text-muted',
}

function latestDeployLine(latest) {
  if (!latest || (!latest.version && !latest.released_at)) return 'No deploy yet'
  const raw = String(latest.version || '').trim()
  const version = raw ? (raw.toLowerCase().startsWith('v') ? raw : `v${raw}`) : ''
  let when = ''
  if (latest.released_at) {
    const d = new Date(latest.released_at)
    if (!Number.isNaN(d.getTime())) {
      const date = d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })
      const time = d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })
      when = `${date}, ${time}`
    }
  }
  if (version && when) return `Latest deploy: ${version}, ${when}`
  if (version) return `Latest deploy: ${version}`
  if (when) return `Latest deploy: ${when}`
  return 'No deploy yet'
}

const PENDING_SHOWN = 4

function pendingParts(item) {
  const key = String(item?.key || '').trim()
  let title = String(item?.title || '').trim()
  if (key && title.toLowerCase().startsWith(key.toLowerCase())) {
    title = title.slice(key.length).replace(/^[\s:—-]+/, '')
  }
  return { key, title }
}

function pendingHref(url) {
  const raw = String(url || '').trim()
  if (raw.startsWith('https://') || raw.startsWith('http://')) return raw
  if (raw.startsWith('/') && !raw.startsWith('//')) return raw
  return ''
}

function PendingChanges({ items, count, ahead, checking = false }) {
  const [expanded, setExpanded] = useState(false)
  const list = (Array.isArray(items) ? items : []).filter((item) => {
    const parts = pendingParts(item)
    return parts.key || parts.title
  })
  if (!list.length) {
    // ahead=null means the git compare is not in this payload yet (shell / timeout).
    // Only show the placeholder while a refresh is in flight — not forever.
    if (!checking) return null
    return (
      <div className="mt-2.5 min-w-0">
        <p className="text-[10px] uppercase tracking-wider text-muted font-semibold">Next deploy</p>
        <p className="text-[11px] text-muted mt-1 flex items-center gap-1.5">
          <RefreshSpinner label="Checking undeployed changes" />
          Checking for undeployed changes…
        </p>
      </div>
    )
  }
  const shown = expanded ? list : list.slice(0, PENDING_SHOWN)
  const hidden = list.length - shown.length
  const commitTotal = Math.max(Number(count) || 0, list.length)
  const extraCommits = commitTotal > list.length ? commitTotal - list.length : 0
  const staleWhileUnknown = checking || (ahead !== true && ahead !== false)
  return (
    <div className="mt-2.5 min-w-0">
      <p className="text-[10px] uppercase tracking-wider text-muted font-semibold flex items-center gap-1.5">
        Next deploy
        {staleWhileUnknown && <RefreshSpinner label="Updating next deploy" />}
      </p>
      <ul className="mt-1 space-y-0.5" aria-label="Changes in the next deploy">
        {shown.map((item, i) => {
          const { key, title } = pendingParts(item)
          const href = pendingHref(item?.url)
          const label = (
            <>
              {key ? <span className="font-mono text-text">{key}</span> : null}
              {key && title ? ' ' : null}
              {title ? <span>{title}</span> : null}
            </>
          )
          return (
            <li key={`${key || href || 'change'}-${i}`} className="min-w-0">
              {href ? (
                <a
                  href={href}
                  {...(href.startsWith('http') ? { target: '_blank', rel: 'noreferrer' } : {})}
                  className="block truncate text-[11px] leading-4 text-muted hover:text-accent hover:underline"
                >
                  {label}
                </a>
              ) : (
                <span className="block truncate text-[11px] leading-4 text-muted">{label}</span>
              )}
            </li>
          )
        })}
        {extraCommits > 0 && (expanded || hidden === 0) && (
          <li className="text-[11px] text-muted">
            {extraCommits} more commit{extraCommits === 1 ? '' : 's'} ahead
          </li>
        )}
      </ul>
      {hidden > 0 && (
        <button
          type="button"
          onClick={() => setExpanded(true)}
          className="btn-ghost text-xs px-2.5 py-1 min-h-[32px] mt-1.5 self-start"
        >
          Show {hidden} more
        </button>
      )}
      {expanded && list.length > PENDING_SHOWN && (
        <button
          type="button"
          onClick={() => setExpanded(false)}
          className="btn-ghost text-xs px-2.5 py-1 min-h-[32px] mt-1.5 self-start"
        >
          Show less
        </button>
      )}
    </div>
  )
}

function stagingPrimaryCommand(row) {
  const commands = Array.isArray(row?.commands) ? row.commands : []
  if (!commands.length) return null
  const wanted = String(row?.primary_prompt || '').trim()
  if (wanted) {
    const match = commands.find((c) => String(c?.prompt || '').trim() === wanted)
    if (match) return match
  }
  // Fallback when an older API omits primary_prompt: prefer Update once the
  // stack is live, otherwise Prepare staging.
  if (row?.staging_live) {
    const update = commands.find((c) => /update staging/i.test(c.prompt || ''))
    if (update) return update
  }
  return commands.find((c) => /prepare staging/i.test(c.prompt || '')) || commands[0]
}

function shipExternalLinks(row, { running } = {}) {
  const links = []
  const repoUrl = String(row?.repo_url || '').trim()
  const prUrl = String(row?.pr_url || '').trim()
  const agentUrl = String(row?.agent_url || '').trim()
  const runUrl = String(row?.run_url || '').trim()
  if (repoUrl) {
    const shortRepo = String(row.repo || '').includes('/')
      ? String(row.repo).split('/').pop()
      : row.repo || 'GitHub'
    links.push({ href: repoUrl, label: shortRepo || 'GitHub', kind: 'repo' })
  }
  if (running && prUrl) links.push({ href: prUrl, label: 'PR', kind: 'pr' })
  if (running && agentUrl) links.push({ href: agentUrl, label: 'Fix agent', kind: 'agent' })
  if (running && runUrl && runUrl !== prUrl && runUrl !== agentUrl) {
    links.push({ href: runUrl, label: 'Run', kind: 'run' })
  }
  return links
}

function ShipCard({
  row,
  steps = [],
  busy,
  localTracking,
  checkingPending = false,
  onCommand,
  onOpenProgress,
  onReview,
  onReleaseMode,
}) {
  const isDev = row.release_mode === 'development'
  const primary = row.mode === 'versioned' ? row.commands[0] : stagingPrimaryCommand(row)
  const others = row.commands.filter((c) => c !== primary)
  const deployClass = row.deploy_ready ? 'btn-accent' : 'btn-secondary'
  const missingVersion = row.mode === 'versioned' && !isDev && !row.version
  const deployTitle = missingVersion
    ? 'No open version. Create one under Releases on the board.'
    : row.deploy_ready
      ? undefined
      : 'No new changes since the latest deploy'
  // Client may still track a prepare/deploy after the drawer closes, before the
  // server poll shows up — treat that like Running so Show progress stays available.
  const state = row.state === 'idle' && localTracking ? 'running' : row.state
  const detail = state === 'running' && !row.detail && localTracking ? 'Preparing the release' : row.detail
  const step = state === 'running' && row.step == null && localTracking ? 0 : row.step
  const links = shipExternalLinks(row, { running: state === 'running' || state === 'waiting' })
  return (
    <div className="border border-border rounded-xl p-3.5 bg-bg min-w-0 flex flex-col">
      <div className="flex items-center gap-2 min-w-0">
        <span className="font-semibold truncate">{row.name}</span>
        <span className="font-mono text-[11px] text-muted truncate">{row.key}</span>
        <span
          className={`ml-auto text-[11px] rounded-md px-2 py-0.5 flex-none ${
            isDev ? 'bg-surface-muted text-muted' : 'bg-green-500/15 text-green-700 dark:text-green-300'
          }`}
          title={isDev ? 'Work merges straight to the production branch' : 'Versioned releases'}
        >
          {isDev ? 'Development' : 'Production'}
        </span>
        <span className={`text-[11px] rounded-md px-2 py-0.5 flex-none ${STATE_BADGE[state] || STATE_BADGE.idle}`}>
          {state === 'idle' ? 'Idle' : state === 'running' ? 'Running' : 'Waiting for you'}
        </span>
      </div>
      <p className="text-xs text-muted mt-1">
        {isDev
          ? 'Work merges straight to the production branch. Deploy ships it as is.'
          : row.mode === 'versioned'
          ? row.release_error
            ? 'Could not load releases. The cockpit retries every 15 seconds.'
            : row.version
            ? row.cut_count == null
              ? `Version ${row.version}`
              : `Version ${row.version} · ${row.cut_count} card${row.cut_count === 1 ? '' : 's'} in the cut`
            : state === 'idle'
              ? 'No open version. Create one under Releases on the board.'
              : 'Deploy in progress'
          : 'Staging rehearsal, then production'}
      </p>
      {steps.length > 0 && !isDev && (
        <div className="mt-3" aria-label={step == null ? 'Not started' : `Step ${step + 1} of ${steps.length}: ${steps[step]}`}>
          <div className="flex gap-1">
            {steps.map((label, i) => (
              <span
                key={label}
                className={`h-1.5 flex-1 rounded-full ${
                  step == null || i > step
                    ? 'bg-surface-muted'
                    : i < step
                      ? 'bg-green-500'
                      : state === 'waiting'
                        ? 'bg-amber-500'
                        : 'bg-accent animate-pulse'
                }`}
              />
            ))}
          </div>
          <div className="flex text-[10px] text-muted mt-1">
            {steps.map((label, i) => (
              <span key={label} className={`flex-1 ${step === i ? 'text-text font-semibold' : ''}`}>
                {label}
              </span>
            ))}
          </div>
        </div>
      )}
      <p className="text-sm mt-2 min-h-[20px]">{detail || ''}</p>
      {links.length > 0 && (
        <div className="flex flex-wrap gap-x-3 gap-y-1 mt-1.5 text-xs" aria-label="Project links">
          {links.map((link) => (
            <a
              key={`${link.kind}:${link.href}`}
              href={link.href}
              target="_blank"
              rel="noreferrer"
              className="text-accent hover:underline truncate max-w-full"
              title={link.href}
            >
              {link.label}
            </a>
          ))}
        </div>
      )}
      <div className="flex flex-wrap gap-1.5 mt-3">
        {state === 'waiting' ? (
          <button type="button" onClick={() => onReview(row)} className={`${deployClass} text-xs px-3 py-1 min-h-[34px]`}>
            Review deploy
          </button>
        ) : state === 'running' ? (
          <button type="button" onClick={() => onOpenProgress(row)} className="btn-secondary text-xs px-3 py-1 min-h-[34px]">
            Show progress
          </button>
        ) : (
          primary && (
            <button
              type="button"
              disabled={busy || missingVersion}
              onClick={() => onCommand(row, primary)}
              title={deployTitle}
              className={`${deployClass} text-xs px-3 py-1 min-h-[34px]`}
            >
              {primary.label}
            </button>
          )
        )}
        {others.map((cmd) => (
          <button
            key={cmd.prompt}
            type="button"
            disabled={busy || state === 'running'}
            onClick={() => onCommand(row, cmd)}
            className="btn-ghost text-xs px-2.5 py-1 min-h-[34px]"
          >
            {cmd.label}
          </button>
        ))}
        {row.mode === 'versioned' && (
          <button
            type="button"
            onClick={() => onReleaseMode(row)}
            className={`${isDev ? 'btn-secondary' : 'btn-ghost'} text-xs px-2.5 py-1 min-h-[34px] ${isDev ? '' : 'ml-auto'}`}
          >
            {isDev ? 'Go to production' : 'Release mode'}
          </button>
        )}
      </div>
      <PendingChanges
        items={row.pending}
        count={row.pending_count}
        ahead={row.ahead}
        checking={checkingPending}
      />
      <p className="text-[11px] text-muted mt-auto pt-3">{latestDeployLine(row.latest_deploy)}</p>
    </div>
  )
}

function formatAmount(value, currency) {
  if (value == null) return '–'
  const rounded = Math.round(value)
  const text = Math.abs(rounded).toLocaleString('sv-SE')
  const sign = rounded < 0 ? '−' : ''
  return currency === 'USD' ? `${sign}$${text}` : `${sign}${text} kr`
}

function formatMoney(value, currency) {
  if (value == null || Number.isNaN(Number(value))) return '–'
  const n = Number(value)
  if (currency === 'USD') {
    const sign = n < 0 ? '−' : ''
    return `${sign}$${Math.abs(n).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
  }
  return formatAmount(n, 'SEK')
}

function shareLabel(amount, total) {
  const whole = Number(total)
  const part = Number(amount)
  if (!whole || Number.isNaN(part)) return ''
  return `${Math.round((Math.abs(part) / Math.abs(whole)) * 100)}%`
}

function shortWhen(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })
}

function releaseLabel(item) {
  if (!item) return ''
  if (typeof item === 'string') return item
  return `${item.project_key || ''} ${item.name || ''}`.trim()
}

function statusLabel(status) {
  if (status === 'Final approval (manual)') return 'Final approval'
  return status || ''
}

function prLabel(url) {
  const match = String(url || '').match(/github\.com\/([^/]+\/[^/]+)\/pull\/(\d+)/i)
  if (match) return `${match[1]}#${match[2]}`
  return url
}

function Tile({ label, value, sub, tone = '', onClick }) {
  const className = `bg-surface rounded-lg px-3 py-2.5 min-w-0 text-left w-full border-0 ${
    onClick ? 'hover:bg-surface-muted transition-colors cursor-pointer' : ''
  }`
  const body = (
    <>
      <span className="block text-[11px] text-muted truncate">{label}</span>
      <span className={`block text-lg font-semibold leading-tight truncate ${tone}`}>{value}</span>
      {sub && <span className="block text-[11px] text-muted truncate">{sub}</span>}
    </>
  )
  if (!onClick) {
    return <div className={className}>{body}</div>
  }
  return (
    <button type="button" onClick={onClick} className={className} aria-label={`Show breakdown of ${label}`}>
      {body}
    </button>
  )
}

function BreakdownSection({ title, children }) {
  return (
    <section className="mb-5">
      <h4 className="text-sm font-semibold mb-2">{title}</h4>
      {children}
    </section>
  )
}

function AmountRows({ rows, currency, total, empty = 'Nothing in this group.' }) {
  if (!rows?.length) return <p className="text-sm text-muted">{empty}</p>
  const peak = Math.max(...rows.map((row) => Math.abs(Number(row.amount) || 0)), 0)
  return (
    <ul className="space-y-2.5">
      {rows.map((row) => {
        const width = peak > 0 ? Math.max(4, Math.round((Math.abs(Number(row.amount) || 0) / peak) * 100)) : 0
        const extra = [row.calls ? `${row.calls} call${row.calls === 1 ? '' : 's'}` : '', row.project || '', shareLabel(row.amount, total)]
          .filter(Boolean)
          .join(' · ')
        return (
          <li key={`${row.name || row.label}-${row.project || ''}`}>
            <div className="flex items-baseline gap-3 text-sm">
              <span className="flex-1 min-w-0 truncate">{row.label || row.name}</span>
              {extra && <span className="text-[11px] text-muted flex-none">{extra}</span>}
              <span className="font-medium tabular-nums flex-none">{formatMoney(row.amount, currency)}</span>
            </div>
            <div className="mt-1 h-1 rounded-full bg-surface-muted overflow-hidden">
              <div className="h-full rounded-full bg-accent/80" style={{ width: `${width}%` }} />
            </div>
          </li>
        )
      })}
    </ul>
  )
}

function CardLink({ card, onOpen }) {
  return (
    <button
      type="button"
      disabled={!card.key}
      onClick={() => onOpen?.(card)}
      className="w-full text-left py-1.5 px-1 -mx-1 rounded flex gap-2 items-baseline hover:bg-surface disabled:cursor-default"
    >
      <span className="font-mono text-xs flex-none">{card.key}</span>
      <span className="text-sm truncate flex-1 min-w-0">
        <span className="truncate block">{card.title || 'Untitled'}</span>
        {cycleTimeLabel(card) && (
          <span className="text-[11px] text-muted block truncate">{cycleTimeLabel(card)}</span>
        )}
      </span>
      <span className="text-[11px] text-muted flex-none">{statusLabel(card.status)}</span>
    </button>
  )
}

function ShippedBreakdown({ week, onOpenCard }) {
  const cards = Array.isArray(week?.cards) ? week.cards : null
  if (!cards) return <p className="text-sm text-muted">Still loading the cards.</p>
  if (!cards.length) return <p className="text-sm text-muted">Nothing shipped in the last 7 days.</p>
  const byAssignee = week?.by_assignee || {}
  const byReporter = week?.by_reporter || {}
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted">
        {week.shipped} card{week.shipped === 1 ? '' : 's'} reached Done or Final approval in the last 7 days.
      </p>
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
        <div className="border border-border rounded-xl p-3 bg-surface/40">
          <p className="text-[11px] text-muted">Total shipped</p>
          <p className="text-xl font-semibold tabular-nums">{cards.length}</p>
        </div>
        <div className="border border-border rounded-xl p-3 bg-surface/40">
          <p className="text-[11px] text-muted">Human assignee</p>
          <p className="text-xl font-semibold tabular-nums">{week?.shipped_human ?? 0}</p>
        </div>
        <div className="border border-border rounded-xl p-3 bg-surface/40">
          <p className="text-[11px] text-muted">AI agent assignee</p>
          <p className="text-xl font-semibold tabular-nums">{week?.shipped_agent ?? 0}</p>
        </div>
      </div>
      <div className="grid sm:grid-cols-2 gap-3">
        <section>
          <h4 className="text-xs font-medium text-muted mb-1">By assignee</h4>
          <ul className="text-sm space-y-1">
            {Object.entries(byAssignee)
              .sort((a, b) => b[1] - a[1])
              .map(([name, count]) => (
                <li key={`assignee-${name}`} className="flex justify-between gap-2">
                  <span className="truncate">{name}</span>
                  <span className="tabular-nums text-muted">{count}</span>
                </li>
              ))}
          </ul>
        </section>
        <section>
          <h4 className="text-xs font-medium text-muted mb-1">By reporter</h4>
          <ul className="text-sm space-y-1">
            {Object.entries(byReporter)
              .sort((a, b) => b[1] - a[1])
              .map(([name, count]) => (
                <li key={`reporter-${name}`} className="flex justify-between gap-2">
                  <span className="truncate">{name}</span>
                  <span className="tabular-nums text-muted">{count}</span>
                </li>
              ))}
          </ul>
        </section>
      </div>
      <ul className="divide-y divide-border">
        {cards.map((card) => (
          <li key={card.key || `${card.title}-${card.shipped_at || card.updated_at}`} className="py-2">
            <button
              type="button"
              disabled={!card.key}
              onClick={() => onOpenCard?.(card)}
              className="w-full text-left rounded px-1 -mx-1 hover:bg-surface disabled:cursor-default space-y-1"
            >
              <div className="flex gap-2 items-baseline">
                <span className="font-mono text-xs flex-none">{card.key}</span>
                <span className="text-sm truncate flex-1">{card.title || 'Untitled'}</span>
                <span className="text-[11px] text-muted flex-none">
                  {shortWhen(card.shipped_at || card.updated_at)}
                </span>
              </div>
              <div className="flex flex-wrap gap-2 items-center">
                <ActorBadge actor={card.assignee} compact />
                <span className="text-[11px] text-muted">from</span>
                <ActorBadge actor={card.reporter} compact />
              </div>
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}

function ReleasesBreakdown({ week, onOpenRelease }) {
  const items = week?.releases || []
  if (!items.length) return <p className="text-sm text-muted">No releases in the last 7 days.</p>
  return (
    <ul>
      {items.map((item) => {
        if (typeof item === 'string') {
          return (
            <li key={item} className="text-sm py-1.5">
              {item}
            </li>
          )
        }
        const count = Array.isArray(item.issues) ? item.issues.length : null
        return (
          <li key={`${item.project_key}-${item.name}-${item.released_at}`}>
            <button
              type="button"
              onClick={() => onOpenRelease?.(item)}
              aria-label={`Show cards in ${releaseLabel(item)}`}
              className="w-full text-left py-1.5 px-1 -mx-1 rounded flex items-baseline gap-2 hover:bg-surface"
            >
              <ProjectTag project={item.project_key} />
              <span className="text-sm font-medium truncate min-w-0 flex-1">{item.name || 'Release'}</span>
              {count != null && (
                <span className="text-xs text-muted flex-none">
                  {count} {count === 1 ? 'card' : 'cards'}
                </span>
              )}
              <span className="text-xs text-muted ml-auto flex-none">{shortWhen(item.released_at)}</span>
            </button>
          </li>
        )
      })}
    </ul>
  )
}

function ReleaseIssues({ release, onOpenCard }) {
  const issues = release?.issues
  if (!Array.isArray(issues)) return <p className="text-sm text-muted">Still loading the cards.</p>
  if (!issues.length) return <p className="text-sm text-muted">No cards are tagged with this version.</p>
  return (
    <div>
      <p className="text-sm text-muted mb-3">
        {`${issues.length} ${issues.length === 1 ? 'card' : 'cards'} tagged ${release?.name || 'this version'}.`}
      </p>
      <ul>
        {issues.map((card) => (
          <li key={card.key || `${card.title}-${card.updated_at}`}>
            <CardLink card={card} onOpen={onOpenCard} />
          </li>
        ))}
      </ul>
    </div>
  )
}

function SpendBreakdown({ money }) {
  const ai = money?.ai
  if (!ai) return <p className="text-sm text-muted">Still loading spend.</p>
  if (ai.error) return <p className="text-sm text-red-600">{ai.error}</p>
  const breakdown = ai.breakdown || {}
  const providers = breakdown.providers?.length ? breakdown.providers : ai.top || []
  const invoice = breakdown.invoice || {}
  const change =
    ai.change_pct == null
      ? ''
      : `${ai.change_pct > 0 ? '+' : ''}${ai.change_pct}% vs ${formatMoney(ai.prior_week, 'USD')} the week before`
  return (
    <div>
      <p className="text-2xl font-semibold">{formatMoney(ai.week, 'USD')}</p>
      {change && <p className="text-sm text-muted mt-1">{change}</p>}
      <p className="text-xs text-muted mt-2 mb-4">
        This total is AI costs (LLM + Cursor + Tavily). The cloud invoice is separate and is not added in.
      </p>
      <p className="text-xs text-muted mb-4">
        Prefer the full charts on the spend page — this list is a compact fallback.
      </p>
      {breakdown.projects?.length > 0 && (
        <BreakdownSection title="By board project">
          <AmountRows rows={breakdown.projects} currency="USD" total={ai.week} />
        </BreakdownSection>
      )}
      {breakdown.areas?.length > 0 && (
        <BreakdownSection title="By area">
          <AmountRows rows={breakdown.areas} currency="USD" total={ai.week} />
        </BreakdownSection>
      )}
      <BreakdownSection title="By provider">
        <AmountRows rows={providers} currency="USD" total={ai.week} empty="No provider totals." />
      </BreakdownSection>
      {breakdown.apps?.length > 0 && (
        <BreakdownSection title="By product">
          <AmountRows rows={breakdown.apps} currency="USD" total={ai.week} />
        </BreakdownSection>
      )}
      {(breakdown.features?.length > 0 || breakdown.features_more?.count) && (
        <BreakdownSection title="By feature">
          <AmountRows rows={breakdown.features} currency="USD" total={ai.week} empty="No feature totals." />
          {breakdown.features_more?.count > 0 && (
            <p className="text-xs text-muted mt-2">
              {breakdown.features_more.count} more {breakdown.features_more.count === 1 ? 'feature' : 'features'},{' '}
              {formatMoney(breakdown.features_more.amount, 'USD')}
            </p>
          )}
        </BreakdownSection>
      )}
      {breakdown.model_tiers?.length > 0 && (
        <BreakdownSection title="By model">
          <AmountRows rows={breakdown.model_tiers} currency="USD" total={ai.week} />
        </BreakdownSection>
      )}
      <BreakdownSection title="Cloud invoice">
        {invoice.amount == null ? (
          <p className="text-sm text-muted">Cloud billing is not set up.</p>
        ) : (
          <>
            <p className="text-sm mb-2">{formatMoney(invoice.amount, 'USD')} this week, not included above.</p>
            {invoice.lines?.length > 0 && <AmountRows rows={invoice.lines} currency="USD" total={invoice.amount} />}
          </>
        )}
      </BreakdownSection>
      {breakdown.pull_requests?.length > 0 && (
        <BreakdownSection title="Largest pull requests">
          <ul className="space-y-1.5">
            {breakdown.pull_requests.map((pr) => (
              <li key={pr.url} className="flex items-baseline gap-3 text-sm">
                <a href={pr.url} target="_blank" rel="noreferrer" className="text-accent truncate flex-1">
                  {prLabel(pr.url)}
                </a>
                <span className="font-medium tabular-nums flex-none">{formatMoney(pr.amount, 'USD')}</span>
              </li>
            ))}
          </ul>
        </BreakdownSection>
      )}
      {ai.errors?.length > 0 && <p className="text-xs text-red-600">Could not read: {ai.errors.join(', ')}</p>}
    </div>
  )
}

function CompanyBreakdown({ company }) {
  if (!company) return <p className="text-sm text-muted">These numbers are no longer loaded.</p>
  if (company.error) return <p className="text-sm text-red-600">{company.error}</p>
  const lines = (company.cost_lines || []).map((line) => ({
    name: `${line.account || ''} ${line.name || ''}`.trim(),
    label: `${line.account || ''} ${line.name || ''}`.trim(),
    amount: line.amount,
  }))
  return (
    <div>
      <div className="grid grid-cols-3 gap-2 mb-4">
        {[
          ['Result', company.result],
          ['Revenue', company.revenue],
          ['Costs', company.costs],
        ].map(([label, value]) => (
          <div key={label} className="bg-surface rounded-lg px-3 py-2 min-w-0">
            <p className="text-[11px] text-muted">{label}</p>
            <p className="font-semibold truncate">{formatAmount(value, 'SEK')}</p>
          </div>
        ))}
      </div>
      {(company.prev_result != null || company.prev_costs != null) && (
        <p className="text-sm text-muted mb-4">
          Previous month: result {formatAmount(company.prev_result, 'SEK')}, costs {formatAmount(company.prev_costs, 'SEK')}
          {company.prev_revenue != null ? `, revenue ${formatAmount(company.prev_revenue, 'SEK')}` : ''}
        </p>
      )}
      <BreakdownSection title="Largest costs">
        <AmountRows rows={lines} currency="SEK" total={company.costs} empty="No cost accounts this month." />
      </BreakdownSection>
      <BreakdownSection title="Cash and balances">
        <ul className="text-sm space-y-1">
          {[
            ['Cash', company.cash],
            ['Receivables', company.receivables],
            ['Payables', company.payables],
          ].map(([label, value]) => (
            <li key={label} className="flex justify-between gap-3">
              <span>{label}</span>
              <span className="tabular-nums">{formatAmount(value, 'SEK')}</span>
            </li>
          ))}
        </ul>
      </BreakdownSection>
      {(company.unbooked || company.inbox) ? (
        <p className="text-sm text-muted">
          {company.unbooked || 0} unbooked bank {company.unbooked === 1 ? 'row' : 'rows'}
          {' · '}
          {company.inbox || 0} inbox {company.inbox === 1 ? 'item' : 'items'}
        </p>
      ) : null}
      {company.year_result != null && (
        <p className="text-sm text-muted mt-3">
          Year to date: result {formatAmount(company.year_result, 'SEK')}, revenue {formatAmount(company.year_revenue, 'SEK')}, costs{' '}
          {formatAmount(company.year_costs, 'SEK')}
        </p>
      )}
    </div>
  )
}

function OutsideAgentBudgetStrip({ agents, selectedId = '', onSelectAgent }) {
  const rows = (agents || []).filter((a) => a && a.id)
  if (!rows.length) return null
  return (
    <div className="mt-4 border-t border-border pt-3">
      <h4 className="text-[11px] uppercase tracking-wider text-muted font-semibold mb-1">Outside agents, this month</h4>
      <p className="text-[11px] text-muted mb-2">
        Gateway calls always shown. Bigas $ is list-price LLM cost from tools this agent ran (not the agent’s own
        Grok/Cursor bill).
      </p>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-[10px] uppercase tracking-wider text-muted">
              <th className="py-1 pr-2 font-semibold">Agent</th>
              <th className="py-1 pr-2 font-semibold">Calls</th>
              <th className="py-1 pr-2 font-semibold">Bigas $</th>
              <th className="py-1 font-semibold">Spend</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((agent) => {
              const b = agent.budget || {}
              const used = b.used || {}
              const limits = b.limits || {}
              const currency = limits.currency || agent.budget_currency || 'SEK'
              const spendUsed = used.spend ?? 0
              const spendMax = limits.spend
              const bigasUsd = Number(used.bigas_usd ?? 0)
              return (
                <tr key={agent.id} className="border-t border-border">
                  <td className="py-1 pr-2 font-medium">
                    {onSelectAgent ? (
                      <button
                        type="button"
                        className={`text-left ${selectedId === agent.id ? 'underline' : ''}`}
                        aria-pressed={selectedId === agent.id}
                        title="Filter agent runs to this agent"
                        onClick={() => onSelectAgent(agent.id)}
                      >
                        {agent.name || agent.id}
                      </button>
                    ) : (
                      agent.name || agent.id
                    )}
                    {agent.paused_by_budget ? (
                      <span className="ml-1 text-[10px] text-amber-600 dark:text-amber-400">paused</span>
                    ) : null}
                  </td>
                  <td className="py-1 pr-2 tabular-nums text-muted">
                    {used.calls ?? 0}
                    {limits.calls != null ? ` / ${limits.calls}` : ''}
                  </td>
                  <td className="py-1 pr-2 tabular-nums text-muted">
                    ${bigasUsd.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                  </td>
                  <td className="py-1 tabular-nums text-muted">
                    {spendMax == null ? `${spendUsed} ${currency}` : `${spendUsed} / ${spendMax} ${currency}`}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function AgentStatusBreakdown({ week, money, gatewayAgents }) {
  const [runsAgent, setRunsAgent] = useState('')
  const rows = mergeAgentStatus(week, money)
  return (
    <div>
      <p className="text-[11px] text-muted mb-2">
        7-day averages by type. Implement from cycle stamps; other times from run duration; cost is list
        price.
      </p>
      {money?.ai?.error && <p className="text-xs text-red-600 mb-2">{money.ai.error}</p>}
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-[10px] uppercase tracking-wider text-muted">
              <th className="py-1 pr-2 font-semibold">Agent</th>
              <th className="py-1 pr-2 font-semibold">Avg time</th>
              <th className="py-1 pr-2 font-semibold">Cost</th>
              <th className="py-1 pr-2 font-semibold">$/call</th>
              <th className="py-1 font-semibold">Budget</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => {
              const time = agentTimeLabel(row)
              const weekPending = week?.shipped == null
              const timeLoading =
                row.id === 'implement'
                  ? week?.cycle_sample_count == null && weekPending
                  : row.id === 'research' || row.id === 'design'
                    ? row.avg_hours == null && (money == null || weekPending)
                    : money == null
              return (
                <tr key={row.id} className="border-t border-border">
                  <td className="py-1 pr-2 font-medium">{row.label}</td>
                  <td className="py-1 pr-2 text-muted">{time || (timeLoading ? '…' : '—')}</td>
                  <td className="py-1 pr-2 tabular-nums">
                    {row.cost_usd == null ? '—' : formatMoney(row.cost_usd, 'USD')}
                  </td>
                  <td className="py-1 pr-2 tabular-nums text-muted">
                    {row.cost_per_call == null ? '—' : formatMoney(row.cost_per_call, 'USD')}
                  </td>
                  <td className="py-1 tabular-nums text-muted" title="Per-agent monthly budget">
                    {row.budget_usd == null ? '—' : formatMoney(row.budget_usd, 'USD')}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      <OutsideAgentBudgetStrip
        agents={gatewayAgents}
        selectedId={runsAgent}
        onSelectAgent={(id) => setRunsAgent((current) => (current === id ? '' : id))}
      />
      <div className="mt-1">
        <h4 className="text-[11px] uppercase tracking-wider text-muted font-semibold mb-1">Agent runs</h4>
        <AgentRunsPanel
          embedded
          agents={gatewayAgents || []}
          initialAgent={runsAgent}
          onAgentChange={setRunsAgent}
        />
      </div>
    </div>
  )
}

function WeekBreakdown({ kind, companyLabel, week, money, release, onOpenCard, onOpenRelease, gatewayAgents }) {
  if (kind === 'shipped') return <ShippedBreakdown week={week} onOpenCard={onOpenCard} />
  if (kind === 'releases' && release) return <ReleaseIssues release={release} onOpenCard={onOpenCard} />
  if (kind === 'releases') return <ReleasesBreakdown week={week} onOpenRelease={onOpenRelease} />
  if (kind === 'agents') return <AgentStatusBreakdown week={week} money={money} gatewayAgents={gatewayAgents} />
  if (kind === 'ai') return <SpendBreakdown money={money} />
  if (kind === 'company') {
    const company = (money?.books?.companies || []).find((row) => row.label === companyLabel)
    return <CompanyBreakdown company={company} />
  }
  return null
}

function WeekTiles({
  week,
  money,
  moneyError,
  marketing,
  onOpen,
  onOpenSocialPosts,
  onOpenSpend,
  onOpenAgents,
  onOpenShipped,
}) {
  const tiles = []
  if (week) {
    const top = Object.entries(week.shipped_by_project || {})
      .sort((a, b) => b[1] - a[1])
      .slice(0, 3)
      .map(([k, n]) => `${k} ${n}`)
      .join(' · ')
    const releaseSub = (week.releases || []).slice(0, 3).map(releaseLabel).filter(Boolean).join(' · ')
    tiles.push(
      <Tile
        key="shipped"
        label="Cards shipped, 7 days"
        value={week.shipped == null ? '…' : week.shipped}
        sub={week.shipped == null ? 'Loading…' : top || 'None yet'}
        onClick={
          week.shipped == null
            ? undefined
            : () => (onOpenShipped ? onOpenShipped() : onOpen('shipped'))
        }
      />,
    )
    tiles.push(
      <Tile
        key="releases"
        label="Releases, 7 days"
        value={(week.releases || []).length}
        sub={releaseSub || 'None'}
        onClick={() => onOpen('releases')}
      />,
    )
    const avgPr = formatHours(week.avg_hours_to_pr)
    const avgMerge = formatHours(week.avg_hours_to_merge)
    const cycleLoading = week.cycle_sample_count == null && week.shipped == null
    const agentRows = mergeAgentStatus(week, money)
    tiles.push(
      <Tile
        key="agents"
        label="Agents, 7 days"
        value={cycleLoading ? '…' : avgMerge || avgPr || '—'}
        sub={cycleLoading ? 'Loading…' : agentTileSummary(agentRows)}
        onClick={() => (onOpenAgents ? onOpenAgents() : onOpen('agents'))}
      />,
    )
  }
  const ai = money?.ai
  if (ai?.configured) {
    tiles.push(
      <Tile
        key="ai"
        label="AI and cloud spend, 7 days"
        value={ai.error ? 'Error' : formatAmount(ai.week, 'USD')}
        tone={ai.change_pct > 20 ? 'text-red-600 dark:text-red-400' : ''}
        sub={
          ai.error
            ? ai.error
            : ai.change_pct == null
              ? (ai.top || []).map((t) => t.name).join(' · ')
              : `${ai.change_pct > 0 ? '+' : ''}${ai.change_pct}% vs the week before`
        }
        onClick={() => (onOpenSpend ? onOpenSpend() : onOpen('ai'))}
      />,
    )
  }
  const social = (marketing?.projects || []).find((p) => p.scheduled_count > 0 || p.posted_count > 0) || marketing?.projects?.[0]
  if (social) {
    const next = social.next_post_at ? timeAgo(social.next_post_at) : '—'
    tiles.push(
      <Tile
        key="social"
        label="Social posts queue"
        value={social.scheduled_count ?? 0}
        sub={
          social.next_preview
            ? `Next ${next}: ${social.next_preview}`
            : `${social.posted_count || 0} posted · @${social.account || 'x'}`
        }
        onClick={() => (onOpenSocialPosts ? onOpenSocialPosts() : onOpen('social'))}
      />,
    )
  }
  for (const c of money?.books?.companies || []) {
    tiles.push(
      <Tile
        key={`co-${c.label}`}
        label={`${c.label}, result this month`}
        value={c.error ? 'Error' : formatAmount(c.result, 'SEK')}
        tone={c.result > 0 ? 'text-green-600 dark:text-green-400' : c.result < 0 ? 'text-red-600 dark:text-red-400' : ''}
        onClick={() => onOpen('company', c.label)}
        sub={
          c.error
            ? c.error
            : `Revenue ${formatAmount(c.revenue, 'SEK')} · costs ${formatAmount(c.costs, 'SEK')}${
                c.unbooked ? ` · ${c.unbooked} unbooked` : ''
              }`
        }
      />,
    )
  }
  return (
    <div className="mb-4">
      <div className="grid gap-2 grid-cols-2 md:grid-cols-3 lg:grid-cols-[repeat(auto-fill,minmax(min(100%,12.5rem),1fr))]">{tiles}</div>
      {!money && !moneyError && <p className="text-[11px] text-muted mt-2">Loading money from Accounted and usage sources…</p>}
      {moneyError && <p className="text-[11px] text-red-600 mt-2">{moneyError}</p>}
      {money && !money.books?.configured && !money.ai?.configured && (
        <p className="text-[11px] text-muted mt-2">
          Add ACCOUNTED_API_KEY and ACCOUNTED_CFO_COMPANIES for the books, and BIGAS_USAGE_PROVIDERS for AI spend.
        </p>
      )}
    </div>
  )
}

const STEP_ICON = { done: '✓', todo: '○', pending: '…', ok: '✓', skipped: '–', error: '✗' }
const STEP_TONE = {
  done: 'text-green-600 dark:text-green-400',
  ok: 'text-green-600 dark:text-green-400',
  todo: 'text-muted',
  pending: 'text-amber-600 dark:text-amber-400',
  skipped: 'text-muted',
  error: 'text-red-600 dark:text-red-400',
}

function GoLivePanel({ row, onChanged, showToast }) {
  const [plan, setPlan] = useState(null)
  const [error, setError] = useState('')
  const [version, setVersion] = useState('')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState(null)

  const loadPlan = useCallback(
    async (v = '') => {
      setError('')
      try {
        const next = await fetchProductionPlan(row.key, v)
        setPlan(next)
        if (next.version) setVersion(next.version)
      } catch (err) {
        setError(err.message || 'Could not read the project')
      }
    },
    [row.key],
  )

  useEffect(() => {
    loadPlan()
  }, [loadPlan])

  const apply = async () => {
    setBusy(true)
    try {
      const res = await goToProduction(row.key, version)
      setResult(res)
      if (res.in_production) setPlan((prev) => (prev ? { ...prev, mode: 'production', source: 'app' } : prev))
      showToast(res.in_production ? `${row.name} is in production` : `${row.name}: some steps failed`)
      onChanged()
    } catch (err) {
      setError(err.message || 'Could not go to production')
    } finally {
      setBusy(false)
    }
  }

  const back = async () => {
    setBusy(true)
    try {
      await backToDevelopment(row.key)
      showToast(`${row.name} is back in development`)
      setResult(null)
      onChanged()
      loadPlan()
    } catch (err) {
      setError(err.message || 'Could not switch back')
    } finally {
      setBusy(false)
    }
  }

  if (error && !plan) return <p className="text-sm text-red-600">{error}</p>
  if (!plan) return <p className="text-sm text-muted">Checking {row.name} on GitHub…</p>

  const releaseStep = plan.steps?.find((st) => st.id === 'release')
  const steps = result
    ? (plan.steps || []).map((st) => ({ ...st, ...(result.results || []).find((r) => r.id === st.id) }))
    : plan.steps || []
  const versionRejected =
    (plan.steps || []).length === 0 && String(plan.blocked || '').includes('is not a version like')
  const showVersionInput = !result && (versionRejected || (plan.can_apply && releaseStep?.status === 'todo'))

  return (
    <div className="space-y-4 text-sm">
      <div className="rounded-lg bg-surface p-3 space-y-1">
        <p>
          <b>{plan.mode === 'production' ? 'Production' : 'Development'}</b> · {plan.repo || 'no repo'} · production branch{' '}
          <code className="font-mono">{plan.production_branch}</code>
        </p>
        <p className="text-muted">
          {plan.mode === 'production'
            ? 'Work for each version lands on its own release branch. Prepare deploy reviews the cut and merges it to the production branch through a pull request.'
            : 'Today pull requests merge straight to the production branch. In production, work for version x.y.z lands on a release branch first, and Prepare deploy reviews and merges it.'}
        </p>
      </div>

      {plan.blocked && <p className="rounded-lg bg-amber-500/15 p-3">{plan.blocked}</p>}

      {steps.length > 0 && (
        <ol className="space-y-2">
          {steps.map((st) => (
            <li key={st.id} className="flex gap-2.5">
              <span className={`w-4 flex-none text-center ${STEP_TONE[st.status] || ''}`} aria-hidden="true">
                {STEP_ICON[st.status] || '○'}
              </span>
              <div className="min-w-0">
                <p className="font-medium">{st.title}</p>
                <p className={`text-xs ${st.status === 'error' ? 'text-red-600 dark:text-red-400' : 'text-muted'} break-words`}>
                  {linkify(st.detail || '', 'text-accent hover:underline')}
                </p>
              </div>
            </li>
          ))}
        </ol>
      )}

      {showVersionInput && (
        <label className="block">
          <span className="text-[11px] uppercase tracking-wider text-muted font-semibold">First version</span>
          <input
            className="input-field mt-1 font-mono"
            value={version}
            onChange={(e) => setVersion(e.target.value)}
            onBlur={() => {
              const next = version.trim()
              if (!next || next === (plan.version || '')) return
              if (!/^v?\d+\.\d+\.\d+$/i.test(next)) {
                setError(`'${next}' is not a version like 0.1.0`)
                return
              }
              loadPlan(next)
            }}
            placeholder="0.1.0"
          />
        </label>
      )}

      {error && <p className="text-red-600">{error}</p>}

      <div className="flex gap-2 pt-1">
        {!result && plan.can_apply && (
          <button type="button" disabled={busy} onClick={apply} className="btn-accent text-sm px-4">
            {busy ? 'Working…' : 'Go to production'}
          </button>
        )}
        {plan.mode === 'production' && plan.source === 'app' && (
          <button type="button" disabled={busy} onClick={back} className="btn-secondary text-sm px-3">
            Back to development
          </button>
        )}
      </div>
      {plan.mode === 'production' && plan.source === 'app' && (
        <p className="text-xs text-muted">
          Back to development only changes where new AI work goes. The workflows, release branches and versions stay.
        </p>
      )}
    </div>
  )
}

function Drawer({ open, title, onClose, onBack, children, footer }) {
  useEffect(() => {
    if (!open) return undefined
    const { body } = document
    const previous = body.style.overflow
    body.style.overflow = 'hidden'
    return () => {
      body.style.overflow = previous
    }
  }, [open])

  useEffect(() => {
    if (!open) return undefined
    const onKey = (e) => {
      if (e.key !== 'Escape') return
      if (onBack) onBack()
      else onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onClose, onBack])
  if (!open) return null
  return (
    <div className="fixed inset-0 z-[60]" role="dialog" aria-modal="true" aria-label={typeof title === 'string' ? title : 'Details'}>
      <div className="modal-overlay" onClick={onClose} />
      <div className="absolute bottom-0 inset-x-0 h-[92dvh] rounded-t-2xl lg:rounded-none lg:inset-y-0 lg:left-auto lg:right-0 lg:h-auto lg:w-[560px] bg-elevated shadow-card flex flex-col">
        <div className="flex items-center gap-2 px-4 lg:px-5 py-3 border-b border-border">
          {onBack && (
            <button type="button" onClick={onBack} className="btn-ghost px-2" aria-label="Back">
              ←
            </button>
          )}
          <h3 className="font-semibold flex-1 min-w-0 truncate">{title}</h3>
          <button type="button" onClick={onClose} className="btn-ghost px-2" aria-label="Close">
            ✕
          </button>
        </div>
        <div className="flex-1 overflow-y-auto scrollbar-thin px-4 lg:px-5 py-4">{children}</div>
        {footer && (
          <div className="px-4 lg:px-5 py-3 border-t border-border flex flex-wrap gap-2 modal-footer-safe">{footer}</div>
        )}
      </div>
    </div>
  )
}

function TicketDetail({ item, comment, setComment, reloadKey = 0 }) {
  const [full, setFull] = useState(null)
  const [error, setError] = useState('')
  const seenTicket = useRef(item.ticket.ticket_id)
  useEffect(() => {
    let cancelled = false
    const ticketId = item.ticket.ticket_id
    const switching = seenTicket.current !== ticketId
    seenTicket.current = ticketId
    if (switching) {
      setFull(null)
      setError('')
    }
    fetchTicket(ticketId)
      .then((res) => {
        if (!cancelled) {
          setFull(res.ticket)
          setError('')
        }
      })
      .catch((err) => {
        if (!cancelled) setError(err.message || 'Could not load the card')
      })
    return () => {
      cancelled = true
    }
  }, [item.ticket.ticket_id, reloadKey])

  const comments = full?.comments || []
  const lastAi = [...comments].reverse().find((c) => isSystemComment(c))
  const human = comments.filter((c) => !isSystemComment(c) && commentText(c))
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-2 text-xs">
        <span className="chip-accent">{item.ticket.status}</span>
        {item.ticket.fix_version && (
          <span className="chip-accent">v{String(item.ticket.fix_version).replace(/^v/i, '')}</span>
        )}
        {item.ticket.pr_url && (
          <a className="text-accent hover:underline" href={item.ticket.pr_url} target="_blank" rel="noreferrer">
            Pull request
          </a>
        )}
        {item.ticket.agent_url && (
          <a className="text-accent hover:underline" href={item.ticket.agent_url} target="_blank" rel="noreferrer">
            Cursor agent
          </a>
        )}
      </div>
      {cycleTimeLabel(full || item.ticket) && (
        <p className="text-xs text-muted">{cycleTimeLabel(full || item.ticket)}</p>
      )}
      {error && <p className="text-sm text-red-600">{error}</p>}
      {!full && !error && <p className="text-sm text-muted">Loading the card…</p>}
      {full && (
        <div className="markdown-body cockpit-md text-sm bg-surface rounded-lg p-3 lg:p-4 max-w-none">
          {full.description ? (
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{full.description}</ReactMarkdown>
          ) : (
            <p className="text-muted">No description yet.</p>
          )}
        </div>
      )}
      {lastAi && (
        <div>
          <h4 className="text-[11px] uppercase tracking-wider text-muted font-semibold mb-1">Latest AI note</h4>
          <div className="markdown-body cockpit-md text-sm bg-surface rounded-lg p-3">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{commentText(lastAi)}</ReactMarkdown>
          </div>
        </div>
      )}
      {human.length > 0 && (
        <div>
          <h4 className="text-[11px] uppercase tracking-wider text-muted font-semibold mb-1">Saved for the AI</h4>
          <div className="space-y-2">
            {human.map((entry, idx) => (
              <p key={entry.id || idx} className="text-sm bg-surface rounded-lg p-3 whitespace-pre-wrap break-words">
                {commentText(entry)}
              </p>
            ))}
          </div>
        </div>
      )}
      {item.ticket?.key && (
        <div className="border border-border rounded-lg p-3 bg-surface/50 space-y-2">
          <h4 className="text-[11px] uppercase tracking-wider text-muted font-semibold">Agent runs</h4>
          <TicketAgentRuns issueKey={item.ticket.key} />
        </div>
      )}
      <div>
        <label htmlFor="cockpit-comment" className="text-[11px] uppercase tracking-wider text-muted font-semibold">
          Comment for the AI
        </label>
        <textarea
          id="cockpit-comment"
          rows={3}
          value={comment}
          onChange={(e) => setComment(e.target.value)}
          placeholder="What the next AI step should follow. Save it here, or it posts when you approve or send the card back."
          className="input-field mt-1 text-sm"
        />
      </div>
    </div>
  )
}

function riskLabel(level) {
  const text = (level || 'low').toLowerCase()
  return `${text.charAt(0).toUpperCase()}${text.slice(1)} risk.`
}

function DeployDetail({ item }) {
  return (
    <div className="space-y-3 text-sm">
      <div
        className={`rounded-lg p-3 ${
          item.risk_level === 'high'
            ? 'bg-red-500/10'
            : item.risk_level === 'medium'
              ? 'bg-amber-500/15'
              : 'bg-green-500/10'
        }`}
      >
        <b>{riskLabel(item.risk_level)}</b>{' '}
        {item.action && item.action !== 'deploy'
          ? `DevOps is waiting for you to confirm ${item.action.replace('_', ' ')}.`
          : 'DevOps has finished the checks and is waiting for your go.'}
      </div>
      {item.open_ticket_keys?.length > 0 && (
        <p>
          <b>Open cards in this version:</b> {item.open_ticket_keys.join(', ')}
        </p>
      )}
      {item.extra_commit_count > 0 && (
        <p>
          {item.extra_commit_count === 1
            ? '1 commit is not linked to a card.'
            : `${item.extra_commit_count} commits are not linked to a card.`}
        </p>
      )}
      <p className="text-muted">
        Confirming sends <b>yes</b> to the DevOps thread, exactly as typing it in chat. Open the chat to read the full risk report first.
      </p>
    </div>
  )
}

function CommandProgress({ prompt, run }) {
  const endRef = useRef(null)
  const lines = deployProgressLines(run?.messages)
  useEffect(() => {
    endRef.current?.scrollIntoView({ block: 'end' })
  }, [lines.length, run?.phase])

  const working = run?.phase === 'working'
  return (
    <div className="space-y-3" aria-live="polite">
      {lines.length > 0 && (
        <ol className="space-y-2">
          {lines.map((line) => (
            <li key={line.id} className="rounded-lg bg-surface px-3 py-2">
              <div className="markdown-body cockpit-md text-sm max-w-none">
                <ReactMarkdown
                  remarkPlugins={[remarkGfm]}
                  components={{
                    a: ({ href, children }) => (
                      <a href={href} target="_blank" rel="noreferrer" className="text-accent hover:underline">
                        {children}
                      </a>
                    ),
                  }}
                >
                  {line.text}
                </ReactMarkdown>
              </div>
            </li>
          ))}
        </ol>
      )}
      {working && (
        <div className="space-y-1">
          <p className="text-sm text-muted flex items-center gap-2">
            <span className="inline-block h-2 w-2 rounded-full bg-accent animate-pulse" aria-hidden="true" />
            {lines.length === 0 ? `Sending “${prompt}” to DevOps…` : 'DevOps is working…'}
          </p>
          <p className="text-xs text-muted">Closing this panel leaves DevOps running.</p>
        </div>
      )}
      {run?.phase === 'error' && <p className="text-sm text-red-500">{run.error || 'Could not reach DevOps'}</p>}
      {run?.phase === 'done' && <p className="text-sm text-muted">Finished.</p>}
      <div ref={endRef} />
    </div>
  )
}

export default function CockpitLayout({
  user,
  onNavigate,
  onSwitchView,
  onOpenSettings,
  onOpenChat,
  onDiscussTicket,
  onLogout,
}) {
  const cacheUserId =
    cockpitCacheUserId(user) ||
    cockpitCacheUserId(currentAuthIdentity()) ||
    (isDevMode() && user?.email === 'signed-in' ? 'dev@bigas.local' : '')
  const cacheUserIdRef = useRef(cacheUserId)
  cacheUserIdRef.current = cacheUserId
  const seenUserId = useRef(cacheUserId)
  const [sessionUserId, setSessionUserId] = useState(cacheUserId)
  const [boot] = useState(() => {
    if (!cacheUserId) return null
    const cached = readCockpitCache(Date.now(), cacheUserId)
    if (!cached || cached.userId !== cacheUserId) return null
    return cached
  })
  const [data, setData] = useState(boot?.data ?? null)
  const [error, setError] = useState('')
  const [tab, setTab] = useState('week')
  const [now, setNow] = useState(Date.now())
  const [busyIds, setBusyIds] = useState(() => new Set())
  const [drawer, setDrawer] = useState(null)
  const [comment, setComment] = useState('')
  const [commentReload, setCommentReload] = useState(0)
  const [savingComment, setSavingComment] = useState(false)
  const [toast, setToast] = useState(null)
  const [projectFilter, setProjectFilter] = useState('')
  const [showStuck, setShowStuck] = useState(false)
  const [money, setMoney] = useState(boot?.money ?? null)
  const [moneyError, setMoneyError] = useState('')
  const [marketing, setMarketing] = useState(boot?.marketing ?? null)
  const [cockpitRefreshing, setCockpitRefreshing] = useState(true)
  const [moneyRefreshing, setMoneyRefreshing] = useState(true)
  const fullReady = useRef(Boolean(boot?.data) && !boot?.data?.partial)
  const toastTimer = useRef(null)
  const commandRunToken = useRef(0)
  const commandRun = useRef(null)
  const commandPollErrors = useRef(0)
  // True only after a prepare command this drawer started flips to done.
  // Opening an already-finished command must not replace the log with Deploy.
  const promotePrepareOnFinish = useRef(false)
  const didRehydrate = useRef(false)
  const dataRef = useRef(boot?.data ?? null)
  const moneyRef = useRef(money)
  const marketingRef = useRef(marketing)
  const [pollTrack, setPollTrack] = useState({ threadId: '', phase: '', since: '', token: 0 })
  // Ship key with an in-memory progress tracker (survives closing the drawer).
  const [trackedShipKey, setTrackedShipKey] = useState('')
  useEffect(() => () => clearTimeout(toastTimer.current), [])
  dataRef.current = data
  moneyRef.current = money
  marketingRef.current = marketing
  if (cacheUserId !== sessionUserId) {
    setSessionUserId(cacheUserId)
    const cached = cacheUserId ? readCockpitCache(Date.now(), cacheUserId) : null
    const ok = cached && cached.userId === cacheUserId ? cached : null
    moneyRef.current = ok?.money ?? null
    marketingRef.current = ok?.marketing ?? null
    dataRef.current = ok?.data ?? null
    fullReady.current = Boolean(ok?.data) && !ok?.data?.partial
    setData(ok?.data ?? null)
    setMoney(ok?.money ?? null)
    setMarketing(ok?.marketing ?? null)
    setError('')
  }

  const persistSnapshot = useCallback((next = {}) => {
    const userId = cacheUserIdRef.current
    if (!userId) return
    writeCockpitCache({
      userId,
      data: next.data,
      // Merge the latest money/marketing so a fast spend fetch is not lost when
      // the board snapshot lands a moment later (or the other way around).
      // Null means that fetch has not finished; leave the stored value alone.
      money: next.money !== undefined ? next.money : moneyRef.current ?? undefined,
      marketing: next.marketing !== undefined ? next.marketing : marketingRef.current ?? undefined,
    })
  }, [])

  const loadShell = useCallback(async () => {
    try {
      const res = await fetchCockpit('shell')
      const prev = dataRef.current
      if (prev && !prev.partial) return
      const merged = mergeCockpitShipData(prev, res)
      dataRef.current = merged
      setData(merged)
    } catch (err) {
      if (!fullReady.current) setError(err.message || 'Could not load the cockpit')
    }
  }, [])

  const load = useCallback(async ({ refreshGoals = false, quiet = false } = {}) => {
    if (!quiet) setCockpitRefreshing(true)
    try {
      const res = await fetchCockpit('needs', { refreshGoals })
      const next = { ...res, partial: false }
      const merged = mergeCockpitShipData(dataRef.current, next)
      fullReady.current = true
      dataRef.current = merged
      setData(merged)
      setError('')
      persistSnapshot({ data: merged })
    } catch (err) {
      // Quiet polls keep the last good view. Initial load and explicit refresh
      // must show the failure even when a cached snapshot is on screen.
      if (!quiet || !fullReady.current) setError(err.message || 'Could not load the cockpit')
    } finally {
      if (!quiet) setCockpitRefreshing(false)
      setNow(Date.now())
    }
  }, [persistSnapshot])

  const loadFreshness = useCallback(async ({ quiet = false } = {}) => {
    try {
      const res = await fetchCockpitFreshness()
      const merged = mergeCockpitFreshness(dataRef.current, res)
      if (!merged) return
      dataRef.current = merged
      setData(merged)
      if (fullReady.current && !merged.partial) persistSnapshot({ data: merged })
    } catch (err) {
      if (!quiet && !fullReady.current) {
        // Board may still load; Next deploy stays on cache until a later poll.
        console.warn('Cockpit freshness failed', err)
      }
    }
  }, [persistSnapshot])

  const loadMoney = useCallback(async (refresh = false) => {
    setMoneyError('')
    setMoneyRefreshing(true)
    const moneyTask = fetchCockpitMoney({ refresh })
      .then((res) => {
        moneyRef.current = res
        setMoney(res)
        persistSnapshot({ money: res })
        return res
      })
      .catch((err) => setMoneyError(err.message || 'Could not load the numbers'))
    const marketingTask = fetchCockpitMarketing()
      .then((res) => {
        marketingRef.current = res
        setMarketing(res)
        persistSnapshot({ marketing: res })
        return res
      })
      .catch(() => {
        marketingRef.current = null
        setMarketing(null)
      })
    const tasks = [moneyTask, marketingTask]
    if (refresh) {
      tasks.push(load({ refreshGoals: true }))
      tasks.push(loadFreshness({ quiet: true }))
    }
    await Promise.allSettled(tasks)
    setMoneyRefreshing(false)
  }, [load, loadFreshness, persistSnapshot])

  useEffect(() => {
    loadMoney()
  }, [loadMoney])

  useEffect(() => {
    loadShell()
    load()
    loadFreshness()
    const id = setInterval(() => {
      if (document.visibilityState === 'visible') {
        load({ quiet: true })
        loadFreshness({ quiet: true })
      }
    }, POLL_MS)
    return () => clearInterval(id)
  }, [load, loadFreshness, loadShell])

  useEffect(() => {
    if (cacheUserId) clearOtherCockpitCaches(cacheUserId)
    if (seenUserId.current === cacheUserId) return
    seenUserId.current = cacheUserId
    loadShell()
    load()
    loadFreshness()
    loadMoney()
  }, [cacheUserId, load, loadFreshness, loadMoney, loadShell])

  const showToast = useCallback((message, action) => {
    setToast({ message, action })
    clearTimeout(toastTimer.current)
    toastTimer.current = setTimeout(() => setToast(null), 4000)
  }, [])
  const gateway = useGateway(showToast)

  const saveComment = useCallback(
    async (item) => {
      const body = comment.trim()
      if (!body || savingComment) return
      setSavingComment(true)
      try {
        await addTicketComment(item.ticket.ticket_id, body)
        setComment('')
        setCommentReload((n) => n + 1)
        showToast(`Comment saved on ${item.ticket.key}`)
      } catch (err) {
        showToast(err.message || 'Could not save the comment')
      } finally {
        setSavingComment(false)
      }
    },
    [comment, savingComment, showToast],
  )

  const setBusy = (id, on) =>
    setBusyIds((prev) => {
      const next = new Set(prev)
      if (on) next.add(id)
      else next.delete(id)
      return next
    })

  const dropNeed = (id) =>
    setData((prev) => {
      if (!prev) return prev
      const nextNeeds = prev.needs.filter((n) => n.id !== id)
      const nextSignoff = (prev.signoff || []).filter((n) => n.id !== id)
      const next = {
        ...prev,
        needs: nextNeeds,
        signoff: nextSignoff,
        counts: { ...prev.counts, needs: nextNeeds.length, signoff: nextSignoff.length },
      }
      dataRef.current = next
      return next
    })



  const closeDrawer = useCallback(() => {
    // Closing the panel leaves DevOps running — keep tracking a working run.
    if (commandRun.current?.phase === 'working' || commandRun.current?.phase === 'confirm') {
      setDrawer(null)
      setComment('')
      return
    }
    commandRunToken.current += 1
    commandRun.current = null
    setTrackedShipKey('')
    setPollTrack({ threadId: '', phase: '', since: '', token: 0 })
    setDrawer(null)
    setComment('')
  }, [])

  const [showSignoff, setShowSignoff] = useState(false)
  const closeAllSignoff = useCallback(
    async (items) => {
      setBusy('signoff:all', true)
      try {
        const res = await signOffTickets(items.map((i) => i.ticket.ticket_id))
        const closed = res.closed?.length || 0
        const skipped = res.skipped?.length || 0
        const closedIds = new Set(Array.isArray(res.closed) ? res.closed : [])
        setData((prev) => {
          if (!prev) return prev
          const nextSignoff = (prev.signoff || []).filter((item) => {
            const ticket = item.ticket || {}
            return !closedIds.has(ticket.key) && !closedIds.has(ticket.ticket_id)
          })
          const next = {
            ...prev,
            signoff: nextSignoff,
            counts: { ...prev.counts, signoff: nextSignoff.length },
          }
          dataRef.current = next
          return next
        })
        closeDrawer()
        showToast(
          `Marked ${closed} card${closed === 1 ? '' : 's'} done${skipped ? ` · ${skipped} skipped (moved elsewhere)` : ''}`,
        )
        setTimeout(load, 500)
      } catch (err) {
        showToast(err.message || 'Could not mark the cards done')
      } finally {
        setBusy('signoff:all', false)
      }
    },
    [closeDrawer, load, showToast],
  )

  const moveTicket = useCallback(
    async (item, status, { note = '', message }) => {
      setBusy(item.id, true)
      try {
        if (note.trim()) await addTicketComment(item.ticket.ticket_id, note.trim())
        await updateTicket(item.ticket.ticket_id, { status })
        dropNeed(item.id)
        showToast(message || `${item.ticket.key} → ${status}`)
        closeDrawer()
        setTimeout(load, 500)
      } catch (err) {
        showToast(err.message || 'Could not move the card')
      } finally {
        setBusy(item.id, false)
      }
    },
    [closeDrawer, load, showToast],
  )

  const answerDeploy = useCallback(
    async (item, answer) => {
      setBusy(item.id, true)
      try {
        const project = String(item.project_key || '').trim()
        const message = project ? `${answer} ${project}` : answer
        await sendMessage(item.thread_id, message, `cockpit-${Date.now()}`)
        dropNeed(item.id)
        closeDrawer()
        showToast(answer === 'yes' ? `Deploying ${item.title}` : `Stopped ${item.title}`, {
          label: 'Open chat',
          run: () => onOpenChat('devops'),
        })
        setTimeout(load, 1500)
      } catch (err) {
        showToast(err.message || 'Could not reach DevOps')
      } finally {
        setBusy(item.id, false)
      }
    },
    [closeDrawer, load, onOpenChat, showToast],
  )

  const runAgentPrompt = useCallback(
    async (busyId, agentId, prompt, label) => {
      setBusy(busyId, true)
      try {
        await sendToAgent(agentId, prompt)
        closeDrawer()
        showToast(label, { label: 'Open chat', run: () => onOpenChat(agentId) })
        setTimeout(load, 1500)
      } catch (err) {
        showToast(err.message || 'Could not send to the agent')
      } finally {
        setBusy(busyId, false)
      }
    },
    [closeDrawer, load, onOpenChat, showToast],
  )

  const publishCommandRun = useCallback((next) => {
    commandRun.current = next
    setPollTrack({
      threadId: next?.threadId || '',
      phase: next?.phase || '',
      since: next?.since || '',
      token: next?.token || 0,
    })
    const key = String(next?.projectKey || '').trim().toUpperCase()
    const active = next && (next.phase === 'working' || next.phase === 'confirm')
    setTrackedShipKey(active && key ? key : '')
    setDrawer((current) => (current?.type === 'command' ? { ...current, run: next } : current))
  }, [])

  const reportCommandPollError = useCallback(
    (err) => {
      if (commandRunToken.current !== commandRun.current?.token) return
      commandPollErrors.current += 1
      if (commandPollErrors.current < COMMAND_POLL_ERROR_LIMIT) return
      publishCommandRun(
        applyDeployUpdate(commandRun.current, [], {
          pendingSend: Boolean(commandRun.current?.pendingSend),
          error: err?.message || 'Could not reach DevOps',
        }),
      )
    },
    [publishCommandRun],
  )

  const openCommandProgress = useCallback(
    async (row, { open = true } = {}) => {
      if (!row) return
      const pipeline = pipelineForProject(data?.working, row.key)
      const current = commandRun.current
      // Server rows stay idle until the poll lands. The in-flight run still
      // has the thread, so Show progress can reopen the drawer.
      const trackedThreadId = isTrackedShipRun(current, row.key) ? current?.threadId : ''
      const threadId = String(row.thread_id || pipeline?.thread_id || trackedThreadId || '').trim()
      if (!threadId) {
        onOpenChat?.('devops')
        return
      }
      const sameShip = canReuseShipProgressRun(current, row.key, threadId)
      const cmd =
        commandForShipRow(row) ||
        ({
          label: row.detail || 'Deploy',
          prompt: (sameShip ? current?.prompt : '') || '',
        })
      if (!sameShip) promotePrepareOnFinish.current = false
      if (sameShip) {
        if (open) setDrawer({ type: 'command', row, cmd, run: current })
        return
      }
      // Pipeline or row start time, and only this ship's cursor. With no
      // start time, omit since so the fetch includes the whole deploy.
      const since = pipeline?.since || row?.since || ''
      const token = commandRunToken.current + 1
      commandRunToken.current = token
      commandPollErrors.current = 0
      const projectKey = String(row.key || '').trim().toUpperCase()
      const base = emptyDeployRun({
        threadId,
        since,
        prompt: cmd.prompt || '',
        command: cmd.prompt || '',
        projectKey,
        token,
        deployPoll: true,
      })
      publishCommandRun(base)
      if (open) setDrawer({ type: 'command', row, cmd, run: base })
      try {
        const res = await fetchMessages(threadId, { since })
        if (commandRunToken.current !== token) return
        const incoming = res.messages || []
        const deployPoll =
          res.deploy_poll_active !== undefined ? Boolean(res.deploy_poll_active) : true
        const next = applyDeployUpdate(
          { ...commandRun.current, threadId, projectKey },
          incoming,
          { pendingSend: false, deployPoll },
        )
        commandPollErrors.current = 0
        // A finished first snapshot is a log. A still-running one can promote
        // when it later reaches done. The synthetic working phase before this
        // fetch must not count as that finish.
        const live = next.phase === 'working' || next.phase === 'confirm'
        if (!live) promotePrepareOnFinish.current = false
        publishCommandRun({ ...next, trackFinish: live })
        if (next.phase === 'done' || next.phase === 'confirm') setTimeout(load, 500)
      } catch (err) {
        if (commandRunToken.current !== token) return
        // Drawer is open and still empty: say DevOps could not be reached.
        // Once lines are on screen, or the drawer is closed, keep polling and
        // surface the error only after repeated failures.
        const hasLines = (commandRun.current?.messages || []).length > 0
        if (open && !hasLines) {
          publishCommandRun(
            applyDeployUpdate(commandRun.current, [], {
              pendingSend: false,
              error: err?.message || 'Could not reach DevOps',
            }),
          )
          return
        }
        reportCommandPollError(err)
      }
    },
    [data?.working, load, onOpenChat, publishCommandRun, reportCommandPollError],
  )

  const openPipelineProgress = useCallback(
    (item) => {
      if (!item || item.type !== 'pipeline') {
        onOpenChat?.('devops')
        return
      }
      const row =
        (data?.ship || []).find(
          (shipRow) =>
            String(shipRow.key || '').toUpperCase() === String(item.project_key || '').toUpperCase(),
        ) || {
          key: item.project_key,
          name: item.project_key,
          thread_id: item.thread_id,
          detail: item.stage,
          commands: [{ label: 'Deploy', prompt: '' }],
        }
      return openCommandProgress(
        { ...row, thread_id: item.thread_id || row.thread_id },
        { open: true },
      )
    },
    [data?.ship, onOpenChat, openCommandProgress],
  )

  const beginCommand = useCallback(
    async (row, cmd, text) => {
      const prompt = (text || cmd?.prompt || '').trim()
      if (!prompt) return
      promotePrepareOnFinish.current = false
      const projectKey = String(row?.key || '').trim().toUpperCase()
      const token = commandRunToken.current + 1
      commandRunToken.current = token
      commandPollErrors.current = 0
      const previous = commandRun.current
      // Prefer this ship's row or pipeline thread. Reuse the in-flight thread
      // only when continuing the same ship (e.g. yes/no). Prompt, messages, and
      // since stay scoped the same way so another card cannot inherit them.
      const sameShip =
        Boolean(previous) &&
        String(previous.projectKey || '')
          .trim()
          .toUpperCase() === projectKey
      const since =
        (sameShip && previous.since) || new Date(Date.now() - 5000).toISOString()
      const pipeline = pipelineForProject(data?.working, projectKey)
      const base = {
        phase: 'working',
        pendingSend: true,
        threadId: String(
          row?.thread_id ||
            pipeline?.thread_id ||
            (sameShip ? previous?.threadId : '') ||
            '',
        ).trim(),
        since,
        prompt: (sameShip && previous.prompt) || prompt,
        command: prompt,
        trackFinish: true,
        projectKey,
        messages: sameShip ? previous.messages || [] : [],
        error: '',
        deployPoll: false,
        token,
      }
      publishCommandRun(base)
      setBusy(`ship:${row.key}`, true)
      try {
        let threadId = base.threadId
        if (!threadId) {
          threadId = await openAgentThread('devops')
          if (commandRunToken.current !== token) return
          publishCommandRun({ ...commandRun.current, threadId, projectKey })
        }
        const res = await sendMessage(threadId, prompt, `cockpit-${Date.now()}`)
        if (commandRunToken.current !== token) return
        const incoming = Array.isArray(res.messages) ? res.messages : res.message ? [res.message] : []
        const deployPoll = Boolean(res.deploy_poll_active) || res.status === 'in_progress'
        const updated = applyDeployUpdate(
          { ...commandRun.current, threadId, projectKey },
          incoming,
          { pendingSend: false, deployPoll },
        )
        if (updated.phase === 'done' && isPrepareDeployCommand(updated.command || prompt)) {
          promotePrepareOnFinish.current = true
        }
        publishCommandRun(updated)
        setTimeout(load, 500)
      } catch (err) {
        if (commandRunToken.current !== token) return
        publishCommandRun(
          applyDeployUpdate(commandRun.current, [], {
            pendingSend: false,
            error: err.message || 'Could not reach DevOps',
          }),
        )
      } finally {
        setBusy(`ship:${row.key}`, false)
      }
    },
    [data?.working, load, publishCommandRun],
  )

  useEffect(() => {
    if (!data || data.partial || didRehydrate.current) return
    const running = (data.ship || []).filter((row) => row.state === 'running' && row.thread_id)
    if (!running.length) return
    const current = commandRun.current
    if (
      current?.phase === 'working' &&
      running.some((row) => row.thread_id === current.threadId)
    ) {
      didRehydrate.current = true
      return
    }
    didRehydrate.current = true
    openCommandProgress(running[0], { open: false })
  }, [data, openCommandProgress])

  useEffect(() => {
    if (!pollTrack.threadId || pollTrack.phase !== 'working') return undefined
    let cancelled = false
    let lastPostcheck = 0
    const threadId = pollTrack.threadId
    const since = pollTrack.since

    async function tick() {
      try {
        const res = await fetchMessages(threadId, { since })
        if (cancelled) return
        let incoming = res.messages || []
        let deployPoll = res.deploy_poll_active !== undefined
          ? Boolean(res.deploy_poll_active)
          : Boolean(commandRun.current?.deployPoll)
        const nowMs = Date.now()
        if (deployPoll && nowMs - lastPostcheck > 8000) {
          lastPostcheck = nowMs
          const polled = await pollDeployPostcheck(threadId, since)
          if (cancelled) return
          if (polled.messages?.length) incoming = [...incoming, ...polled.messages]
          if (polled.status === 'complete' || polled.active === false) deployPoll = false
        }
        if (commandRunToken.current !== commandRun.current?.token) return
        commandPollErrors.current = 0
        const wasWorking = commandRun.current?.phase === 'working'
        const next = applyDeployUpdate(commandRun.current, incoming, {
          pendingSend: Boolean(commandRun.current?.pendingSend),
          deployPoll,
        })
        const previousMessages = commandRun.current?.messages || []
        const unchanged =
          commandRun.current?.phase === next.phase &&
          commandRun.current?.deployPoll === next.deployPoll &&
          previousMessages.length === next.messages.length &&
          previousMessages.every((message, index) => {
            const other = next.messages[index]
            return (
              message?.message_id === other?.message_id &&
              message?.content === other?.content &&
              (message?.metadata?.status || '') === (other?.metadata?.status || '')
            )
          })
        if (unchanged) return
        if (
          wasWorking &&
          next.phase === 'done' &&
          next.trackFinish &&
          isPrepareDeployCommand(next.command || next.prompt)
        ) {
          promotePrepareOnFinish.current = true
        }
        publishCommandRun(next)
        if (wasWorking && (next.phase === 'done' || next.phase === 'confirm')) setTimeout(load, 500)
      } catch (err) {
        if (cancelled) return
        reportCommandPollError(err)
      }
    }

    const first = setTimeout(tick, 600)
    const id = setInterval(tick, 2000)
    return () => {
      cancelled = true
      clearTimeout(first)
      clearInterval(id)
    }
  }, [pollTrack.threadId, pollTrack.phase, pollTrack.since, pollTrack.token, load, publishCommandRun, reportCommandPollError])

  // If a prepare this drawer started flipped to Finished before the yes-prompt
  // landed, promote that drawer to the deploy confirm once Needs you has it.
  // A status command, or opening an already-finished log, stays put.
  useEffect(() => {
    const pending = deployConfirmForFinishedPrepare({
      armed: promotePrepareOnFinish.current,
      drawer,
      needs: data?.needs,
    })
    if (!pending) {
      if (
        drawer?.type === 'command' &&
        drawer?.run?.phase === 'done' &&
        !isPrepareDeployCommand(shipCommandText(drawer))
      ) {
        promotePrepareOnFinish.current = false
      }
      return
    }
    promotePrepareOnFinish.current = false
    commandRunToken.current += 1
    commandRun.current = null
    setTrackedShipKey('')
    setPollTrack({ threadId: '', phase: '', since: '', token: 0 })
    setDrawer({ type: 'deploy', item: pending })
  }, [data?.needs, drawer])

  const openNeed = (item) => {
    if (item.type === 'heartbeat') {
      setDrawer({ type: 'heartbeat', item })
      return
    }
    setComment('')
    setDrawer({ type: item.type === 'ticket' ? 'ticket' : 'deploy', item })
  }
  const primaryNeed = (item) => {
    if (item.type === 'heartbeat' || item.type === 'deploy_confirm') return openNeed(item)
    return moveTicket(item, item.approve_status, {
      message: `${item.ticket.key} → ${item.approve_status.replace(' (AI)', '')}`,
    })
  }
  const sendBackNeed = (item) => {
    if (item.type !== 'ticket') return
    setComment('')
    setDrawer({ type: 'ticket', item, focusSendBack: true })
  }

  const copyCursor = async (ticket) => {
    if (typeof navigator === 'undefined' || !navigator.clipboard || typeof navigator.clipboard.writeText !== 'function') {
      showToast('Could not copy. Your browser blocked the clipboard.')
      return
    }
    try {
      await navigator.clipboard.writeText(cursorPrompt(ticket))
      showToast('Cursor prompt copied. Paste it into Cursor.')
    } catch {
      showToast('Could not copy. Your browser blocked the clipboard.')
    }
  }

  const inProject = (project) => !projectFilter || project === projectFilter
  const needsReady = Boolean(data) && !data.partial && Array.isArray(data.needs)
  const needs = needsReady ? data.needs.filter((i) => inProject(projectOf(i))) : []
  const signoff = needsReady ? (data.signoff || []).filter((i) => inProject(projectOf(i))) : []
  const working = (data?.working || []).filter((i) => inProject(projectOf(i)))
  const stuck = (data?.stuck || []).filter((i) => inProject(projectOf(i)))
  const ship = (data?.ship || []).filter((row) => inProject((row.key || '').toUpperCase()))
  const needGroups = needsReady ? groupNeedsByProject(needs, ship) : []
  const counts = {
    needs: needsReady ? needs.length + gateway.approvals.length : null,
    working: data ? working.length : null,
  }
  const projectCounts = (() => {
    const out = {}
    for (const item of [...(data?.needs || []), ...(data?.signoff || []), ...(data?.working || []), ...(data?.stuck || [])]) {
      const p = projectOf(item)
      if (p) out[p] = (out[p] || 0) + 1
    }
    for (const row of data?.ship || []) {
      const p = (row.key || '').toUpperCase()
      if (p && !(p in out)) out[p] = 0
    }
    return Object.entries(out).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
  })()

  const openTicket = (item) => {
    setComment('')
    setDrawer({ type: 'working', item })
  }

  const retryStuck = async (item) => {
    const status = item.ticket.status
    const column = String(status || 'its column').replace(' (AI)', '')
    setBusy(item.id, true)
    let movedToTodo = false
    try {
      await updateTicket(item.ticket.ticket_id, { status: 'To Do' })
      movedToTodo = true
      await updateTicket(item.ticket.ticket_id, { status })
      showToast(`${item.ticket.key} restarted in ${item.stage.toLowerCase()}`)
      setTimeout(load, 500)
    } catch (err) {
      if (!movedToTodo) {
        showToast(err.message || 'Could not restart the card')
      } else {
        try {
          await updateTicket(item.ticket.ticket_id, { status })
          showToast(`${item.ticket.key} restarted in ${item.stage.toLowerCase()}`)
          setTimeout(load, 500)
        } catch {
          showToast(`${item.ticket.key} stayed in To Do. Move it back to ${column}.`)
        }
      }
    } finally {
      setBusy(item.id, false)
    }
  }
  const firstName = (user?.displayName || user?.email || '').split(/[ @]/)[0]

  let drawerTitle = ''
  let drawerBody = null
  let drawerFooter = null
  let drawerBack = null
  if (drawer?.type === 'heartbeat') {
    drawerTitle = drawer.item?.title || 'Heartbeat'
    drawerBody = (
      <div className="space-y-2 text-sm">
        <p>{drawer.item?.message}</p>
        {drawer.item?.interval_label ? (
          <p className="text-muted text-xs">Expected cadence: {drawer.item.interval_label}</p>
        ) : null}
      </div>
    )
  } else if (drawer?.type === 'ticket') {
    const { item } = drawer
    const busy = busyIds.has(item.id)
    drawerTitle = (
      <span>
        <span className="font-mono text-xs text-muted mr-2">{item.ticket.key}</span>
        {item.ticket.title}
      </span>
    )
    drawerBody = (
      <TicketDetail item={item} comment={comment} setComment={setComment} reloadKey={commentReload} />
    )
    drawerFooter = (
      <>
        <button type="button" onClick={() => copyCursor(item.ticket)} className="btn-secondary text-sm px-3">
          Copy Cursor prompt
        </button>
        <button
          type="button"
          onClick={() => onSwitchView('board', `/board?ticket=${encodeURIComponent(item.ticket.key)}`)}
          className="btn-ghost text-sm px-3"
        >
          Board
        </button>
        <button type="button" onClick={() => onDiscussTicket?.(item.ticket)} className="btn-ghost text-sm px-3 hidden sm:inline-flex">
          Discuss
        </button>
        <span className="flex-1" />
        {comment.trim() && (
          <button
            type="button"
            disabled={busy || savingComment}
            onClick={() => saveComment(item)}
            className="btn-secondary text-sm px-3"
          >
            {savingComment ? 'Saving…' : 'Save comment'}
          </button>
        )}
        <button
          type="button"
          disabled={busy || savingComment}
          onClick={() =>
            moveTicket(item, item.send_back_status, {
              note: comment,
              message: `${item.ticket.key} sent back to ${item.send_back_status.replace(' (AI)', '')}`,
            })
          }
          className={`${drawer.focusSendBack ? 'btn-accent' : 'btn-secondary'} text-sm px-3`}
        >
          Send back
        </button>
        {!drawer.focusSendBack && (
          <button
            type="button"
            disabled={busy || savingComment}
            onClick={() =>
              moveTicket(item, item.approve_status, {
                note: comment,
                message: `${item.ticket.key} → ${item.approve_status.replace(' (AI)', '')}`,
              })
            }
            className="btn-accent text-sm px-3"
          >
            {item.kind === 'final' ? 'Mark done' : `Approve → ${item.approve_status.replace(' (AI)', '')}`}
          </button>
        )}
      </>
    )
  } else if (drawer?.type === 'deploy') {
    const { item } = drawer
    const busy = busyIds.has(item.id)
    drawerTitle = `${item.label} · ${item.project_key}${item.version ? ` ${item.version}` : ''}`
    drawerBody = <DeployDetail item={item} />
    drawerFooter = (
      <>
        <button type="button" onClick={() => onOpenChat('devops')} className="btn-secondary text-sm px-3">
          Open DevOps chat
        </button>
        <span className="flex-1" />
        <button type="button" disabled={busy} onClick={() => answerDeploy(item, 'no')} className="btn-secondary text-sm px-3">
          Stop
        </button>
        <button type="button" disabled={busy} onClick={() => answerDeploy(item, 'yes')} className="btn-accent text-sm px-3">
          {item.action && item.action !== 'deploy' ? 'Confirm' : 'Deploy'}
        </button>
      </>
    )
  } else if (drawer?.type === 'working') {
    const { item } = drawer
    const busy = busyIds.has(item.id)
    drawerTitle = (
      <span>
        <ProjectTag project={projectOf(item)} label={item.ticket.key} />
        {item.ticket.title}
      </span>
    )
    drawerBody = (
      <div className="space-y-3">
        <p className={`text-sm rounded-lg p-3 ${item.stuck ? 'bg-amber-500/15' : 'bg-green-500/10'}`}>
          {item.stuck
            ? `Stuck in ${item.stage.toLowerCase()} for ${timeAgo(item.since, now)}. The AI step most likely stopped. Retry moves the card to To Do and back, which starts it again.`
            : `The AI is ${item.stage.toLowerCase()} this card. It moves to Needs you when there is something to approve.`}
        </p>
        <TicketDetail item={item} comment={comment} setComment={setComment} reloadKey={commentReload} />
      </div>
    )
    drawerFooter = (
      <>
        <button type="button" onClick={() => copyCursor(item.ticket)} className="btn-secondary text-sm px-3">
          Copy Cursor prompt
        </button>
        <button
          type="button"
          onClick={() => onSwitchView('board', `/board?ticket=${encodeURIComponent(item.ticket.key)}`)}
          className="btn-ghost text-sm px-3"
        >
          Board
        </button>
        <span className="flex-1" />
        {comment.trim() && (
          <button
            type="button"
            disabled={busy || savingComment}
            onClick={() => saveComment(item)}
            className="btn-secondary text-sm px-3"
          >
            {savingComment ? 'Saving…' : 'Save comment'}
          </button>
        )}
        {item.stuck && (
          <button
            type="button"
            disabled={busyIds.has(item.id)}
            onClick={() => {
              closeDrawer()
              retryStuck(item)
            }}
            className="btn-accent text-sm px-3"
          >
            Retry
          </button>
        )}
      </>
    )
  } else if (drawer?.type === 'go-live') {
    const { row } = drawer
    drawerTitle = `${row.release_mode === 'development' ? 'Go to production' : 'Release mode'} · ${row.name}`
    drawerBody = <GoLivePanel key={row.key} row={row} onChanged={load} showToast={showToast} />
    drawerFooter = null
  } else if (drawer?.type === 'signoff-all') {
    const items = drawer.items || signoff
    drawerTitle = `Mark ${items.length} shipped card${items.length === 1 ? '' : 's'} done`
    drawerBody = (
      <div className="space-y-3 text-sm">
        <p>
          These cards are merged and in production, waiting in <b>Final approval</b>. Marking them done moves them to
          the Done column. Nothing is deployed or reverted.
        </p>
        <p className="text-muted">
          One note goes to the Product thread for the whole batch, instead of one per card. Cards still count toward their
          release.
        </p>
        <p className="text-xs text-muted">
          {items
            .slice(0, 12)
            .map((i) => i.ticket.key)
            .join(', ')}
          {items.length > 12 ? ` and ${items.length - 12} more` : ''}
        </p>
      </div>
    )
    drawerFooter = (
      <>
        <span className="flex-1" />
        <button type="button" onClick={closeDrawer} className="btn-secondary text-sm px-3">
          Cancel
        </button>
        <button
          type="button"
          disabled={busyIds.has('signoff:all')}
          onClick={() => closeAllSignoff(items)}
          className="btn-accent text-sm px-3"
        >
          {busyIds.has('signoff:all') ? 'Marking…' : `Mark ${items.length} done`}
        </button>
      </>
    )
  } else if (drawer?.type === 'command') {
    const { row, cmd, run } = drawer
    const busyId = `ship:${row.key}`
    const running = Boolean(run)
    drawerTitle = `${cmd.label} · ${row.name}`
    drawerBody = running ? (
      <CommandProgress prompt={cmd.prompt} run={run} />
    ) : (
      <div className="space-y-3 text-sm">
        <p>
          Sends <code className="font-mono bg-surface px-1.5 py-0.5 rounded">{cmd.prompt}</code> to DevOps.
        </p>
        <p className="text-muted">
          {/teardown/i.test(cmd.prompt)
            ? 'DevOps asks you to confirm before it destroys the staging stack. The steps show here.'
            : /prepare deploy/i.test(cmd.prompt)
              ? 'DevOps reviews and autofixes the cut. The steps show here, and it asks before anything reaches production.'
              : 'The steps show here. DevOps asks before anything reaches production.'}
        </p>
      </div>
    )
    drawerFooter = running ? (
      <>
        <button type="button" onClick={() => onOpenChat('devops')} className="btn-ghost text-sm px-3">
          Open chat
        </button>
        <span className="flex-1" />
        {run.phase === 'confirm' ? (
          <>
            <button
              type="button"
              disabled={busyIds.has(busyId)}
              onClick={() => beginCommand(row, cmd, shipConfirmPrompt(row.key, false))}
              className="btn-secondary text-sm px-3"
            >
              Stop
            </button>
            <button
              type="button"
              disabled={busyIds.has(busyId)}
              onClick={() => beginCommand(row, cmd, shipConfirmPrompt(row.key, true))}
              className="btn-accent text-sm px-3"
            >
              {/teardown/i.test(cmd.prompt) ? 'Confirm' : 'Deploy'}
            </button>
          </>
        ) : run.phase === 'working' ? (
          <>
            <button type="button" onClick={closeDrawer} className="btn-secondary text-sm px-3">
              Close
            </button>
            <button type="button" disabled className="btn-accent text-sm px-3" aria-busy="true">
              Working…
            </button>
          </>
        ) : (
          <button type="button" onClick={closeDrawer} className="btn-secondary text-sm px-3">
            Close
          </button>
        )}
      </>
    ) : (
      <>
        <span className="flex-1" />
        <button type="button" onClick={closeDrawer} className="btn-secondary text-sm px-3">
          Cancel
        </button>
        <button
          type="button"
          disabled={busyIds.has(busyId)}
          onClick={() => beginCommand(row, cmd)}
          className="btn-accent text-sm px-3"
        >
          {cmd.label}
        </button>
      </>
    )
  } else if (drawer?.type === 'breakdown') {
    const titles = {
      shipped: 'Cards shipped, 7 days',
      releases: 'Releases, 7 days',
      agents: 'Agents, 7 days',
      ai: 'AI and cloud spend, 7 days',
    }
    const release =
      drawer.kind === 'releases' && (drawer.releaseName || drawer.release)
        ? (data?.week?.releases || []).find(
            (item) =>
              item &&
              typeof item === 'object' &&
              item.name === drawer.releaseName &&
              (item.project_key || '') === (drawer.releaseProject || ''),
          ) || drawer.release
        : null
    if (release) {
      drawerTitle = releaseLabel(release) || 'Release'
      drawerBack = () => setDrawer({ type: 'breakdown', kind: 'releases' })
    } else {
      drawerTitle = drawer.kind === 'company' ? `${drawer.company}, this month` : titles[drawer.kind] || 'Details'
    }
    drawerBody = (
      <WeekBreakdown
        kind={drawer.kind}
        companyLabel={drawer.company}
        week={data?.week}
        money={money}
        release={release}
        gatewayAgents={gateway.data?.agents || []}
        onOpenRelease={(item) =>
          setDrawer({
            type: 'breakdown',
            kind: 'releases',
            releaseName: item.name,
            releaseProject: item.project_key || '',
            release: item,
          })
        }
        onOpenCard={(card) => {
          if (!card?.key) return
          closeDrawer()
          onSwitchView('board', `/board?ticket=${encodeURIComponent(card.key)}`)
        }}
      />
    )
  }

  return (
    <div className="min-h-screen-safe bg-bg mobile-nav-offset">
      <header className="header-bar">
        <div className="flex items-center gap-3 px-4 lg:px-6 py-2.5">
          <img src="/bigas-logo.png" alt="" className="h-9 w-9 rounded-lg object-cover" />
          <div className="min-w-0 flex-1">
            <h1 className="font-bold leading-tight">Cockpit</h1>
            <p className="text-xs text-muted flex items-center gap-1.5 min-w-0">
              <span className="truncate min-w-0">
                {!data
                  ? 'Loading…'
                  : counts.needs == null
                    ? 'Loading what needs you…'
                    : `${counts.needs} waiting on you · ${counts.working} running`}
              </span>
              {data && cockpitRefreshing && <RefreshSpinner label="Updating cockpit" />}
            </p>
          </div>
          <button type="button" onClick={() => onSwitchView('board')} className="text-sm btn-secondary px-3 py-2 hidden lg:inline-flex">
            Board
          </button>
          <button type="button" onClick={() => onSwitchView('chat')} className="text-sm btn-secondary px-3 py-2 hidden lg:inline-flex">
            Chat
          </button>
          {featureEnabled('objectives') && (
            <button type="button" onClick={() => onSwitchView('objectives')} className="text-sm btn-ghost px-3 py-2 hidden lg:inline-flex">
              Objectives
            </button>
          )}
          <ThemeToggle />
          <SettingsButton onClick={onOpenSettings} />
          <button type="button" onClick={onLogout} className="hidden lg:inline-flex text-sm text-muted px-2 min-h-[44px] items-center">
            Log out
          </button>
        </div>
        <div className="lg:hidden flex gap-0.5 px-2 pb-2" role="tablist" aria-label="Cockpit sections">
          {TABS.map((t) => {
            const n = t.id === 'needs' ? counts.needs : t.id === 'working' ? counts.working : null
            return (
              <button
                key={t.id}
                type="button"
                role="tab"
                aria-selected={tab === t.id}
                onClick={() => setTab(t.id)}
                className={`flex-1 min-w-0 whitespace-nowrap rounded-lg text-[12px] min-[360px]:text-[13px] font-medium px-1 py-1.5 min-h-[36px] transition-all ${
                  tab === t.id ? 'bg-accent-muted text-accent' : 'text-muted'
                }`}
              >
                {t.label}
                {n ? <span className="ml-1 text-[11px] font-semibold">{n}</span> : null}
              </button>
            )
          })}
        </div>
      </header>

      <main className="px-3 lg:px-6 py-4 lg:py-6">
        <div className="hidden lg:flex items-baseline gap-3 mb-4">
          <h2 className="text-xl font-bold">
            {greeting()}
            {firstName ? `, ${firstName}` : ''}
          </h2>
          {data && (
            <span className="text-sm text-muted">
              {counts.needs == null
                ? 'Loading what needs you…'
                : counts.needs
                  ? `${counts.needs} things need you`
                  : 'Nothing waits on you'}
            </span>
          )}
        </div>
        {projectCounts.length > 1 && (
          <div className="flex gap-1.5 overflow-x-auto scrollbar-hide -mx-1 px-1 pb-3" role="group" aria-label="Filter by project">
            <button
              type="button"
              onClick={() => setProjectFilter('')}
              aria-pressed={!projectFilter}
              className={`flex-none text-xs rounded-full px-3 py-1 border transition-all ${
                !projectFilter ? 'bg-text text-bg border-text' : 'border-border text-muted hover:text-text'
              }`}
            >
              All
            </button>
            {projectCounts.map(([project, n]) => (
              <button
                key={project}
                type="button"
                onClick={() => setProjectFilter((current) => (current === project ? '' : project))}
                aria-pressed={projectFilter === project}
                className={`flex-none text-xs rounded-full px-3 py-1 border font-mono transition-all ${
                  projectFilter === project
                    ? `${projectColor(project)} border-transparent ring-2 ring-accent/30`
                    : 'border-border text-muted hover:text-text'
                }`}
              >
                {project}
                {n ? <span className="ml-1 opacity-70">{n}</span> : null}
              </button>
            ))}
          </div>
        )}
        {error && (
          <div className="card p-3 mb-4 text-sm text-red-600 flex items-center gap-3">
            {error}
            <button type="button" onClick={() => { loadShell(); load(); loadFreshness() }} className="btn-secondary text-xs px-3 py-1 min-h-[32px] ml-auto">
              Retry
            </button>
          </div>
        )}

        <div className="grid gap-4">
          {featureEnabled('objectives') && data?.goals?.length > 0 && (
            <>
              <CockpitGoalPaceChart goals={data.goals} />
              <GoalsStrip goals={data.goals} onSwitchView={onSwitchView} />
            </>
          )}
          <Section
            id="week"
            title="This week"
            mobileTab={tab}
            refreshing={cockpitRefreshing || moneyRefreshing}
            right={
              <button type="button" onClick={() => loadMoney(true)} className="btn-ghost text-xs px-2.5 py-1 min-h-[32px]">
                Refresh numbers
              </button>
            }
          >
            {!data?.week && !error && (
              <p className="text-sm text-muted py-4 text-center">Loading…</p>
            )}
            <WeekTiles
              week={data?.week}
              money={money}
              moneyError={moneyError}
              marketing={marketing}
              onOpen={(kind, company) => setDrawer({ type: 'breakdown', kind, company })}
              onOpenSocialPosts={() => (onNavigate ? onNavigate('/social-posts') : onSwitchView?.('social-posts'))}
              onOpenSpend={() => (onNavigate ? onNavigate('/cockpit/spend') : setDrawer({ type: 'breakdown', kind: 'ai' }))}
              onOpenAgents={() =>
                onNavigate ? onNavigate('/cockpit/agents') : setDrawer({ type: 'breakdown', kind: 'agents' })
              }
              onOpenShipped={() =>
                onNavigate ? onNavigate('/cockpit/shipped') : setDrawer({ type: 'breakdown', kind: 'shipped' })
              }
            />
          </Section>

          <Section
            id="working"
            title="AI working"
            count={counts.working}
            mobileTab={tab}
            refreshing={cockpitRefreshing}
          >
            {!data && !error && <p className="text-sm text-muted py-6 text-center">Loading…</p>}
            {data?.partial && working.length === 0 && (
              <p className="text-sm text-muted py-6 text-center">
                {cockpitRefreshing ? 'Updating…' : 'Loading…'}
              </p>
            )}
            {data && !data.partial && working.length === 0 && (
              <p className="text-sm text-muted py-6 text-center">Nothing running now. Approve a card to start some.</p>
            )}
            <ul>
              {working.map((item) => (
                <WorkingRow
                  key={item.id}
                  item={item}
                  now={now}
                  onOpenChat={onOpenChat}
                  onOpenTicket={openTicket}
                  onOpenPipeline={openPipelineProgress}
                  onRetry={retryStuck}
                  busy={busyIds.has(item.id)}
                />
              ))}
            </ul>
            {stuck.length > 0 && (
              <div className="mt-3 pt-3 border-t border-border">
                <div className="flex items-center gap-2">
                  <span className="h-2.5 w-2.5 rounded-full bg-amber-500" aria-hidden="true" />
                  <span className="text-sm">
                    <b>{stuck.length}</b> stuck: in an AI column for over a day
                  </span>
                  <button
                    type="button"
                    onClick={() => setShowStuck((v) => !v)}
                    aria-expanded={showStuck}
                    className="btn-ghost text-xs px-2.5 py-1 min-h-[32px] ml-auto"
                  >
                    {showStuck ? 'Hide' : 'Show'}
                  </button>
                </div>
                {showStuck && (
                  <ul className="mt-1">
                    {stuck.map((item) => (
                      <WorkingRow
                        key={item.id}
                        item={item}
                        now={now}
                        onOpenChat={onOpenChat}
                        onOpenTicket={openTicket}
                        onOpenPipeline={openPipelineProgress}
                        onRetry={retryStuck}
                        busy={busyIds.has(item.id)}
                      />
                    ))}
                  </ul>
                )}
              </div>
            )}
          </Section>

          <Section
            id="ship"
            title="Ship"
            mobileTab={tab}
            refreshing={cockpitRefreshing}
            right={<span className="text-xs text-muted hidden sm:inline">Versioned releases and staging rehearsals</span>}
          >
            {!data && !error && <p className="text-sm text-muted py-4">Loading…</p>}
            {data && ship.length === 0 && (
              <p className="text-sm text-muted py-4">No deploy targets configured. See the README section on DevOps.</p>
            )}
            <div className={CARD_GRID}>
              {ship.map((row) => (
                <ShipCard
                  key={row.key}
                  row={row}
                  steps={data?.ship_steps || []}
                  checkingPending={Boolean(data?.partial) || cockpitRefreshing}
                  onReleaseMode={(r) => setDrawer({ type: 'go-live', row: r })}
                  busy={busyIds.has(`ship:${row.key}`)}
                  localTracking={isTrackedShipRun(commandRun.current, row.key) || Boolean(trackedShipKey && trackedShipKey === String(row.key || '').toUpperCase())}
                  onOpenProgress={(r) => openCommandProgress(r, { open: true })}
                  onCommand={(r, cmd) => {
                    if (isTrackedShipRun(commandRun.current, r.key)) {
                      openCommandProgress(r, { open: true })
                      return
                    }
                    promotePrepareOnFinish.current = false
                    commandRunToken.current += 1
                    commandRun.current = null
                    setTrackedShipKey('')
                    setPollTrack({ threadId: '', phase: '', since: '', token: 0 })
                    setDrawer({ type: 'command', row: r, cmd })
                  }}
                  onReview={(r) => {
                    const pending = needs.find(
                      (n) => n.type === 'deploy_confirm' && n.project_key?.toUpperCase() === r.key?.toUpperCase(),
                    )
                    if (pending) openNeed(pending)
                    else onOpenChat('devops')
                  }}
                />
              ))}
            </div>
          </Section>

          <Section id="needs" title="Needs you" count={counts.needs} mobileTab={tab}>
            {needs.length > 0 && <p className="text-xs text-muted mb-2 lg:hidden">Swipe right to approve, left to send back.</p>}
            {!needsReady && !error && (
              <div className={CARD_GRID} aria-hidden="true">
                {[0, 1, 2].map((i) => (
                  <div key={i} className="border border-border rounded-xl p-3.5 bg-bg animate-pulse">
                    <div className="h-4 w-28 rounded bg-surface-muted" />
                    <div className="h-3 w-full rounded bg-surface-muted mt-3" />
                    <div className="h-3 w-2/3 rounded bg-surface-muted mt-2" />
                  </div>
                ))}
              </div>
            )}
            <GatewayApprovals gateway={gateway} className={needs.length ? 'mb-4' : ''} />
            {needsReady && needs.length === 0 && gateway.approvals.length === 0 && (
              <div className="py-8 text-center">
                <p className="font-semibold">You're clear</p>
                <p className="text-sm text-muted">Nothing waits on you. The AI keeps working in the background.</p>
              </div>
            )}
            {needsReady && needGroups.length > 0 && (
              <div className={CARD_GRID}>
                {needGroups.map((group) => (
                  <NeedProjectCard
                    key={group.key}
                    group={group}
                    now={now}
                    busyIds={busyIds}
                    onOpen={openNeed}
                    onPrimary={primaryNeed}
                    onSendBack={sendBackNeed}
                  />
                ))}
              </div>
            )}
            {signoff.length > 0 && (
              <div className="mt-3 pt-3 border-t border-border">
                <div className="flex items-center gap-2 flex-wrap">
                  <span aria-hidden="true" className="text-green-600 dark:text-green-400">✓</span>
                  <span className="text-sm">
                    <b>{signoff.length}</b> shipped card{signoff.length === 1 ? '' : 's'} waiting for sign-off
                  </span>
                  <div className="ml-auto flex gap-1.5">
                    <button
                      type="button"
                      onClick={() => setShowSignoff((v) => !v)}
                      aria-expanded={showSignoff}
                      className="btn-ghost text-xs px-2.5 py-1 min-h-[32px]"
                    >
                      {showSignoff ? 'Hide' : 'Show'}
                    </button>
                    <button
                      type="button"
                      onClick={() => setDrawer({ type: 'signoff-all', items: signoff })}
                      className="btn-secondary text-xs px-2.5 py-1 min-h-[32px]"
                    >
                      Mark all done
                    </button>
                  </div>
                </div>
                {showSignoff && (
                  <ul className="mt-1">
                    {signoff.map((item) => (
                      <NeedRow
                        key={item.id}
                        item={item}
                        now={now}
                        busy={busyIds.has(item.id)}
                        onOpen={openNeed}
                        onPrimary={primaryNeed}
                        onSendBack={sendBackNeed}
                      />
                    ))}
                  </ul>
                )}
              </div>
            )}
          </Section>

          <OutsideAgents gateway={gateway} Section={Section} Drawer={Drawer} mobileTab={tab} showToast={showToast} />

          <AuditLogPanel
            gatewayEnabled={gateway.enabled}
            agents={gateway.data?.agents || []}
            Section={Section}
            Drawer={Drawer}
            mobileTab={tab}
            showToast={showToast}
          />

          {gateway.enabled && (
            <AgentRunsPanel Section={Section} mobileTab={tab} agents={gateway.data?.agents || []} />
          )}

          <HeartbeatsPanel Section={Section} mobileTab={tab} showToast={showToast} />

          <Section id="weekly" title="Weekly" pane="week" mobileTab={tab}>
            <div className={CARD_GRID}>
              {WEEKLY_ACTIONS.map((action) => {
                const busyId = `week:${action.id}`
                return (
                  <div key={action.id} className="border border-border rounded-xl p-3.5 bg-bg flex flex-col">
                    <h3 className="font-semibold">{action.title}</h3>
                    <p className="text-xs text-muted mt-1 flex-1">{action.body}</p>
                    <div className="flex gap-1.5 mt-3">
                      <button
                        type="button"
                        disabled={busyIds.has(busyId)}
                        onClick={() =>
                          runAgentPrompt(busyId, action.agentId, action.prompt, `${action.title}: asked ${action.agentId === 'cfo' ? 'CFO' : 'Product'}`)
                        }
                        className="btn-accent text-xs px-3 py-1 min-h-[34px]"
                      >
                        {busyIds.has(busyId) ? 'Sending…' : action.button}
                      </button>
                      <button type="button" onClick={() => onOpenChat(action.agentId)} className="btn-ghost text-xs px-2.5 py-1 min-h-[34px]">
                        Last result
                      </button>
                    </div>
                  </div>
                )
              })}
            </div>
          </Section>
        </div>
      </main>

      <Drawer open={Boolean(drawer)} title={drawerTitle} onClose={closeDrawer} onBack={drawerBack} footer={drawerFooter}>
        {drawerBody}
      </Drawer>

      {toast && (
        <div
          role="status"
          className="fixed left-1/2 -translate-x-1/2 bottom-[76px] lg:bottom-6 z-[70] bg-primary text-primary-fg text-sm rounded-xl px-4 py-2.5 shadow-card flex items-center gap-3 max-w-[92vw]"
        >
          <span className="truncate">{toast.message}</span>
          {toast.action && (
            <button
              type="button"
              onClick={() => {
                toast.action.run()
                setToast(null)
              }}
              className="font-semibold text-bigas-blue flex-none"
            >
              {toast.action.label}
            </button>
          )}
        </div>
      )}
    </div>
  )
}
