/** Share-on-X intent helpers for settled assistant messages that mention a PR. */

export const BIGAS_PUBLIC_REPO_URL = 'https://github.com/mckort/bigas'

const GITHUB_PR_PATTERN =
  'https?:\\/\\/(?:www\\.)?github\\.com\\/[A-Za-z0-9_.-]+\\/[A-Za-z0-9_.-]+\\/pull\\/\\d+'

export const GITHUB_PR_RE = new RegExp(GITHUB_PR_PATTERN, 'gi')

const BIGAS_PUBLIC_PR_RE =
  /^https:\/\/(?:www\.)?github\.com\/mckort\/bigas\/pull\/\d+$/i

const BLOCKED_STATUSES = new Set([
  'in_progress',
  'error',
  'failed',
  'rejected',
  'cancelled',
  'canceled',
])

const BARE_URL_RE = /^https?:\/\/\S+$/i

function stripGithubPrUrls(text) {
  return String(text || '').replace(new RegExp(GITHUB_PR_PATTERN, 'gi'), ' ')
}

export function findGithubPrUrl(message) {
  const meta = message?.metadata || {}
  const fromMeta = String(meta.pr_url || '').trim()
  if (fromMeta) {
    const single = new RegExp(`^${GITHUB_PR_PATTERN}/?$`, 'i')
    if (single.test(fromMeta)) {
      return fromMeta.replace(/\/$/, '')
    }
  }
  const content = String(message?.content || '')
  const match = content.match(GITHUB_PR_RE)
  return match ? match[0].replace(/\/$/, '') : null
}

export function shareIntentLinkUrl(prUrl) {
  const normalized = (prUrl || '').replace(/\/$/, '')
  if (normalized && BIGAS_PUBLIC_PR_RE.test(normalized)) {
    return normalized
  }
  return BIGAS_PUBLIC_REPO_URL
}

export function stripMarkdownForShareTitle(line) {
  return (line || '')
    .replace(/^#+\s*/, '')
    .replace(/^\s*[-*+]\s+/, '')
    .replace(/^\s*\d+[.)]\s+/, '')
    .replace(/\*\*/g, '')
    .replace(/\*/g, '')
    .replace(/(^|[\s([{])_{1,2}([^_\n]+?)_{1,2}(?=$|[\s)\]}.,!?:;])/g, '$1$2')
    .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
    .replace(/^["']|["']$/g, '')
    .replace(/[.!?]+$/, '')
    .trim()
}

export function shareTaskTitle(content, maxLen = 90) {
  const lines = String(content || '').split('\n')
  for (const raw of lines) {
    const trimmed = raw.trim()
    if (!trimmed || BARE_URL_RE.test(trimmed)) continue
    const line = stripGithubPrUrls(stripMarkdownForShareTitle(trimmed))
      .replace(/\s{2,}/g, ' ')
      .trim()
    if (!line || BARE_URL_RE.test(line)) continue
    return line.length > maxLen ? `${line.slice(0, maxLen - 1).trim()}…` : line
  }
  return 'my latest update'
}

export function buildXShareTweetText(message) {
  const title = shareTaskTitle(message?.content)
  return `Just shipped with my virtual AI team on @bigasmyaiteam: "${title}"! 🚀`
}

export function buildXIntentUrl(message) {
  const prUrl = findGithubPrUrl(message)
  const intentUrl = shareIntentLinkUrl(prUrl)
  const text = buildXShareTweetText(message)
  const params = new URLSearchParams({
    text,
    url: intentUrl,
  })
  return `https://x.com/intent/tweet?${params.toString()}`
}

export function isShareablePrMessage(message) {
  if (!message || message.role !== 'assistant') return false

  const meta = message.metadata || {}
  const status = meta.status || message.status
  if (status && BLOCKED_STATUSES.has(status)) return false
  if (meta.pipeline) return false
  if (meta.source === 'email') return false
  if (meta.type === 'handoff') return false
  if (meta.type === 'action_proposal' && meta.status !== 'approved') return false

  return Boolean(findGithubPrUrl(message))
}