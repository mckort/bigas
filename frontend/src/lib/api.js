const TOKEN_KEY = 'bigas_chat_token'
let csrfToken = ''

export function getToken() {
  return localStorage.getItem(TOKEN_KEY) || ''
}

export function setToken(token) {
  if (token) localStorage.setItem(TOKEN_KEY, token)
  else localStorage.removeItem(TOKEN_KEY)
}

export function getCsrfToken() {
  return csrfToken
}

export function setCsrfToken(token) {
  csrfToken = token || ''
}

function browserAuthHeaders(headers = {}, { csrf = false } = {}) {
  const next = { ...headers }
  const token = getToken()
  if (token && !next.Authorization) next.Authorization = `Bearer ${token}`
  if (csrf && csrfToken && !next['X-CSRF-Token']) next['X-CSRF-Token'] = csrfToken
  return next
}

export async function apiFetch(path, options = {}) {
  const token = getToken()
  const headers = {
    'Content-Type': 'application/json',
    ...(options.headers || {}),
  }
  if (token) headers.Authorization = `Bearer ${token}`
  const method = String(options.method || 'GET').toUpperCase()
  if (
    csrfToken &&
    !headers['X-CSRF-Token'] &&
    ['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)
  ) {
    headers['X-CSRF-Token'] = csrfToken
  }

  const res = await fetch(path, { ...options, headers, credentials: 'include' })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) {
    const detailMsg = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail)
    throw new Error(data.error || detailMsg || `Request failed (${res.status})`)
  }
  return data
}

export async function fetchAuthConfig() {
  return apiFetch('/api/auth/config')
}

export async function verifyAuth() {
  return apiFetch('/api/auth/verify', { method: 'POST' })
}

export async function fetchAgents() {
  return apiFetch('/api/agents')
}

export async function fetchChatProjects() {
  return apiFetch('/api/chat/projects')
}

export async function updateAgent(agentId, payload) {
  return apiFetch(`/api/agents/${agentId}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

export async function createThread(agentId) {
  return apiFetch('/api/chat/threads', {
    method: 'POST',
    body: JSON.stringify({ agent_id: agentId }),
  })
}

export async function fetchThreads() {
  return apiFetch('/api/chat/threads')
}

export async function fetchMessages(threadId, since) {
  const params = new URLSearchParams()
  if (since && typeof since === 'object') {
    if (since.since) params.set('since', since.since)
    if (since.latest) params.set('latest', String(since.latest))
  } else if (since) {
    params.set('since', since)
  }
  const qs = params.toString() ? `?${params}` : ''
  return apiFetch(`/api/chat/threads/${threadId}/messages${qs}`)
}

export async function sendMessage(threadId, content, clientId, files) {
  const list = Array.from(files || []).filter(Boolean)
  if (!list.length) {
    const body = { content }
    if (clientId) body.client_id = clientId
    return apiFetch(`/api/chat/threads/${threadId}/messages`, {
      method: 'POST',
      body: JSON.stringify(body),
    })
  }
  const headers = browserAuthHeaders({}, { csrf: true })
  const form = new FormData()
  form.append('content', content || '')
  if (clientId) form.append('client_id', clientId)
  for (const file of list) {
    form.append('file', file)
  }
  const res = await fetch(`/api/chat/threads/${threadId}/messages`, {
    method: 'POST',
    headers,
    body: form,
    credentials: 'include',
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) {
    throw new Error(data.error || `Request failed (${res.status})`)
  }
  return data
}

export async function fetchChatAttachmentBlob(threadId, attachmentId) {
  const token = getToken()
  const headers = {}
  if (token) headers.Authorization = `Bearer ${token}`
  const res = await fetch(
    `/api/chat/threads/${threadId}/attachments/${attachmentId}`,
    { headers },
  )
  if (!res.ok) {
    const data = await res.json().catch(() => ({}))
    throw new Error(data.error || `Request failed (${res.status})`)
  }
  return res.blob()
}

export async function pollDeployPostcheck(threadId, since) {
  const body = since ? { since } : {}
  return apiFetch(`/api/chat/threads/${threadId}/deploy-poll`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export async function fetchFeed(since) {
  const qs = since ? `?since=${encodeURIComponent(since)}` : ''
  return apiFetch(`/api/feed${qs}`)
}

export async function approveProposal(proposalId, messageId, actionId, extra = {}) {
  return apiFetch(`/api/v1/chat/proposals/${encodeURIComponent(proposalId)}/approve`, {
    method: 'POST',
    body: JSON.stringify({ message_id: messageId, action_id: actionId, ...extra }),
  })
}

export async function rejectProposal(proposalId, messageId) {
  return apiFetch(`/api/v1/chat/proposals/${encodeURIComponent(proposalId)}/reject`, {
    method: 'POST',
    body: JSON.stringify({ message_id: messageId }),
  })
}

export async function transitionJiraIssue(issueKey) {
  return apiFetch('/api/jira/transition', {
    method: 'POST',
    body: JSON.stringify({ issue_key: issueKey }),
  })
}

export async function fetchBoards() {
  return apiFetch('/api/boards')
}

export async function createBoard(payload) {
  return apiFetch('/api/boards', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function deleteBoard(boardId) {
  return apiFetch(`/api/boards/${boardId}`, { method: 'DELETE' })
}

export async function fetchBoardTickets(boardId, { updatedSince } = {}) {
  const qs = updatedSince ? `?updated_since=${encodeURIComponent(updatedSince)}` : ''
  return apiFetch(`/api/boards/${boardId}/tickets${qs}`)
}

export async function createTicket(boardId, payload) {
  return apiFetch(`/api/boards/${boardId}/tickets`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function fetchTicketByKey(key) {
  return apiFetch(`/api/tickets/by-key/${encodeURIComponent(key)}`)
}

export async function releaseTicketClaim(key, { force = true } = {}) {
  return apiFetch(`/api/tickets/by-key/${encodeURIComponent(key)}/release-claim`, {
    method: 'POST',
    body: JSON.stringify({ force }),
  })
}

export async function fetchTicket(ticketId) {
  return apiFetch(`/api/tickets/${ticketId}`)
}

export async function addTicketComment(ticketId, body) {
  return apiFetch(`/api/tickets/${ticketId}/comments`, {
    method: 'POST',
    body: JSON.stringify({ body }),
  })
}

export async function uploadTicketAttachment(ticketId, file) {
  const headers = browserAuthHeaders({}, { csrf: true })
  const form = new FormData()
  form.append('file', file)
  const res = await fetch(`/api/tickets/${ticketId}/attachments`, {
    method: 'POST',
    headers,
    body: form,
    credentials: 'include',
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) {
    throw new Error(data.error || `Request failed (${res.status})`)
  }
  return data
}

export async function deleteTicketAttachment(ticketId, attachmentId) {
  return apiFetch(`/api/tickets/${ticketId}/attachments/${attachmentId}`, {
    method: 'DELETE',
  })
}

export async function fetchTicketAttachmentBlob(ticketId, attachmentId) {
  const token = getToken()
  const headers = {}
  if (token) headers.Authorization = `Bearer ${token}`
  const res = await fetch(`/api/tickets/${ticketId}/attachments/${attachmentId}`, { headers })
  if (!res.ok) {
    const data = await res.json().catch(() => ({}))
    throw new Error(data.error || `Request failed (${res.status})`)
  }
  return res.blob()
}

export async function updateTicket(ticketId, payload) {
  return apiFetch(`/api/tickets/${ticketId}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

export async function deleteTicket(ticketId, { deleteChildren } = {}) {
  const qs = deleteChildren ? '?delete_children=true' : ''
  return apiFetch(`/api/tickets/${ticketId}${qs}`, { method: 'DELETE' })
}

export async function syncBoardFromJira(boardId) {
  const headers = browserAuthHeaders(
    { 'Content-Type': 'application/json' },
    { csrf: true },
  )

  const res = await fetch(`/api/boards/${boardId}/sync-jira`, {
    method: 'POST',
    headers,
    credentials: 'include',
  })
  const data = await res.json().catch(() => ({}))
  if (res.status === 409) {
    return { ok: false, status: 'running', error: data.error }
  }
  if (!res.ok) {
    throw new Error(data.error || `Request failed (${res.status})`)
  }
  return data
}

export async function fetchBoardJiraSyncStatus(boardId) {
  return apiFetch(`/api/boards/${boardId}/jira-sync-status`)
}

export async function fetchObjectives() {
  return apiFetch('/api/objectives')
}

export async function evaluateObjective(ticketId) {
  return apiFetch(`/api/objectives/${encodeURIComponent(ticketId)}/evaluate`, {
    method: 'POST',
    body: JSON.stringify({}),
  })
}

export async function seedOkrDemo(force = false) {
  return apiFetch('/api/objectives/demo', {
    method: 'POST',
    body: JSON.stringify({ force }),
  })
}

export async function fetchProjectReleases(projectKey) {
  return apiFetch(`/api/projects/${encodeURIComponent(projectKey)}/releases`)
}

export async function createProjectRelease(projectKey, payload) {
  return apiFetch(`/api/projects/${encodeURIComponent(projectKey)}/releases`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function deleteProjectRelease(projectKey, releaseId) {
  return apiFetch(
    `/api/projects/${encodeURIComponent(projectKey)}/releases/${encodeURIComponent(releaseId)}`,
    { method: 'DELETE' },
  )
}

export async function updateProjectRelease(projectKey, releaseId, payload) {
  return apiFetch(
    `/api/projects/${encodeURIComponent(projectKey)}/releases/${encodeURIComponent(releaseId)}`,
    { method: 'PUT', body: JSON.stringify(payload) },
  )
}

export async function shipProjectRelease(projectKey, releaseId, payload = {}) {
  return apiFetch(
    `/api/projects/${encodeURIComponent(projectKey)}/releases/${encodeURIComponent(releaseId)}/ship`,
    { method: 'POST', body: JSON.stringify(payload) },
  )
}

export async function markProjectReleaseReleased(projectKey, releaseId, payload = {}) {
  return apiFetch(
    `/api/projects/${encodeURIComponent(projectKey)}/releases/${encodeURIComponent(releaseId)}/mark-released`,
    { method: 'POST', body: JSON.stringify(payload) },
  )
}

export async function fetchOutboundEmailEnabled() {
  return apiFetch('/api/outbound-email/enabled')
}

export async function fetchBoardEmailSettings(boardId) {
  return apiFetch(`/api/boards/${boardId}/email-settings`)
}

export async function saveBoardEmailSettings(boardId, settings) {
  return apiFetch(`/api/boards/${boardId}/email-settings`, {
    method: 'PUT',
    body: JSON.stringify(settings),
  })
}

export async function testBoardEmailSettings(boardId) {
  return apiFetch(`/api/boards/${boardId}/email-settings/test`, { method: 'POST' })
}

export async function fetchBoardRecipients(boardId) {
  return apiFetch(`/api/boards/${boardId}/recipients`)
}

export async function uploadBoardRecipients(boardId, file, replace = true) {
  const headers = browserAuthHeaders({}, { csrf: true })
  const form = new FormData()
  form.append('file', file)
  const qs = replace ? '?replace=true' : ''
  const res = await fetch(`/api/boards/${boardId}/recipients${qs}`, {
    method: 'POST',
    headers,
    body: form,
    credentials: 'include',
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`)
  return data
}

export async function fetchBoardEmailDraft(boardId) {
  return apiFetch(`/api/boards/${boardId}/email-draft`)
}

export async function saveBoardEmailDraft(boardId, payload) {
  return apiFetch(`/api/boards/${boardId}/email-draft`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

export async function generateBoardEmailDraft(boardId, payload) {
  return apiFetch(`/api/boards/${boardId}/email-draft/generate`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function previewBoardCampaign(boardId, payload) {
  return apiFetch(`/api/boards/${boardId}/campaigns/preview`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function sendBoardCampaign(boardId, payload) {
  return apiFetch(`/api/boards/${boardId}/campaigns/send`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function fetchBoardCampaign(boardId, campaignId) {
  return apiFetch(`/api/boards/${boardId}/campaigns/${campaignId}`)
}

function throwIfAborted(signal) {
  if (signal?.aborted) {
    throw new DOMException('Aborted', 'AbortError')
  }
}

function delayMsWithAbort(ms, signal) {
  if (!signal) {
    return new Promise((resolve) => setTimeout(resolve, ms))
  }
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new DOMException('Aborted', 'AbortError'))
      return
    }
    let timer
    const onAbort = () => {
      clearTimeout(timer)
      signal.removeEventListener('abort', onAbort)
      reject(new DOMException('Aborted', 'AbortError'))
    }
    timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    signal.addEventListener('abort', onAbort)
  })
}

export async function pollBoardCampaign(
  boardId,
  campaignId,
  { attempts = 2400, delayMs = 1000, onUpdate, signal } = {},
) {
  let latest = null
  for (let i = 0; i < attempts; i += 1) {
    throwIfAborted(signal)
    latest = await fetchBoardCampaign(boardId, campaignId)
    throwIfAborted(signal)
    if (onUpdate) onUpdate(latest)
    const status = latest.campaign?.status
    if (status && !['pending', 'in_progress'].includes(status)) {
      return latest
    }
    await delayMsWithAbort(delayMs, signal)
  }
  return latest
}

export async function fetchCockpit(part = '', { refreshGoals = false } = {}) {
  const params = new URLSearchParams()
  const value = String(part || '').trim()
  if (value && value !== 'all') params.set('part', value)
  if (refreshGoals) params.set('refresh_goals', '1')
  const qs = params.toString()
  return apiFetch(`/api/cockpit${qs ? `?${qs}` : ''}`)
}

/** Git compare for Ship → Next deploy (merge into ship; does not wait on the board). */
export async function fetchCockpitFreshness() {
  return apiFetch('/api/cockpit?part=freshness')
}

export async function signOffTickets(ticketIds) {
  return apiFetch('/api/cockpit/sign-off', {
    method: 'POST',
    body: JSON.stringify({ ticket_ids: ticketIds }),
  })
}

export async function fetchCockpitMoney({ refresh = false, signal } = {}) {
  return apiFetch(`/api/cockpit/money${refresh ? '?refresh=1' : ''}`, { signal })
}

export async function fetchCockpitAgents({ days = 7, signal } = {}) {
  const params = new URLSearchParams()
  if (days != null) params.set('days', String(days))
  const qs = params.toString()
  return apiFetch(`/api/cockpit/agents${qs ? `?${qs}` : ''}`, { signal })
}

export async function fetchCockpitShipped({ days = 7, signal } = {}) {
  const params = new URLSearchParams()
  if (days != null) params.set('days', String(days))
  const qs = params.toString()
  return apiFetch(`/api/cockpit/shipped${qs ? `?${qs}` : ''}`, { signal })
}

export async function fetchCockpitHeartbeats() {
  return apiFetch('/api/cockpit/heartbeats')
}

export async function toggleCockpitHeartbeat(jobId, enabled) {
  return apiFetch(`/api/cockpit/heartbeats/${encodeURIComponent(jobId)}/toggle`, {
    method: 'POST',
    body: JSON.stringify({ enabled }),
  })
}

export async function fetchCockpitMarketing() {
  return apiFetch('/api/cockpit/marketing')
}

export async function fetchSocialPostsSummary() {
  return apiFetch('/api/social-posts/summary')
}

export async function fetchSocialPosts({ projectKey = '', channel = '', status = '', ensureCatalog = false } = {}) {
  const params = new URLSearchParams()
  if (projectKey) params.set('project_key', projectKey)
  if (channel) params.set('channel', channel)
  if (status) params.set('status', status)
  if (ensureCatalog) params.set('ensure_catalog', '1')
  const qs = params.toString()
  return apiFetch(`/api/social-posts${qs ? `?${qs}` : ''}`)
}

export async function fetchSocialPostsSchedule(projectKey, channel = 'x') {
  const params = new URLSearchParams({ project_key: projectKey, channel })
  return apiFetch(`/api/social-posts/schedule?${params}`)
}

export async function updateSocialPostsSchedule(projectKey, cadence, channel = 'x') {
  return apiFetch('/api/social-posts/schedule', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_key: projectKey, channel, cadence }),
  })
}

export async function seedSocialPosts(series = 'ai-team-tips', { force = false } = {}) {
  return apiFetch('/api/social-posts/seed', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ series, force }),
  })
}

export async function patchSocialPost(postId, body) {
  return apiFetch(`/api/social-posts/${encodeURIComponent(postId)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

export async function uploadSocialPostImage(postId, file, { altText = '' } = {}) {
  const headers = browserAuthHeaders({}, { csrf: true })
  const form = new FormData()
  form.append('file', file)
  const description = String(altText || '').trim()
  if (description) form.append('alt_text', description)
  const res = await fetch(`/api/social-posts/${encodeURIComponent(postId)}/images`, {
    method: 'POST',
    headers,
    body: form,
    credentials: 'include',
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) {
    throw new Error(data.error || `Request failed (${res.status})`)
  }
  return data
}

export async function deleteSocialPostImage(postId, imageId) {
  return apiFetch(
    `/api/social-posts/${encodeURIComponent(postId)}/images/${encodeURIComponent(imageId)}`,
    { method: 'DELETE' },
  )
}

export async function fetchSocialPostImageBlob(postId, imageId) {
  const token = getToken()
  const headers = {}
  if (token) headers.Authorization = `Bearer ${token}`
  const res = await fetch(
    `/api/social-posts/${encodeURIComponent(postId)}/images/${encodeURIComponent(imageId)}`,
    { headers },
  )
  if (!res.ok) {
    const data = await res.json().catch(() => ({}))
    throw new Error(data.error || `Request failed (${res.status})`)
  }
  return res.blob()
}

export async function fetchProductionPlan(projectKey, version = '') {
  const qs = version ? `?version=${encodeURIComponent(version)}` : ''
  return apiFetch(`/api/projects/${encodeURIComponent(projectKey)}/production${qs}`)
}

export async function goToProduction(projectKey, version) {
  return apiFetch(`/api/projects/${encodeURIComponent(projectKey)}/production`, {
    method: 'POST',
    body: JSON.stringify({ version }),
  })
}

export async function backToDevelopment(projectKey) {
  return apiFetch(`/api/projects/${encodeURIComponent(projectKey)}/production`, { method: 'DELETE' })
}

// Agent gateway (outside agents such as Grok)
export async function fetchGateway() {
  return apiFetch('/api/gateway')
}

export async function connectGatewayAgent(name, level, extra = {}) {
  return apiFetch('/api/gateway/agents', {
    method: 'POST',
    body: JSON.stringify({ name, level, ...extra }),
  })
}

export async function fetchGatewayAgent(agentId) {
  return apiFetch(`/api/gateway/agents/${encodeURIComponent(agentId)}`)
}

export async function updateGatewayAgent(agentId, payload) {
  return apiFetch(`/api/gateway/agents/${encodeURIComponent(agentId)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}

export async function removeGatewayAgent(agentId) {
  return apiFetch(`/api/gateway/agents/${encodeURIComponent(agentId)}`, { method: 'DELETE' })
}

export async function newGatewayToken(agentId) {
  return apiFetch(`/api/gateway/agents/${encodeURIComponent(agentId)}/token`, { method: 'POST' })
}

export async function pauseGateway(paused) {
  return apiFetch('/api/gateway/pause', { method: 'POST', body: JSON.stringify({ paused }) })
}

export async function approveGatewayRequest(approvalId) {
  return apiFetch(`/api/gateway/approvals/${encodeURIComponent(approvalId)}/approve`, { method: 'POST' })
}

export async function denyGatewayRequest(approvalId, note = '') {
  return apiFetch(`/api/gateway/approvals/${encodeURIComponent(approvalId)}/deny`, {
    method: 'POST',
    body: JSON.stringify({ note }),
  })
}

export async function fetchGatewayAudit({
  agent_id,
  decision,
  exec_status,
  project_key,
  service,
  since,
  until,
  limit = 50,
  cursor,
  signal,
} = {}) {
  const params = new URLSearchParams()
  if (agent_id) params.set('agent_id', agent_id)
  if (decision) params.set('decision', decision)
  if (exec_status) params.set('exec_status', exec_status)
  if (project_key) params.set('project_key', project_key)
  if (service) params.set('service', service)
  if (since != null) params.set('since', String(since))
  if (until != null) params.set('until', String(until))
  if (limit) params.set('limit', String(limit))
  if (cursor) params.set('cursor', cursor)
  const qs = params.toString()
  return apiFetch(`/api/gateway/audit${qs ? `?${qs}` : ''}`, { signal })
}

export async function fetchAgentRuns({ agent, card_id, outcome, limit = 50, cursor, signal } = {}) {
  const params = new URLSearchParams()
  if (agent) params.set('agent', agent)
  if (card_id) params.set('card_id', card_id)
  if (outcome) params.set('outcome', outcome)
  if (limit) params.set('limit', String(limit))
  if (cursor) params.set('cursor', cursor)
  const qs = params.toString()
  return apiFetch(`/api/agent-runs${qs ? `?${qs}` : ''}`, { signal })
}

export async function fetchTicketAgentRuns(issueKey, { limit = 20 } = {}) {
  const params = new URLSearchParams()
  if (limit) params.set('limit', String(limit))
  const qs = params.toString()
  return apiFetch(`/api/tickets/by-key/${encodeURIComponent(issueKey)}/agent-runs${qs ? `?${qs}` : ''}`)
}
