import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import AgentSidebar, { UnreadDot } from './AgentSidebar'
import ActivityFeed from './ActivityFeed'
import { SettingsButton } from './AgentSettings'
import ThemeToggle from './ThemeToggle'
import {
  approveProposal,
  createThread,
  fetchAgents,
  fetchChatProjects,
  fetchChatAttachmentBlob,
  fetchProjectReleases,
  fetchFeed,
  fetchMessages,
  fetchThreads,
  pollDeployPostcheck,
  rejectProposal,
  sendMessage,
  transitionJiraIssue,
} from '../lib/api'
import { logout } from '../lib/auth'
import { featureEnabled } from '../lib/features'
import { buildXIntentUrl, isShareablePrMessage } from '../lib/chatShareX'
import { trackWeeklyActiveFounder } from '../lib/productAnalytics'

function humanizeChatContent(content) {
  const text = (content || '').trim()
  if (!text) return content || ''
  let blob = text
  if (!text.startsWith('{') && !text.startsWith('[')) {
    const idx = text.indexOf('{')
    if (idx === -1) return content
    blob = text.slice(idx).trim()
  }
  try {
    const parsed = JSON.parse(blob)
    if (parsed && typeof parsed === 'object') {
      for (const key of ['answer', 'text', 'message', 'summary', 'content', 'report']) {
        if (typeof parsed[key] === 'string' && parsed[key].trim()) return parsed[key].trim()
      }
      if (typeof parsed.error === 'string' && parsed.error.trim()) return parsed.error.trim()
    }
  } catch {
    /* keep original */
  }
  return content
}

function parseBigasJiraTransitionHref(href) {
  if (!href || !href.startsWith('bigas://action/jira_transition')) return null
  try {
    const url = new URL(href.replace('bigas://', 'https://bigas.local/'))
    const issue = url.searchParams.get('issue')
    return issue ? issue.trim() : null
  } catch {
    return null
  }
}

function linkChildText(children) {
  if (typeof children === 'string') return children
  if (Array.isArray(children)) return children.map((c) => (typeof c === 'string' ? c : '')).join('')
  return 'Move to next column'
}

function JiraTransitionButton({ issueKey, label }) {
  const [state, setState] = useState('idle')
  const [statusLabel, setStatusLabel] = useState('')

  async function handleClick(e) {
    e.preventDefault()
    if (state === 'loading' || state === 'success') return
    setState('loading')
    try {
      const result = await transitionJiraIssue(issueKey)
      if (result.error || result.success === false) {
        throw new Error(result.error || 'Failed to move issue')
      }
      setStatusLabel(result.new_status || '')
      setState('success')
    } catch (err) {
      setState('idle')
      alert(err.message || 'Failed to move issue')
    }
  }

  let text = label || 'Move to next column'
  if (state === 'loading') text = 'Moving…'
  if (state === 'success') text = statusLabel ? `Moved to ${statusLabel}` : 'Moved'

  return (
    <span className="inline-block mt-2">
      <button
        type="button"
        onClick={handleClick}
        disabled={state === 'loading' || state === 'success'}
        className="inline-flex items-center justify-center btn-primary rounded-full px-4 py-2 text-sm disabled:opacity-50 min-h-[44px] max-w-full break-words"
      >
        {text}
      </button>
    </span>
  )
}

const chatMarkdownComponents = {
  a({ href, children }) {
    const issueKey = parseBigasJiraTransitionHref(href)
    if (issueKey) {
      return <JiraTransitionButton issueKey={issueKey} label={linkChildText(children)} />
    }
    return (
      <a
        href={href}
        target="_blank"
        rel="noopener noreferrer"
        className="text-accent underline underline-offset-2 hover:opacity-70 break-all transition-opacity duration-150"
      >
        {children}
      </a>
    )
  },
}

const ChatMarkdown = memo(function ChatMarkdown({ content }) {
  return (
    <ReactMarkdown
      remarkPlugins={[[remarkGfm, { singleTilde: false }]]}
      components={chatMarkdownComponents}
    >
      {humanizeChatContent(content)}
    </ReactMarkdown>
  )
})

function ActionProposalCard({ message, onResolved }) {
  const [resolving, setResolving] = useState(false)
  const meta = message.metadata || {}
  const actions = meta.actions || []
  const draftActions = actions.filter((action) => action.kind === 'draft_reply')
  const otherActions = actions.filter((action) => action.kind !== 'draft_reply')
  const [drafts, setDrafts] = useState(() => {
    const initial = {}
    for (const action of draftActions) {
      initial[action.id] = (action.params && action.params.text) || ''
    }
    return initial
  })

  if (meta.type !== 'action_proposal' || meta.status !== 'pending') return null

  const proposalId = meta.proposal_id

  async function handleApprove(actionId, extra = {}) {
    if (resolving || !proposalId) return
    setResolving(true)
    try {
      await approveProposal(proposalId, message.message_id, actionId, extra)
      onResolved()
    } catch (err) {
      alert(err.message || 'Failed to approve action')
      setResolving(false)
      return
    }
    setResolving(false)
  }

  async function handleReject() {
    if (resolving || !proposalId) return
    setResolving(true)
    try {
      await rejectProposal(proposalId, message.message_id)
      onResolved()
    } catch (err) {
      alert(err.message || 'Failed to reject proposal')
      setResolving(false)
      return
    }
    setResolving(false)
  }

  return (
    <div className="mt-3 pt-3 border-t border-border space-y-3">
      {draftActions.map((action) => (
        <div key={action.id}>
          <p className="text-xs text-muted mb-2 font-medium">Suggested reply — edit before sending</p>
          <textarea
            value={drafts[action.id] ?? ''}
            onChange={(e) => setDrafts((prev) => ({ ...prev, [action.id]: e.target.value }))}
            disabled={resolving}
            rows={8}
            className="input-field text-sm resize-y min-h-[8rem] disabled:opacity-50"
          />
          <div className="mt-2 flex flex-col sm:flex-row sm:flex-wrap gap-2">
            <button
              type="button"
              disabled={resolving || !(drafts[action.id] || '').trim()}
              onClick={() => handleApprove(action.id, { text: drafts[action.id] })}
              className="btn-primary rounded-full px-4 py-2 text-sm disabled:opacity-50 w-full sm:w-auto text-center"
            >
              Send
            </button>
          </div>
        </div>
      ))}
      {draftActions.length > 0 && otherActions.length === 0 && (
        <div className="flex flex-col sm:flex-row sm:flex-wrap gap-2">
          <button
            type="button"
            disabled={resolving}
            onClick={handleReject}
            className="btn-secondary rounded-full px-4 py-2 text-sm disabled:opacity-50 w-full sm:w-auto text-center"
          >
            Reject
          </button>
        </div>
      )}
      {otherActions.length > 0 && (
        <>
          <p className="text-xs text-muted font-medium">Suggested actions</p>
          <div className="flex flex-col sm:flex-row sm:flex-wrap gap-2">
            {otherActions.map((action) => (
              <button
                key={action.id}
                type="button"
                disabled={resolving}
                onClick={() => handleApprove(action.id)}
                className="btn-primary rounded-full px-4 py-2 text-sm disabled:opacity-50 w-full sm:w-auto text-center"
              >
                {action.label}
              </button>
            ))}
            <button
              type="button"
              disabled={resolving}
              onClick={handleReject}
              className="btn-secondary rounded-full px-4 py-2 text-sm disabled:opacity-50 w-full sm:w-auto text-center"
            >
              Reject all
            </button>
          </div>
        </>
      )}
      {draftActions.length === 0 && otherActions.length === 0 && (
        <button
          type="button"
          disabled={resolving}
          onClick={handleReject}
          className="btn-secondary rounded-full px-4 py-2 text-sm disabled:opacity-50 w-full sm:w-auto text-center"
        >
          Reject all
        </button>
      )}
    </div>
  )
}

function EmailTriageBody({ message }) {
  const meta = message.metadata || {}
  const body = (meta.email_body || '').trim()
  if (!body) {
    return <ChatMarkdown content={message.content} />
  }
  return (
    <div className="text-sm sm:text-base break-words">
      <p className="font-medium">📬 Email triage — {meta.email_subject || 'Email'}</p>
      <p className="mt-2 text-muted">From: {meta.email_from}</p>
      <p className="text-muted">Subject: {meta.email_subject}</p>
      <pre className="mt-3 whitespace-pre-wrap font-sans text-sm sm:text-base">{body}</pre>
    </div>
  )
}

const CHAT_ATTACHMENT_ACCEPT =
  'image/png,image/jpeg,image/webp,image/gif,application/pdf,text/plain,text/markdown,text/csv,application/json,.md'
const MAX_CHAT_ATTACHMENTS = 5

function pendingFileKey(file) {
  return `${file.name}:${file.size}:${file.lastModified}`
}

function isImageAttachment(attachment) {
  return String(attachment?.content_type || attachment?.type || '').startsWith('image/')
}

function formatAttachmentSize(bytes) {
  const size = Number(bytes) || 0
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${Math.round(size / 1024)} KB`
  return `${(size / (1024 * 1024)).toFixed(1)} MB`
}

function LocalChatImagePreview({ file }) {
  const [url, setUrl] = useState('')
  useEffect(() => {
    if (!file?.type?.startsWith('image/')) return undefined
    const objectUrl = URL.createObjectURL(file)
    setUrl(objectUrl)
    return () => URL.revokeObjectURL(objectUrl)
  }, [file])
  if (!url) return null
  return (
    <img
      src={url}
      alt={file.name}
      className="mt-2 max-h-40 w-full object-contain rounded-lg bg-surface"
    />
  )
}

function ChatAttachmentDownload({ threadId, attachment }) {
  const [downloading, setDownloading] = useState(false)

  async function handleDownload() {
    if (!threadId || !attachment?.id || downloading) return
    setDownloading(true)
    try {
      const blob = await fetchChatAttachmentBlob(threadId, attachment.id)
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = attachment.filename || 'attachment'
      link.click()
      URL.revokeObjectURL(url)
    } catch {
      /* ignore download errors */
    } finally {
      setDownloading(false)
    }
  }

  return (
    <button
      type="button"
      onClick={handleDownload}
      disabled={downloading}
      className="mt-1 text-xs underline underline-offset-2 hover:opacity-70 disabled:opacity-50"
    >
      {downloading ? 'Downloading…' : 'Download'}
    </button>
  )
}

function ChatAttachmentPreview({ threadId, attachment }) {
  const [url, setUrl] = useState('')
  useEffect(() => {
    if (!threadId || !attachment?.id || !isImageAttachment(attachment)) return undefined
    let objectUrl = ''
    let cancelled = false
    fetchChatAttachmentBlob(threadId, attachment.id)
      .then((blob) => {
        if (cancelled) return
        objectUrl = URL.createObjectURL(blob)
        setUrl(objectUrl)
      })
      .catch(() => {
        if (!cancelled) setUrl('')
      })
    return () => {
      cancelled = true
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [threadId, attachment?.id, attachment?.content_type])
  if (!url) return null
  return (
    <img
      src={url}
      alt={attachment.filename}
      className="mt-2 max-h-48 w-full object-contain rounded-lg bg-surface"
    />
  )
}

function MessageAttachments({ message, threadId }) {
  const attachments = message?.metadata?.attachments || []
  const localFiles = message?.metadata?.local_files || []
  if (!attachments.length && !localFiles.length) return null
  return (
    <div className="mt-2 space-y-2">
      {localFiles.map((file) => (
        <div key={pendingFileKey(file)} className="rounded-lg px-3 py-2 bg-surface text-sm">
          <p className="font-medium truncate">{file.name}</p>
          <LocalChatImagePreview file={file} />
        </div>
      ))}
      {attachments.map((attachment) => (
        <div key={attachment.id} className="rounded-lg px-3 py-2 bg-surface text-sm">
          <p className="font-medium truncate">{attachment.filename}</p>
          <p className="text-[11px] opacity-70">{formatAttachmentSize(attachment.size_bytes)}</p>
          {isImageAttachment(attachment) ? (
            <ChatAttachmentPreview threadId={threadId} attachment={attachment} />
          ) : (
            <ChatAttachmentDownload threadId={threadId} attachment={attachment} />
          )}
        </div>
      ))}
    </div>
  )
}

const CHAT_DISPLAY_TZ = 'Europe/Stockholm'

function messageDateTimeAttr(value) {
  if (typeof value === 'string') return value
  if (value instanceof Date) return value.toISOString()
  return undefined
}

function formatMessageTime(iso) {
  if (!iso) return ''
  const date = iso instanceof Date ? iso : new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleString(undefined, {
    timeZone: CHAT_DISPLAY_TZ,
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  })
}

function ShareOnXButton({ message }) {
  const href = buildXIntentUrl(message)
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      aria-label="Share completion on X"
      className="mt-3 inline-flex items-center justify-center gap-1.5 rounded-full bg-[#0f0f0f] text-white text-sm font-medium px-4 py-2.5 min-h-[44px] hover:bg-black transition-colors"
    >
      <svg aria-hidden="true" className="w-4 h-4 flex-shrink-0" viewBox="0 0 24 24" fill="currentColor">
        <path d="M18.244 2.25h3.308l-7.227 8.26 8.502 11.24H16.17l-5.214-6.817L4.99 21.75H1.68l7.73-8.835L1.254 2.25H8.08l4.713 6.231zm-1.161 17.52h1.833L7.084 4.126H5.117z" />
      </svg>
      Share on X
    </a>
  )
}

const MessageBubble = memo(function MessageBubble({ message, agentIcon, onProposalResolved, threadId }) {
  const isUser = message.role === 'user'
  const isSystem = message.role === 'system'
  const meta = message.metadata || {}
  const isHandoff = meta.type === 'handoff'
  const showResolved =
    meta.type === 'action_proposal' && meta.status && meta.status !== 'pending'
  const showShareOnX = isShareablePrMessage(message)
  const stamp = formatMessageTime(message.created_at)

  return (
    <div className={`flex gap-3 ${isUser ? 'flex-row-reverse' : ''}`}>
      {!isUser && (
        <div className="flex-shrink-0 w-9 h-9 rounded-lg bg-elevated border border-border flex items-center justify-center shadow-soft">
          {isHandoff ? (
            <span className="text-sm">📥</span>
          ) : isSystem ? (
            <span className="text-sm">⏳</span>
          ) : (
            <span className={(agentIcon || '').includes('<') ? 'font-mono text-[11px] font-semibold tracking-tight' : 'text-lg'}>
              {agentIcon}
            </span>
          )}
        </div>
      )}
      <div
        className={`max-w-[85%] sm:max-w-[75%] min-w-0 flex flex-col ${isUser ? 'items-end' : 'items-start'}`}
      >
        <div
          className={`rounded-xl px-4 py-3 transition-all duration-150 ${
            isUser
              ? 'bg-accent text-accent-fg shadow-soft'
              : isHandoff
                ? 'bg-surface border border-border text-text'
                : isSystem
                  ? 'bg-surface border border-border text-muted italic'
                  : 'bg-elevated border border-border text-text shadow-soft'
          }`}
        >
          <div className="markdown-body text-sm sm:text-base break-words">
            {meta.source === 'email' ? (
              <EmailTriageBody message={message} />
            ) : (
              <ChatMarkdown content={message.content} />
            )}
          </div>
          <MessageAttachments message={message} threadId={threadId} />
          <ActionProposalCard message={message} onResolved={onProposalResolved} />
          {showResolved && (
            <p className="mt-2 text-xs text-muted capitalize">{meta.status}</p>
          )}
          {showShareOnX && <ShareOnXButton message={message} />}
        </div>
        {stamp ? (
          <time
            dateTime={messageDateTimeAttr(message.created_at)}
            className={`mt-1 block px-1 text-[11px] text-muted ${isUser ? 'text-right' : ''}`}
          >
            {stamp}
          </time>
        ) : null}
      </div>
    </div>
  )
})

function TypingIndicator({ agentName, agentIcon }) {
  const labelName = agentName || 'Agent'
  return (
    <div className="flex gap-3 items-end" aria-live="polite">
      <div className="flex-shrink-0 w-9 h-9 rounded-lg bg-elevated border border-border flex items-center justify-center shadow-soft">
        <span className={(agentIcon || '').includes('<') ? 'font-mono text-[11px] font-semibold tracking-tight' : 'text-lg'}>
          {agentIcon}
        </span>
      </div>
      <div className="bg-elevated border border-border rounded-xl px-4 py-3 shadow-soft min-w-0 max-w-[85%] sm:max-w-[75%]">
        <div className="flex items-center gap-2 min-w-0">
          <div className="flex items-center gap-1.5 h-5 flex-shrink-0" aria-hidden="true">
            <span className="typing-dot" />
            <span className="typing-dot" />
            <span className="typing-dot" />
          </div>
          <span className="text-sm text-muted truncate">{labelName} is working…</span>
        </div>
      </div>
    </div>
  )
}

function lastMessageIsInProgress(messages) {
  const last = messages[messages.length - 1]
  if (!last) return false
  return last.metadata?.status === 'in_progress'
}

function isSettledAgentMessage(message) {
  if (!message || message.role === 'user') return false
  if (message.role === 'assistant' || message.role === 'system') {
    return message.metadata?.status !== 'in_progress'
  }
  return false
}

const DEPLOY_POLL_INTERVAL_MS = 20000

function applyMessagesResponse(setMessages, setDeployPollActive, setWaitingForReply, res) {
  const next = res.messages || []
  setMessages(next)
  if (res.deploy_poll_active) {
    setDeployPollActive(true)
    setWaitingForReply(true)
  } else {
    setDeployPollActive(false)
    if (lastMessageIsInProgress(next)) {
      setWaitingForReply(true)
    } else if (isSettledAgentMessage(next[next.length - 1])) {
      setWaitingForReply(false)
    }
  }
  return next
}

function createClientMessageId() {
  if (typeof crypto !== 'undefined' && crypto.randomUUID) {
    return crypto.randomUUID()
  }
  return `client-${Date.now()}-${Math.random().toString(36).slice(2)}`
}

function messageSortKey(createdAt) {
  if (createdAt == null) return ''
  return typeof createdAt === 'string' ? createdAt : String(createdAt)
}

function mergePolledMessages(prev, incoming) {
  const serverClientIds = new Set(
    incoming
      .filter((m) => m.role === 'user' && m.metadata?.client_id)
      .map((m) => m.metadata.client_id),
  )
  const base = prev.filter(
    (m) =>
      !(
        m.role === 'user' &&
        String(m.message_id).startsWith('local-') &&
        m.metadata?.client_id &&
        serverClientIds.has(m.metadata.client_id)
      ),
  )
  const byId = new Map(base.map((m) => [m.message_id, m]))
  for (const m of incoming) {
    byId.set(m.message_id, m)
  }
  return [...byId.values()].sort((a, b) =>
    messageSortKey(a.created_at).localeCompare(messageSortKey(b.created_at)),
  )
}

const LAST_OPENED_KEY = 'bigas_chat_last_opened'
const UNREAD_CHANNEL = 'bigas-chat-unread'
const THREAD_POLL_MS = 20000
const MESSAGE_POLL_MS = 10000
const MESSAGE_POLL_ACTIVE_MS = 1000

const STARTER_PROMPTS = [
  {
    label: 'Summarize my latest GitHub PRs',
    prompt: 'Summarize my latest GitHub pull requests and flag anything that needs my attention.',
  },
  {
    label: 'Draft a tweet about recent releases',
    prompt: 'Draft a tweet about my recent Jira releases — short, founder-friendly, ready to post.',
  },
  {
    feature: 'marketing',
    label: 'What is my GA4 traffic this week?',
    prompt: 'What is my GA4 traffic this week? Give me a quick summary of sessions, top pages, and trends.',
  },
  {
    label: 'Help me prioritize this week',
    prompt: 'I am a solo founder juggling multiple projects. Help me prioritize dev, maintenance, and distribution work this week.',
  },
]

function pickDefaultRelease(releases, current) {
  if (current && releases.some((item) => item.name === current)) return current
  return releases.find((item) => item.is_default)?.name || releases[0]?.name || ''
}

function PrepareDeployShortcut({ disabled, onSubmit }) {
  const [open, setOpen] = useState(false)
  const [projects, setProjects] = useState([])
  const [projectsLoading, setProjectsLoading] = useState(true)
  const [projectsError, setProjectsError] = useState('')
  const [projectsRetryKey, setProjectsRetryKey] = useState(0)
  const [projectKey, setProjectKey] = useState('')
  const [version, setVersion] = useState('')
  const [releases, setReleases] = useState([])
  const [releasesLoading, setReleasesLoading] = useState(false)
  const [releasesError, setReleasesError] = useState('')
  const [releasesRetryKey, setReleasesRetryKey] = useState(0)
  const [commandGroups, setCommandGroups] = useState([])
  const [actionPrompt, setActionPrompt] = useState('')

  useEffect(() => {
    let cancelled = false
    setProjectsLoading(true)
    setProjectsError('')
    fetchChatProjects()
      .then((res) => {
        if (cancelled) return
        const versioned = res.projects || []
        const groups = res.command_groups || []
        const items = [
          ...versioned,
          ...groups
            .filter((group) => !versioned.some((item) => item.key === group.key))
            .map((group) => ({ key: group.key, name: group.name || group.key })),
        ]
        setProjects(items)
        setCommandGroups(groups)
        setProjectKey((current) =>
          items.some((item) => item.key === current) ? current : items[0]?.key || '',
        )
      })
      .catch((err) => {
        if (!cancelled) {
          setProjects([])
          setCommandGroups([])
          setProjectKey('')
          setProjectsError(err.message || 'Failed to load deploy targets')
        }
      })
      .finally(() => {
        if (!cancelled) setProjectsLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [projectsRetryKey])

  useEffect(() => {
    const group = commandGroups.find((item) => item.key === projectKey)
    const staging = (group?.commands?.length ?? 0) > 0
    if (!projectKey || staging) {
      setReleases([])
      setVersion('')
      setReleasesLoading(false)
      setReleasesError('')
      return undefined
    }
    let cancelled = false
    setReleases([])
    setVersion('')
    setReleasesError('')
    setReleasesLoading(true)
    fetchProjectReleases(projectKey)
      .then((res) => {
        if (cancelled) return
        const unreleased = (res.releases || [])
          .filter((item) => !item.released)
          .sort((a, b) =>
            String(a.name || '').localeCompare(String(b.name || ''), undefined, { numeric: true }),
          )
        setReleases(unreleased)
      })
      .catch((err) => {
        if (!cancelled) {
          setReleases([])
          setVersion('')
          setReleasesError(err.message || 'Failed to load releases')
        }
      })
      .finally(() => {
        if (!cancelled) setReleasesLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [projectKey, releasesRetryKey, commandGroups])

  useEffect(() => {
    if (releasesLoading || releasesError || releases.length === 0) return
    setVersion((current) => pickDefaultRelease(releases, current))
  }, [releases, releasesLoading, releasesError])

  useEffect(() => {
    const group = commandGroups.find((item) => item.key === projectKey)
    const commands = group?.commands || []
    if (commands.length === 0) {
      setActionPrompt('')
      return
    }
    setActionPrompt((current) =>
      commands.some((command) => command.prompt === current) ? current : commands[0].prompt,
    )
  }, [commandGroups, projectKey])

  const selectedGroup = commandGroups.find((group) => group.key === projectKey)
  const stagingCommands = selectedGroup?.commands || []
  const isStagingProject = stagingCommands.length > 0
  const effectiveActionPrompt = stagingCommands.some((command) => command.prompt === actionPrompt)
    ? actionPrompt
    : stagingCommands[0]?.prompt || ''

  function handleGo() {
    if (!projectKey || disabled) return
    if (isStagingProject) {
      if (!effectiveActionPrompt) return
      onSubmit(effectiveActionPrompt)
      setOpen(false)
      return
    }
    const ver = version.trim()
    if (!ver) return
    onSubmit(`prepare deploy ${projectKey} ${ver}`)
    setOpen(false)
  }

  return (
    <div className="mb-2 flex flex-wrap items-start gap-x-3 gap-y-1">
      {!open ? (
        <button
          type="button"
          disabled={disabled}
          onClick={() => setOpen(true)}
          className="text-xs text-muted hover:text-text min-h-[36px] px-2 py-1 rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 disabled:opacity-40"
        >
          Prepare deploy
        </button>
      ) : (
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs text-muted">Prepare deploy</span>
            <select
              value={projectKey}
              onChange={(e) => setProjectKey(e.target.value)}
              disabled={disabled || projectsLoading || Boolean(projectsError)}
              className="input-field text-xs min-h-[36px] w-[12rem] py-1"
              aria-label="Project"
            >
              {projectsLoading && <option value="">Loading…</option>}
              {!projectsLoading && projectsError && <option value="">Failed to load</option>}
              {!projectsLoading && !projectsError && projects.length === 0 && (
                <option value="">No deploy targets</option>
              )}
              {!projectsLoading &&
                projects.map((item) => (
                  <option key={item.key} value={item.key}>
                    {item.name ? `${item.key} - ${item.name}` : item.key}
                  </option>
                ))}
            </select>
            {isStagingProject ? (
              <select
                value={effectiveActionPrompt}
                onChange={(e) => setActionPrompt(e.target.value)}
                disabled={disabled || stagingCommands.length === 0}
                className="input-field text-xs min-h-[36px] min-w-[9.5rem] py-1"
                aria-label="Staging command"
              >
                {stagingCommands.map((command) => (
                  <option key={command.prompt} value={command.prompt}>
                    {command.label}
                  </option>
                ))}
              </select>
            ) : (
              <select
                value={version}
                onChange={(e) => setVersion(e.target.value)}
                disabled={disabled || releasesLoading || Boolean(releasesError) || releases.length === 0}
                className="input-field text-xs min-h-[36px] min-w-[7.5rem] py-1"
                aria-label="Release version"
              >
                {releasesLoading && <option value="">Loading…</option>}
                {!releasesLoading && releasesError && <option value="">Failed to load</option>}
                {!releasesLoading && !releasesError && releases.length === 0 && (
                  <option value="">No unreleased</option>
                )}
                {!releasesLoading &&
                  !releasesError &&
                  releases.length > 0 &&
                  !releases.some((release) => release.name === version) && (
                    <option value="" disabled>
                      Select version…
                    </option>
                  )}
                {!releasesLoading &&
                  releases.map((release) => (
                    <option key={release.release_id || release.name} value={release.name}>
                      {release.name}
                      {release.is_default ? ' · default' : ''}
                    </option>
                  ))}
              </select>
            )}
            <button
              type="button"
              onClick={handleGo}
              disabled={
                disabled ||
                !projectKey ||
                (isStagingProject ? !effectiveActionPrompt : !version.trim())
              }
              className="btn-primary text-xs min-h-[36px] px-3 py-1"
            >
              Go
            </button>
            <button
              type="button"
              onClick={() => setOpen(false)}
              className="btn-ghost text-xs min-h-[36px] px-2 py-1"
            >
              Cancel
            </button>
          </div>
          {(projectsError || releasesError) && (
            <div className="space-y-1">
              {projectsError && (
                <p className="text-xs text-red-600">
                  {projectsError}{' '}
                  <button
                    type="button"
                    onClick={() => setProjectsRetryKey((key) => key + 1)}
                    className="underline underline-offset-2 hover:opacity-70"
                  >
                    Retry
                  </button>
                </p>
              )}
              {releasesError && (
                <p className="text-xs text-red-600">
                  {releasesError}{' '}
                  <button
                    type="button"
                    onClick={() => setReleasesRetryKey((key) => key + 1)}
                    className="underline underline-offset-2 hover:opacity-70"
                  >
                    Retry
                  </button>
                </p>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function StarterPrompts({ onSelect, disabled }) {
  return (
    <div className="mt-6 max-w-lg mx-auto">
      <p className="text-xs font-medium text-muted uppercase tracking-wide mb-3">Try asking</p>
      <div className="flex flex-wrap gap-3 justify-center">
        {STARTER_PROMPTS.filter((p) => !p.feature || featureEnabled(p.feature)).map(({ label, prompt }) => (
          <button
            key={label}
            type="button"
            disabled={disabled}
            onClick={() => onSelect(prompt)}
            className="text-left card-interactive rounded-xl px-4 py-3 text-sm text-text disabled:opacity-50 min-h-[44px] max-w-full sm:max-w-[280px] hover:border-accent/40 hover:bg-accent-muted"
          >
            {label}
          </button>
        ))}
      </div>
    </div>
  )
}

function readLastOpened() {
  try {
    const raw = localStorage.getItem(LAST_OPENED_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw)
    return parsed && typeof parsed === 'object' ? parsed : {}
  } catch {
    return {}
  }
}

function writeLastOpened(map) {
  try {
    localStorage.setItem(LAST_OPENED_KEY, JSON.stringify(map))
  } catch {
    /* ignore quota / private mode */
  }
}

function seedLastOpened(existing) {
  return existing && typeof existing === 'object' ? existing : {}
}

function latestServerTimestamp(threads) {
  let max = ''
  for (const thread of threads || []) {
    for (const field of ['last_incoming_at', 'updated_at']) {
      const ts = thread?.[field] || ''
      if (ts > max) max = ts
    }
  }
  return max
}

function mergeLastOpened(a, b) {
  if (!b) return a || {}
  if (!a) return { ...b }
  let changed = false
  const out = { ...a }
  for (const key of new Set([...Object.keys(a), ...Object.keys(b)])) {
    const left = a[key] || ''
    const right = b[key] || ''
    const merged = left > right ? left : right
    if ((a[key] || '') !== merged) {
      out[key] = merged
      changed = true
    }
  }
  return changed ? out : a
}

function latestThreadByAgent(threads) {
  const byAgent = {}
  for (const thread of threads || []) {
    const agentId = thread?.agent_id
    if (!agentId) continue
    const prev = byAgent[agentId]
    if (!prev || (thread.updated_at || '') > (prev.updated_at || '')) {
      byAgent[agentId] = thread
    }
  }
  return byAgent
}

const CHAT_DEFAULT_DOCUMENT_TITLE = 'Bigas: the control tower for founders building with AI agents'

function resolveChatDocumentTitle(threads, threadId) {
  const thread = (threads || []).find((t) => t.thread_id === threadId)
  const titled = thread?.title?.trim()
  if (titled) return titled
  return CHAT_DEFAULT_DOCUMENT_TITLE
}

function unreadAgentIdSet(threads, lastOpened, activeAgentId) {
  const ids = new Set()
  const byAgent = latestThreadByAgent(threads)
  for (const [agentId, thread] of Object.entries(byAgent)) {
    if (agentId === activeAgentId) continue
    if (thread.last_message_role === 'user') continue
    const incomingAt = thread.last_incoming_at || ''
    if (!incomingAt) continue
    const openedAt = lastOpened[agentId] || lastOpened._seeded || ''
    if (incomingAt > openedAt) ids.add(agentId)
  }
  return ids
}

const NEAR_BOTTOM_PX = 120

function MobileAgentTabs({ agents, activeAgentId, onSelectAgent, unreadAgentIds }) {
  if (!agents.length) return null
  return (
    <div className="lg:hidden flex-shrink-0 border-b border-border bg-elevated">
      <div className="flex gap-2 overflow-x-auto scrollbar-hide px-3 py-2">
        {agents.map((agent) => {
          const isActive = activeAgentId === agent.agent_id
          return (
            <button
              key={agent.agent_id}
              type="button"
              onClick={() => onSelectAgent(agent.agent_id)}
              className={`flex-shrink-0 flex items-center gap-2 px-3 py-2 rounded-full text-sm font-medium min-h-[44px] transition-all duration-150 ${
                isActive
                  ? 'nav-item-active'
                  : 'bg-surface text-text border border-transparent hover:bg-surface-muted'
              }`}
            >
              <span className="relative inline-flex">
                <span className={(agent.icon || '').includes('<') ? 'font-mono text-[10px] font-semibold' : ''}>
                  {agent.icon || '🤖'}
                </span>
                <UnreadDot
                  show={Boolean(unreadAgentIds?.has(agent.agent_id))}
                  className="-top-1 -right-1"
                />
              </span>
              <span className="whitespace-nowrap">{agent.name}</span>
            </button>
          )
        })}
      </div>
    </div>
  )
}

const ChatComposer = memo(function ChatComposer({
  agentName,
  agentIcon,
  threadId,
  sending,
  showTyping,
  prefill,
  onSend,
}) {
  const [input, setInput] = useState('')
  const [pendingFiles, setPendingFiles] = useState([])
  const [attachError, setAttachError] = useState('')
  const [dragOver, setDragOver] = useState(false)
  const fileInputRef = useRef(null)
  const submittingRef = useRef(false)

  const addPendingFiles = useCallback((files) => {
    const incoming = Array.from(files || []).filter(Boolean)
    if (!incoming.length) return
    setPendingFiles((prev) => {
      const existingKeys = new Set(prev.map(pendingFileKey))
      const next = [...prev]
      let overflow = false
      for (const file of incoming) {
        const key = pendingFileKey(file)
        if (existingKeys.has(key)) continue
        if (next.length >= MAX_CHAT_ATTACHMENTS) {
          overflow = true
          break
        }
        existingKeys.add(key)
        next.push(file)
      }
      setAttachError(overflow ? `At most ${MAX_CHAT_ATTACHMENTS} attachments per message` : '')
      return next
    })
  }, [])

  useEffect(() => {
    if (!prefill?.prefix) return
    setInput((prev) => {
      if (prev.startsWith(prefill.prefix)) return prev
      return prev.trim() ? `${prefill.prefix}${prev}` : prefill.prefix
    })
  }, [prefill])

  useEffect(() => {
    setPendingFiles([])
    setAttachError('')
  }, [threadId])

  async function submit(event, messageText) {
    event?.preventDefault?.()
    const text = (messageText ?? input).trim()
    const files = messageText ? [] : pendingFiles
    if ((!text && !files.length) || !threadId || sending || submittingRef.current) return
    const previousInput = input
    const previousFiles = pendingFiles
    submittingRef.current = true
    if (!messageText) {
      setInput('')
      setPendingFiles([])
      setAttachError('')
    }
    let sent = false
    try {
      sent = await onSend(text, files)
    } catch {
      sent = false
    } finally {
      submittingRef.current = false
    }
    if (!sent && !messageText) {
      setInput(previousInput)
      setPendingFiles(previousFiles)
    }
  }

  return (
    <div className="composer-anchor flex-shrink-0 border-t border-border bg-elevated/95 backdrop-blur-sm px-3 sm:px-4 py-3 sm:py-4">
      {showTyping && (
        <div className="max-w-3xl mx-auto mb-2">
          <TypingIndicator agentName={agentName} agentIcon={agentIcon} />
        </div>
      )}
      <form
        onSubmit={submit}
        className="max-w-3xl mx-auto"
        onDragOver={(e) => {
          e.preventDefault()
          setDragOver(true)
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={(e) => {
          e.preventDefault()
          setDragOver(false)
          addPendingFiles(e.dataTransfer.files)
        }}
      >
        {pendingFiles.length > 0 && (
          <div className="flex flex-wrap gap-2 mb-2">
            {pendingFiles.map((file) => (
              <div
                key={pendingFileKey(file)}
                className="flex items-center gap-2 rounded-lg border border-border bg-surface px-2 py-1.5 max-w-[220px]"
              >
                <div className="min-w-0">
                  <p className="text-xs font-medium truncate">{file.name}</p>
                  <p className="text-[10px] text-muted">{formatAttachmentSize(file.size)}</p>
                </div>
                <button
                  type="button"
                  onClick={() =>
                    setPendingFiles((prev) =>
                      prev.filter((item) => pendingFileKey(item) !== pendingFileKey(file)),
                    )
                  }
                  className="text-muted hover:text-text text-sm px-1"
                  aria-label={`Remove ${file.name}`}
                >
                  ×
                </button>
              </div>
            ))}
          </div>
        )}
        {attachError && <p className="text-xs text-red-600 mb-2">{attachError}</p>}
        <PrepareDeployShortcut
          disabled={sending || !threadId}
          onSubmit={(prompt) => submit(null, prompt)}
        />
        <div className={`composer-shell ${dragOver ? 'border-accent' : ''}`}>
          <input
            ref={fileInputRef}
            type="file"
            multiple
            accept={CHAT_ATTACHMENT_ACCEPT}
            className="sr-only"
            onChange={(e) => {
              addPendingFiles(e.target.files)
              e.target.value = ''
            }}
          />
          <button
            type="button"
            onClick={() => fileInputRef.current?.click()}
            disabled={sending || !threadId}
            className="text-muted hover:text-text w-11 h-11 flex-shrink-0 flex items-center justify-center rounded-xl hover:bg-surface disabled:opacity-30"
            aria-label="Attach file"
          >
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
              <path
                d="M21.44 11.05l-8.49 8.49a5.5 5.5 0 01-7.78-7.78l8.49-8.49a3.5 3.5 0 014.95 4.95l-8.49 8.49a1.5 1.5 0 01-2.12-2.12l7.78-7.78"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          </button>
          <input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onPaste={(e) => {
              const images = Array.from(e.clipboardData?.items || [])
                .filter((item) => item.type.startsWith('image/'))
                .map((item) => item.getAsFile())
                .filter(Boolean)
              if (!images.length) return
              const pastedText = (e.clipboardData?.getData('text/plain') || '').trim()
              if (pastedText) {
                addPendingFiles(images)
                return
              }
              e.preventDefault()
              addPendingFiles(images)
            }}
            placeholder={`Message ${agentName}…`}
            className="flex-1 bg-transparent border-0 px-1 py-2 text-sm sm:text-base min-w-0 focus:outline-none placeholder:text-muted"
            aria-label={`Message ${agentName}`}
          />
          <button
            type="submit"
            disabled={sending || (!input.trim() && !pendingFiles.length)}
            className="btn-primary rounded-lg w-11 h-11 sm:w-12 sm:h-12 disabled:opacity-30 flex-shrink-0 flex items-center justify-center p-0"
            aria-label="Send message"
          >
            {sending ? (
              <span className="text-lg">…</span>
            ) : (
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                <path d="M12 19V5M12 5L5 12M12 5L19 12" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            )}
          </button>
        </div>
        <p className="text-[11px] text-muted text-center mt-2 hidden sm:block">
          Attach screenshots or files — they are interpreted for the AI in this conversation.
        </p>
      </form>
    </div>
  )
})

export default function ChatLayout({
  user,
  onLogout,
  onSwitchView,
  onOpenBoard,
  discussContext,
  onClearDiscussContext,
  agentRequest,
  onClearAgentRequest,
  onOpenSettings,
  agentsRefreshKey = 0,
}) {
  const [agents, setAgents] = useState([])
  const [activeAgentId, setActiveAgentId] = useState('devops')
  const [threadId, setThreadId] = useState(null)
  const [messages, setMessages] = useState([])
  const [hasOlder, setHasOlder] = useState(false)
  const [loadingLatest, setLoadingLatest] = useState(false)
  const [composerPrefill, setComposerPrefill] = useState(null)
  const [sending, setSending] = useState(false)
  const sendingRef = useRef(false)
  const [waitingForReply, setWaitingForReply] = useState(false)
  const [deployPollActive, setDeployPollActive] = useState(false)
  const [events, setEvents] = useState([])
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const [activityOpen, setActivityOpen] = useState(false)
  const [threads, setThreads] = useState([])
  const [lastOpened, setLastOpened] = useState(() => seedLastOpened(readLastOpened()))
  const bottomRef = useRef(null)
  const messagesScrollRef = useRef(null)
  const stickToBottomRef = useRef(true)
  const lastMsgTs = useRef('')
  const lastFeedTs = useRef('')
  const unreadChannelRef = useRef(null)
  const messagesThreadIdRef = useRef(null)

  function isMessagesNearBottom() {
    const el = messagesScrollRef.current
    if (!el) return true
    return el.scrollHeight - el.scrollTop - el.clientHeight <= NEAR_BOTTOM_PX
  }

  function handleMessagesScroll() {
    stickToBottomRef.current = isMessagesNearBottom()
  }

  function scrollMessagesToBottom() {
    const el = messagesScrollRef.current
    if (el) {
      el.scrollTop = el.scrollHeight
      return
    }
    bottomRef.current?.scrollIntoView({ block: 'end' })
  }

  const activeAgent = agents.find((a) => a.agent_id === activeAgentId) || { icon: '🤖', name: 'Agent' }
  const unreadAgentIds = useMemo(
    () => unreadAgentIdSet(threads, lastOpened, activeAgentId),
    [threads, lastOpened, activeAgentId],
  )

  const bumpLastOpened = useCallback((agentId, at) => {
    if (!agentId || !at) return
    setLastOpened((prev) => {
      const current = prev[agentId] || prev._seeded || ''
      if (at <= current) return prev
      const next = { ...prev, [agentId]: at }
      writeLastOpened(next)
      unreadChannelRef.current?.postMessage({ type: 'lastOpened', map: next })
      return next
    })
  }, [])

  const handleSelectAgent = useCallback(
    (agentId) => {
      messagesThreadIdRef.current = null
      const at = latestServerTimestamp(threads)
      if (at) bumpLastOpened(agentId, at)
      setActiveAgentId(agentId)
    },
    [bumpLastOpened, threads],
  )

  const loadAgents = useCallback(async () => {
    const res = await fetchAgents()
    setAgents(res.agents || [])
  }, [])

  const openAgentThread = useCallback(async (agentId, { cancelled } = {}) => {
    messagesThreadIdRef.current = null
    setThreadId(null)
    setMessages([])
    setHasOlder(false)
    setWaitingForReply(false)
    setDeployPollActive(false)
    lastMsgTs.current = ''

    let thread = null
    let initialMessages = null
    try {
      const listed = await fetchThreads()
      if (cancelled?.()) return
      setThreads(listed.threads || [])
      const candidates = (listed.threads || []).filter((t) => t.agent_id === agentId)
      const resumable = candidates.filter((t) => (t.message_count ?? 1) > 0)
      for (const candidate of resumable.slice(0, 15)) {
        try {
          const msgRes = await fetchMessages(candidate.thread_id)
          if (cancelled?.()) return
          const msgs = msgRes.messages || []
          if (msgs.length || msgRes.has_older) {
            thread = candidate
            initialMessages = msgRes
            break
          }
        } catch {
          /* try the next thread */
        }
      }
      if (!thread) thread = candidates[0] || null
    } catch {
      thread = null
    }
    if (cancelled?.()) return

    if (!thread) {
      try {
        const created = await createThread(agentId)
        if (cancelled?.()) return
        thread = created.thread
      } catch {
        return
      }
    }

    setThreadId(thread.thread_id)
    messagesThreadIdRef.current = thread.thread_id

    if (!initialMessages) {
      try {
        initialMessages = await fetchMessages(thread.thread_id)
      } catch {
        if (!cancelled?.()) {
          setMessages([])
          setHasOlder(false)
        }
        return
      }
    }
    if (cancelled?.()) return
    const next = applyMessagesResponse(
      setMessages,
      setDeployPollActive,
      setWaitingForReply,
      initialMessages,
    )
    setHasOlder(next.length === 0 && Boolean(initialMessages.has_older))
    if (next.length) lastMsgTs.current = next[next.length - 1].created_at
  }, [])

  useEffect(() => {
    loadAgents()
  }, [loadAgents])

  useEffect(() => {
    if (!agentsRefreshKey) return
    loadAgents()
  }, [agentsRefreshKey, loadAgents])

  useEffect(() => {
    if (!discussContext) return
    const prefix = `Let's discuss ticket ${discussContext.key}: ${discussContext.title}\n\n`
    setComposerPrefill({ prefix, nonce: Date.now() })
    setActiveAgentId('chief')
    onClearDiscussContext?.()
  }, [discussContext, onClearDiscussContext])

  useEffect(() => {
    if (!agentRequest?.agentId) return
    setActiveAgentId(agentRequest.agentId)
    onClearAgentRequest?.()
  }, [agentRequest, onClearAgentRequest])

  useEffect(() => {
    let channel
    try {
      channel = new BroadcastChannel(UNREAD_CHANNEL)
      unreadChannelRef.current = channel
      channel.onmessage = (event) => {
        if (event.data?.type !== 'lastOpened' || !event.data.map) return
        setLastOpened((prev) => mergeLastOpened(prev, event.data.map))
      }
    } catch {
      unreadChannelRef.current = null
    }

    function onStorage(event) {
      if (event.key !== LAST_OPENED_KEY || !event.newValue) return
      try {
        const parsed = JSON.parse(event.newValue)
        if (parsed && typeof parsed === 'object') {
          setLastOpened((prev) => mergeLastOpened(prev, parsed))
        }
      } catch {
        /* ignore malformed storage */
      }
    }
    window.addEventListener('storage', onStorage)
    return () => {
      window.removeEventListener('storage', onStorage)
      channel?.close()
      unreadChannelRef.current = null
    }
  }, [])

  useEffect(() => {
    let cancelled = false

    async function pollThreads() {
      try {
        const res = await fetchThreads()
        if (!cancelled) setThreads(res.threads || [])
      } catch {
        /* ignore poll errors */
      }
    }

    pollThreads()
    const id = setInterval(pollThreads, THREAD_POLL_MS)
    const onVis = () => {
      if (document.visibilityState === 'visible') pollThreads()
    }
    document.addEventListener('visibilitychange', onVis)
    return () => {
      cancelled = true
      clearInterval(id)
      document.removeEventListener('visibilitychange', onVis)
    }
  }, [])

  useEffect(() => {
    const serverTs = latestServerTimestamp(threads)
    if (!serverTs) return
    setLastOpened((prev) => {
      let changed = false
      const next = { ...prev }
      if (!prev._seeded || prev._seeded > serverTs) {
        next._seeded = serverTs
        changed = true
      }
      for (const [key, val] of Object.entries(prev)) {
        if (key.startsWith('_')) continue
        if (val > serverTs) {
          next[key] = serverTs
          changed = true
        }
      }
      if (!changed) return prev
      writeLastOpened(next)
      return next
    })
  }, [threads])

  useEffect(() => {
    const at = latestServerTimestamp(threads)
    if (at) bumpLastOpened(activeAgentId, at)
  }, [activeAgentId, bumpLastOpened, threads])

  useEffect(() => {
    if (!threadId || messagesThreadIdRef.current !== threadId) return
    const last = messages[messages.length - 1]
    if (!last?.created_at) return
    bumpLastOpened(activeAgentId, last.created_at)
  }, [activeAgentId, messages, threadId, bumpLastOpened])

  useEffect(() => {
    let cancelled = false
    openAgentThread(activeAgentId, { cancelled: () => cancelled })
    return () => {
      cancelled = true
    }
  }, [activeAgentId, openAgentThread])

  useEffect(() => {
    stickToBottomRef.current = true
  }, [threadId])

  const showTyping = sending || waitingForReply || lastMessageIsInProgress(messages)

  const chatDocumentTitle = useMemo(
    () => resolveChatDocumentTitle(threads, threadId),
    [threads, threadId],
  )

  useEffect(() => {
    if (showTyping) {
      document.title = `${activeAgent?.name || 'Agent'} is working…`
      return undefined
    }
    document.title = chatDocumentTitle
    return undefined
  }, [showTyping, activeAgent?.name, chatDocumentTitle])

  useEffect(() => {
    if (!stickToBottomRef.current) return
    scrollMessagesToBottom()
  }, [messages, showTyping])

  useEffect(() => {
    if (!threadId) return
    let cancelled = false
    let timer = 0

    async function poll() {
      if (document.hidden) return
      try {
        const res = await fetchMessages(threadId, lastMsgTs.current || undefined)
        if (cancelled) return
        if (res.deploy_poll_active) {
          setDeployPollActive(true)
          setWaitingForReply(true)
        } else {
          setDeployPollActive(false)
        }
        if (!res.messages?.length) {
          return
        }
        let mergedLatest = null
        setMessages((prev) => {
          const merged = mergePolledMessages(prev, res.messages)
          mergedLatest = merged[merged.length - 1]
          return merged
        })
        if (mergedLatest?.created_at) lastMsgTs.current = mergedLatest.created_at
        if (
          !sendingRef.current &&
          !res.deploy_poll_active &&
          isSettledAgentMessage(mergedLatest)
        ) {
          setWaitingForReply(false)
        }
      } catch {
        /* ignore poll errors */
      }
    }

    function stop() {
      if (timer) window.clearInterval(timer)
      timer = 0
    }

    function start() {
      stop()
      poll()
      const interval = showTyping ? MESSAGE_POLL_ACTIVE_MS : MESSAGE_POLL_MS
      timer = window.setInterval(poll, interval)
    }

    function onVisibility() {
      if (document.hidden) {
        stop()
        return
      }
      start()
    }

    start()
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      cancelled = true
      stop()
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [threadId, showTyping])

  useEffect(() => {
    if (!threadId || !deployPollActive) return
    let cancelled = false

    async function pollDeploy() {
      try {
        const result = await pollDeployPostcheck(threadId, lastMsgTs.current || undefined)
        if (cancelled) return
        if (result.messages?.length) {
          setMessages((prev) => mergePolledMessages(prev, result.messages))
          const latest = result.messages[result.messages.length - 1]
          if (latest?.created_at) lastMsgTs.current = latest.created_at
        }
        if (result.status === 'complete' || !result.active) {
          setDeployPollActive(false)
          setWaitingForReply(false)
        }
      } catch {
        /* ignore deploy poll errors */
      }
    }

    pollDeploy()
    const id = setInterval(pollDeploy, DEPLOY_POLL_INTERVAL_MS)
    return () => {
      cancelled = true
      clearInterval(id)
    }
  }, [threadId, deployPollActive])

  useEffect(() => {
    let cancelled = false

    async function pollFeed() {
      try {
        const res = await fetchFeed(lastFeedTs.current || undefined)
        if (cancelled || !res.events?.length) return
        setEvents((prev) => {
          const ids = new Set(prev.map((e) => e.id))
          const incoming = res.events.filter((e) => {
            if (!e?.id || ids.has(e.id)) return false
            ids.add(e.id)
            return true
          })
          const merged = [...incoming, ...prev]
          merged.sort((a, b) => {
            const timeA = a?.created_at || ''
            const timeB = b?.created_at || ''
            return timeA < timeB ? 1 : timeA > timeB ? -1 : 0
          })
          return merged.slice(0, 100)
        })
        const newestTs = res.events.reduce(
          (max, e) => ((e?.created_at || '') > max ? e.created_at : max),
          lastFeedTs.current || '',
        )
        if (newestTs) lastFeedTs.current = newestTs
      } catch {
        /* ignore */
      }
    }

    pollFeed()
    const id = setInterval(pollFeed, 5000)
    return () => {
      cancelled = true
      clearInterval(id)
    }
  }, [])

  const loadLatestMessages = useCallback(async () => {
    if (!threadId || loadingLatest) return
    setLoadingLatest(true)
    try {
      const res = await fetchMessages(threadId, { latest: 5 })
      const next = res.messages || []
      setMessages(next)
      setHasOlder(next.length === 0 && Boolean(res.has_older))
      if (next.length) lastMsgTs.current = next[next.length - 1].created_at
      stickToBottomRef.current = true
    } catch {
      /* keep the empty state so the button can be tried again */
    } finally {
      setLoadingLatest(false)
    }
  }, [loadingLatest, threadId])

  const refreshMessages = useCallback(async () => {
    if (!threadId) return
    try {
      const res = await fetchMessages(threadId)
      const next = res.messages || []
      setMessages(next)
      setHasOlder(next.length === 0 && Boolean(res.has_older))
      if (next.length) lastMsgTs.current = next[next.length - 1].created_at
    } catch {
      /* ignore */
    }
  }, [threadId])

  const handleSend = useCallback(async (text, files = []) => {
    const trimmed = (text || '').trim()
    const attached = Array.from(files || []).filter(Boolean)
    if ((!trimmed && !attached.length) || !threadId || sendingRef.current) return false
    stickToBottomRef.current = true
    sendingRef.current = true
    setSending(true)
    setWaitingForReply(true)
    const clientId = createClientMessageId()
    const optimistic = {
      message_id: `local-${clientId}`,
      role: 'user',
      content: trimmed,
      created_at: new Date().toISOString(),
      metadata: { client_id: clientId, local_files: attached },
    }
    setMessages((prev) => [...prev, optimistic])
    let sendSucceeded = false
    let result
    try {
      result = await sendMessage(threadId, trimmed, clientId, attached)
      sendSucceeded = true
      trackWeeklyActiveFounder('chat')
      const res = await fetchMessages(threadId)
      const next = applyMessagesResponse(setMessages, setDeployPollActive, setWaitingForReply, res)
      if (next.length) {
        lastMsgTs.current = next[next.length - 1].created_at
      }
      if (result.deploy_poll_active || result.status === 'in_progress' || res.deploy_poll_active) {
        setDeployPollActive(Boolean(result.deploy_poll_active || res.deploy_poll_active))
        setWaitingForReply(true)
      } else if (isSettledAgentMessage(next[next.length - 1])) {
        setWaitingForReply(false)
      }
      return true
    } catch (err) {
      if (!sendSucceeded) {
        setWaitingForReply(false)
        setMessages((prev) => [
          ...prev.filter((m) => m.message_id !== optimistic.message_id),
          {
            message_id: `err-${Date.now()}`,
            role: 'assistant',
            content: `Error: ${err.message}`,
            created_at: new Date().toISOString(),
          },
        ])
        return false
      }
      setMessages((prev) => [
        ...prev,
        {
          message_id: `err-${Date.now()}`,
          role: 'assistant',
          content: `Message sent, but failed to refresh: ${err.message}`,
          created_at: new Date().toISOString(),
        },
      ])
      if (result?.deploy_poll_active) {
        setDeployPollActive(true)
        setWaitingForReply(true)
      }
      return true
    } finally {
      sendingRef.current = false
      setSending(false)
    }
  }, [threadId])

  function handleLogout() {
    logout()
    onLogout()
  }

  return (
    <div className="h-screen-safe flex flex-col lg:flex-row overflow-hidden bg-bg mobile-nav-offset">
      <AgentSidebar
        agents={agents}
        activeAgentId={activeAgentId}
        onSelectAgent={handleSelectAgent}
        onOpenSettings={onOpenSettings}
        mobileOpen={sidebarOpen}
        onClose={() => setSidebarOpen(false)}
        unreadAgentIds={unreadAgentIds}
      />

      <main className="flex-1 flex flex-col min-w-0 min-h-0 bg-bg">
        <header className="header-bar flex items-center gap-3 px-4 py-3 flex-shrink-0">
          <SettingsButton onClick={onOpenSettings} />
          <ThemeToggle />
          <button
            type="button"
            className="relative lg:hidden text-xl min-w-[44px] min-h-[44px] flex items-center justify-center -ml-2 hover:bg-surface rounded-lg transition-colors duration-150"
            onClick={() => setSidebarOpen(true)}
            aria-label={unreadAgentIds.size ? 'Open agents, unread messages' : 'Open agents'}
          >
            ☰
            <UnreadDot show={unreadAgentIds.size > 0} />
          </button>
          <div className="flex items-center gap-3 flex-1 min-w-0">
            <div className="flex-shrink-0 w-10 h-10 rounded-lg bg-accent-muted flex items-center justify-center border border-accent/20">
              <span className={(activeAgent.icon || '').includes('<') ? 'font-mono text-[11px] font-semibold tracking-tight' : 'text-xl'}>
                {activeAgent.icon}
              </span>
            </div>
            <div className="min-w-0">
              <h1 className="font-semibold truncate text-base">{activeAgent.name}</h1>
              <p className={`text-xs truncate ${showTyping ? 'text-accent font-medium' : 'text-muted'}`}>
                {showTyping ? (
                  <span>
                    <span className="inline-block w-1.5 h-1.5 rounded-full bg-accent mr-1.5 align-middle" />
                    Working…
                  </span>
                ) : (
                  user?.email
                )}
              </p>
            </div>
          </div>
          <button
            type="button"
            className="lg:hidden text-sm btn-ghost px-3 py-2"
            onClick={() => setActivityOpen(true)}
          >
            Activity
          </button>
          {onSwitchView && (
            <>
              <button
                type="button"
                onClick={() => onSwitchView('cockpit')}
                className="text-sm btn-ghost px-3 py-2 hidden lg:block"
              >
                Cockpit
              </button>
              <button
                type="button"
                onClick={() => onSwitchView('board')}
                className="text-sm btn-ghost px-3 py-2 hidden lg:block"
              >
                Board
              </button>
              {featureEnabled('objectives') && (
                <button
                  type="button"
                  onClick={() => onSwitchView('objectives')}
                  className="text-sm btn-ghost px-3 py-2 hidden lg:block"
                >
                  Objectives
                </button>
              )}
            </>
          )}
          <button
            type="button"
            onClick={handleLogout}
            className="text-sm btn-ghost px-3 py-2"
          >
            Log out
          </button>
        </header>

        <MobileAgentTabs
          agents={agents}
          activeAgentId={activeAgentId}
          onSelectAgent={handleSelectAgent}
          unreadAgentIds={unreadAgentIds}
        />

        <div
          ref={messagesScrollRef}
          onScroll={handleMessagesScroll}
          className="flex-1 min-h-0 overflow-y-auto overscroll-contain scrollbar-thin"
        >
          <div className="max-w-3xl mx-auto w-full px-4 py-6 space-y-5">
            {messages.length === 0 && !showTyping && (
              <div className="text-center py-12 sm:py-20 px-4">
                <div className="inline-flex items-center justify-center w-16 h-16 rounded-xl bg-accent-muted border border-accent/20 mb-5 text-3xl shadow-soft">
                  {activeAgent.icon}
                </div>
                <p className="text-xl font-semibold text-text mb-2">Chat with {activeAgent.name}</p>
                <p className="text-sm text-muted max-w-md mx-auto leading-relaxed">
                  Ask questions, request reports, or delegate tasks across your AI team.
                </p>
                {hasOlder && (
                  <button
                    type="button"
                    disabled={loadingLatest || !threadId}
                    onClick={loadLatestMessages}
                    className="mt-6 text-sm btn-primary min-h-[44px] px-4 disabled:opacity-50"
                  >
                    Get 5 latest messages
                  </button>
                )}
                <StarterPrompts
                  disabled={sending || !threadId}
                  onSelect={(prompt) => handleSend(prompt)}
                />
              </div>
            )}
            {messages.map((m) => (
              <MessageBubble
                key={m.message_id}
                message={m}
                agentIcon={activeAgent.icon}
                onProposalResolved={refreshMessages}
                threadId={threadId}
              />
            ))}
            <div ref={bottomRef} />
          </div>
        </div>

        <ChatComposer
          agentName={activeAgent.name}
          agentIcon={activeAgent.icon}
          threadId={threadId}
          sending={sending}
          showTyping={showTyping}
          prefill={composerPrefill}
          onSend={handleSend}
        />
      </main>

      <ActivityFeed
        events={events}
        open={activityOpen}
        onClose={() => setActivityOpen(false)}
        onOpenBoard={onOpenBoard}
      />
    </div>
  )
}
