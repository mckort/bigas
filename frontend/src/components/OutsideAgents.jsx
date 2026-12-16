import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  approveGatewayRequest,
  connectGatewayAgent,
  denyGatewayRequest,
  fetchGateway,
  fetchGatewayAgent,
  newGatewayToken,
  pauseGateway,
  removeGatewayAgent,
  updateGatewayAgent,
} from '../lib/api'

// Outside agents (Grok and other MCP clients) and their approval requests.
// Renders nothing when the gateway is off, so installs without it see no change.

const REFRESH_MS = 30000

function ago(ts) {
  if (!ts) return 'never'
  const s = Math.max(0, Math.round(Date.now() / 1000 - ts))
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  if (s < 86400) return `${Math.round(s / 3600)} h ago`
  return `${Math.round(s / 86400)} d ago`
}

function inTime(ts) {
  if (!ts) return ''
  const s = Math.round(ts - Date.now() / 1000)
  if (s <= 0) return 'expired'
  if (s < 3600) return `expires in ${Math.max(1, Math.round(s / 60))} min`
  return `expires in ${Math.round(s / 3600)} h`
}

const LEVEL_STYLE = {
  look: 'bg-sky-500/15 text-sky-700 dark:text-sky-300',
  propose: 'bg-violet-500/15 text-violet-700 dark:text-violet-300',
  operate: 'bg-amber-500/15 text-amber-700 dark:text-amber-300',
}

function LevelTag({ level, label }) {
  return (
    <span className={`text-[11px] font-semibold rounded px-1.5 py-px ${LEVEL_STYLE[level] || 'bg-surface-muted text-muted'}`}>
      {label || level}
    </span>
  )
}

function CopyButton({ text, label = 'Copy' }) {
  const [done, setDone] = useState(false)
  return (
    <button
      type="button"
      className="btn-secondary text-xs px-2.5 py-1 min-h-[32px]"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text)
          setDone(true)
          setTimeout(() => setDone(false), 1500)
        } catch {
          setDone(false)
        }
      }}
    >
      {done ? 'Copied' : label}
    </button>
  )
}

function LevelPicker({ levels, value, onChange, name }) {
  return (
    <fieldset className="space-y-2">
      <legend className="text-sm font-medium mb-1">Access level</legend>
      {levels.map((lvl) => (
        <label
          key={lvl.id}
          className={`flex gap-3 items-start border rounded-xl p-3 cursor-pointer ${
            value === lvl.id ? 'border-accent/50 ring-2 ring-accent/10' : 'border-border'
          }`}
        >
          <input
            type="radio"
            name={name}
            value={lvl.id}
            checked={value === lvl.id}
            onChange={() => onChange(lvl.id)}
            className="mt-1"
          />
          <span>
            <span className="font-semibold">{lvl.label}</span>
            <span className="block text-xs text-muted mt-0.5">{lvl.summary}</span>
          </span>
        </label>
      ))}
    </fieldset>
  )
}

function TokenAndSetup({ token, instructions }) {
  const [pick, setPick] = useState(instructions?.[0]?.id || '')
  const current = (instructions || []).find((i) => i.id === pick) || instructions?.[0]
  return (
    <div className="space-y-3">
      <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-3">
        <p className="text-sm font-semibold">Copy the token now</p>
        <p className="text-xs text-muted">
          Bigas shows it once. Put it in <b>this outside agent&apos;s</b> secrets (Grok Bot, a limited MCP client), not in chat.
          Your own Cursor Desktop should keep using your <b>owner access key</b> — not this token — or claims will show up as this agent.
        </p>
        <div className="flex gap-2 items-center mt-2">
          <code className="text-xs break-all flex-1 bg-bg rounded px-2 py-1.5 border border-border">{token}</code>
          <CopyButton text={token} />
        </div>
      </div>
      {current && (
        <div>
          <div className="flex items-center gap-2 mb-1.5">
            <label className="text-sm font-medium" htmlFor="gw-setup-client">
              Set up in
            </label>
            <select
              id="gw-setup-client"
              className="input-field min-h-[36px] py-1 text-sm w-auto"
              value={current.id}
              onChange={(e) => setPick(e.target.value)}
            >
              {instructions.map((i) => (
                <option key={i.id} value={i.id}>
                  {i.label}
                </option>
              ))}
            </select>
            <div className="ml-auto">
              <CopyButton text={current.code} />
            </div>
          </div>
          {current.note ? <p className="text-xs text-muted mb-1.5">{current.note}</p> : null}
          <pre className="text-xs bg-bg border border-border rounded-lg p-3 whitespace-pre-wrap break-all">{current.code}</pre>
          <p className="text-xs text-muted mt-2">
            Then ask the agent to call <code>gateway_whoami</code>. It answers with what it may do.
          </p>
        </div>
      )}
    </div>
  )
}

function PolicyModePicker({ value, options, onChange, ariaLabel }) {
  return (
    <select
      className="input-field min-h-[36px] py-1 text-xs w-full max-w-[7.5rem]"
      value={value}
      aria-label={ariaLabel}
      onChange={(e) => onChange(e.target.value)}
    >
      {options.map((opt) => (
        <option key={opt.value} value={opt.value}>
          {opt.label}
        </option>
      ))}
    </select>
  )
}

const PROJECT_MODE_OPTS = [
  { value: 'off', label: 'Off' },
  { value: 'look', label: 'Look' },
  { value: 'propose', label: 'Propose' },
  { value: 'operate', label: 'Operate' },
]

const SERVICE_MODE_OPTS = [
  { value: 'off', label: 'Off' },
  { value: 'read', label: 'Read' },
  { value: 'write', label: 'Write' },
]

const OUTBOUND_MODE_OPTS = [
  { value: 'off', label: 'Off' },
  { value: 'approve', label: 'Needs you' },
  { value: 'auto', label: 'Auto' },
]

const EMPTY_POLICY = {}

function AgentPolicyEditor({ catalog, projects, services, outbound, level, busy, onSave }) {
  const keys = catalog?.projects || []
  const serviceRows = catalog?.services || []
  const channelRows = catalog?.outbound_channels || []
  const [draftProjects, setDraftProjects] = useState(() => ({ ...(projects || {}) }))
  const [draftServices, setDraftServices] = useState(() => ({ ...(services || {}) }))
  const [draftOutbound, setDraftOutbound] = useState(() => ({ ...(outbound || {}) }))
  const [showServices, setShowServices] = useState(false)
  const [dirty, setDirty] = useState(false)

  useEffect(() => {
    setDraftProjects({ ...(projects || {}) })
    setDraftServices({ ...(services || {}) })
    setDraftOutbound({ ...(outbound || {}) })
    setDirty(false)
  }, [projects, services, outbound])

  const operateKeys = keys.filter((key) => (draftProjects[key] || 'off') === 'operate')

  const setProject = (key, mode) => {
    setDraftProjects((prev) => {
      const next = { ...prev }
      if (mode === 'off') delete next[key]
      else next[key] = mode
      return next
    })
    if (mode !== 'operate') {
      setDraftOutbound((prev) => {
        if (!prev[key]) return prev
        const next = { ...prev }
        delete next[key]
        return next
      })
    }
    setDirty(true)
  }

  const setService = (id, mode) => {
    setDraftServices((prev) => ({ ...prev, [id]: mode }))
    setDirty(true)
  }

  const setOutboundChannel = (projectKey, channelId, mode, neverAuto, connected) => {
    let nextMode = mode
    if (!connected || (neverAuto && mode === 'auto')) nextMode = neverAuto && mode === 'auto' ? 'approve' : 'off'
    if (!connected) nextMode = 'off'
    setDraftOutbound((prev) => {
      const row = { ...(prev[projectKey] || {}) }
      if (nextMode === 'off') delete row[channelId]
      else row[channelId] = nextMode
      const next = { ...prev }
      if (Object.keys(row).length === 0) delete next[projectKey]
      else next[projectKey] = row
      return next
    })
    setDirty(true)
  }

  const applyPreset = useCallback(() => {
    onSave({ apply_level_preset: true, level })
    setDirty(false)
  }, [onSave, level])

  const save = useCallback(
    () =>
      onSave({
        projects: draftProjects,
        services: draftServices,
        outbound: draftOutbound,
        confirm_projects: true,
      }),
    [onSave, draftProjects, draftServices, draftOutbound],
  )

  return (
    <div className="space-y-4">
      <div>
        <div className="flex flex-wrap items-center gap-2 mb-2">
          <h4 className="text-sm font-medium">Projects this agent may touch</h4>
          <button type="button" className="btn-ghost text-xs min-h-[32px]" disabled={busy} onClick={applyPreset}>
            Apply {level} preset to services
          </button>
        </div>
        <p className="text-xs text-muted mb-2">
          Leave a project on Off to block tickets, GitHub, deploys, and GA for that key. Propose may
          launch Cursor implement; Operate adds deploys and live publish.
        </p>
        <ul className="grid grid-cols-1 sm:grid-cols-2 gap-2 max-h-64 overflow-y-auto pr-1">
          {keys.map((key) => (
            <li key={key} className="flex items-center justify-between gap-2 text-sm border border-border rounded-lg px-2 py-1.5">
              <code className="text-xs">{key}</code>
              <PolicyModePicker
                ariaLabel={`Project ${key}`}
                value={draftProjects[key] || 'off'}
                options={PROJECT_MODE_OPTS}
                onChange={(mode) => setProject(key, mode)}
              />
            </li>
          ))}
        </ul>
      </div>

      {operateKeys.length > 0 ? (
        <div>
          <h4 className="text-sm font-medium mb-1">External communication</h4>
          <p className="text-xs text-muted mb-2">
            Default Off. For each Operate project, choose Off, Needs you, or Auto per channel. Email
            is never Auto.
          </p>
          <ul className="space-y-3">
            {operateKeys.map((projectKey) => (
              <li key={projectKey} className="border border-border rounded-lg px-2.5 py-2">
                <p className="text-xs font-semibold mb-2">
                  <code>{projectKey}</code>
                </p>
                <ul className="space-y-1.5">
                  {channelRows.map((row) => {
                    const opts = OUTBOUND_MODE_OPTS.filter((o) => {
                      if (!row.connected && o.value !== 'off') return false
                      if (row.never_auto && o.value === 'auto') return false
                      if (Array.isArray(row.modes) && !row.modes.includes(o.value)) return false
                      return true
                    })
                    return (
                      <li key={row.id} className="flex items-center justify-between gap-2 text-sm">
                        <div className="min-w-0">
                          <span className="font-medium">{row.label}</span>
                          {!row.connected ? (
                            <span className="block text-[11px] text-muted">Not connected yet</span>
                          ) : null}
                        </div>
                        <PolicyModePicker
                          ariaLabel={`${projectKey} ${row.label}`}
                          value={(draftOutbound[projectKey] || {})[row.id] || 'off'}
                          options={opts}
                          onChange={(mode) =>
                            setOutboundChannel(projectKey, row.id, mode, row.never_auto, row.connected)
                          }
                        />
                      </li>
                    )
                  })}
                </ul>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <div>
        <button
          type="button"
          className="text-sm font-medium flex items-center gap-1"
          onClick={() => setShowServices((v) => !v)}
          aria-expanded={showServices}
        >
          {showServices ? '▾' : '▸'} Services
        </button>
        {showServices && (
          <ul className="mt-2 space-y-2 max-h-72 overflow-y-auto">
            {serviceRows.map((row) => (
              <li key={row.id} className="border border-border rounded-lg px-2.5 py-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="min-w-0">
                    <p className="text-sm font-medium">{row.label}</p>
                    {row.notes ? <p className="text-[11px] text-muted">{row.notes}</p> : null}
                  </div>
                  <PolicyModePicker
                    ariaLabel={row.label}
                    value={draftServices[row.id] || 'off'}
                    options={
                      row.write_available
                        ? SERVICE_MODE_OPTS
                        : SERVICE_MODE_OPTS.filter((o) => o.value !== 'write')
                    }
                    onChange={(mode) => setService(row.id, mode === 'write' && !row.write_available ? 'read' : mode)}
                  />
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
      {dirty ? (
        <button type="button" className="btn-secondary text-sm min-h-[44px] w-full sm:w-auto" disabled={busy} onClick={save}>
          Save projects and services
        </button>
      ) : null}
    </div>
  )
}

function ApprovalCard({ item, busy, onApprove, onDeny }) {
  const [denying, setDenying] = useState(false)
  const [note, setNote] = useState('')
  const [showArgs, setShowArgs] = useState(false)
  const args = item.arguments || {}
  const argCount = Object.keys(args).length
  return (
    <div className="border border-border rounded-xl p-3.5 bg-bg flex flex-col">
      <p className="text-sm">
        <b>{item.agent_name}</b> wants to run <code className="text-[13px]">{item.tool}</code>
      </p>
      {(item.project_key || item.service_label) && (
        <p className="text-[11px] text-muted mt-1 flex flex-wrap gap-1.5">
          {item.project_key ? (
            <span className="rounded bg-surface-muted px-1.5 py-px">Project {item.project_key}</span>
          ) : null}
          {item.service_label ? (
            <span className="rounded bg-surface-muted px-1.5 py-px">{item.service_label}</span>
          ) : null}
        </p>
      )}
      {item.intent && <p className="text-sm text-muted mt-1">“{item.intent}”</p>}
      <p className="text-xs text-muted mt-1">
        {ago(item.created_at)} · {inTime(item.expires_at)}
      </p>
      {argCount > 0 && (
        <button
          type="button"
          onClick={() => setShowArgs((v) => !v)}
          aria-expanded={showArgs}
          className="text-xs text-accent mt-2 self-start"
        >
          {showArgs ? 'Hide details' : `Show what it will send (${argCount})`}
        </button>
      )}
      {showArgs && (
        <pre className="text-xs bg-elevated border border-border rounded-lg p-2 mt-1 overflow-x-auto max-h-60">
          {JSON.stringify(args, null, 2)}
        </pre>
      )}
      {denying ? (
        <div className="mt-3 space-y-2">
          <input
            className="input-field text-sm min-h-[36px]"
            placeholder="Why not? (optional, the agent sees this)"
            value={note}
            onChange={(e) => setNote(e.target.value)}
            autoFocus
          />
          <div className="flex gap-1.5">
            <button
              type="button"
              disabled={busy}
              onClick={() => onDeny(item, note)}
              className="btn-secondary text-xs px-2.5 py-1 min-h-[32px]"
            >
              Deny
            </button>
            <button type="button" onClick={() => setDenying(false)} className="btn-ghost text-xs px-2.5 py-1 min-h-[32px]">
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <div className="flex gap-1.5 mt-3">
          <button
            type="button"
            disabled={busy}
            onClick={() => onApprove(item)}
            className="btn-accent text-xs px-3 py-1 min-h-[32px]"
          >
            {busy ? 'Running…' : 'Approve and run'}
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => setDenying(true)}
            className="btn-secondary text-xs px-2.5 py-1 min-h-[32px]"
          >
            Deny
          </button>
        </div>
      )}
    </div>
  )
}

function ConnectForm({ levels, catalog, onDone, showToast }) {
  const [name, setName] = useState('')
  const [level, setLevel] = useState('look')
  const [selectedProjects, setSelectedProjects] = useState([])
  const [customServices, setCustomServices] = useState(null)
  const [customOutbound, setCustomOutbound] = useState(null)
  const [showServices, setShowServices] = useState(false)
  const connectProjects = useMemo(
    () => Object.fromEntries(selectedProjects.map((k) => [k, level])),
    [selectedProjects, level],
  )
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState(null)

  if (result) {
    return (
      <div className="space-y-3">
        <p className="text-sm">
          <b>{result.agent.name}</b> is connected with <LevelTag level={result.agent.level} label={result.agent.level_label} />{' '}
          access.
        </p>
        <TokenAndSetup token={result.token} instructions={result.instructions} />
        <button type="button" className="btn-primary w-full" onClick={onDone}>
          Done
        </button>
      </div>
    )
  }

  return (
    <form
      className="space-y-4"
      onSubmit={async (e) => {
        e.preventDefault()
        setBusy(true)
        setError('')
        try {
          const res = await connectGatewayAgent(name, level, {
            projects: connectProjects,
            ...(customServices ? { services: customServices } : {}),
            ...(customOutbound ? { outbound: customOutbound } : {}),
          })
          setResult(res)
          showToast?.(`${res.agent.name} connected`)
        } catch (err) {
          setError(err.message)
        } finally {
          setBusy(false)
        }
      }}
    >
      <div>
        <label className="text-sm font-medium" htmlFor="gw-agent-name">
          Name
        </label>
        <input
          id="gw-agent-name"
          className="input-field mt-1"
          placeholder="grok-growth"
          value={name}
          onChange={(e) => setName(e.target.value)}
          required
          autoFocus
        />
        <p className="text-xs text-muted mt-1">
          A short name you will recognise in approvals and the activity log (example: <code>grok-growth</code> for Grok Bot).
        </p>
      </div>
      <LevelPicker levels={levels} value={level} onChange={setLevel} name="gw-new-level" />
      <p className="text-xs text-muted">
        Start low. You can raise the level later without a new token. This Connect flow is for Outside Agents only —
        Desktop Cursor and Claude with full access use your owner access key under Access, not this token.
      </p>
      <div>
        <p className="text-sm font-medium mb-1">Projects (optional)</p>
        <p className="text-xs text-muted mb-2">Default is none. Pick only what this agent should touch.</p>
        <ul className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-1.5 max-h-40 overflow-y-auto">
          {(catalog?.projects || []).map((key) => (
            <li key={key}>
              <label className="flex items-center gap-1.5 text-xs border border-border rounded-lg px-2 py-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={selectedProjects.includes(key)}
                  onChange={() =>
                    setSelectedProjects((prev) =>
                      prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key],
                    )
                  }
                />
                <span>{key}</span>
              </label>
            </li>
          ))}
        </ul>
      </div>
      <button
        type="button"
        className="text-xs text-accent"
        onClick={() => setShowServices((v) => !v)}
        aria-expanded={showServices}
      >
        {showServices ? 'Hide' : 'Customize'} services
      </button>
      {showServices && (
        <AgentPolicyEditor
          catalog={catalog}
          projects={connectProjects}
          services={customServices || EMPTY_POLICY}
          outbound={customOutbound || EMPTY_POLICY}
          level={level}
          busy={busy}
          onSave={(payload) => {
            if (payload.apply_level_preset) {
              setCustomServices(null)
              setCustomOutbound(null)
              return
            }
            if (payload.services) setCustomServices(payload.services)
            if (payload.outbound) setCustomOutbound(payload.outbound)
            if (payload.projects) setSelectedProjects(Object.keys(payload.projects || {}))
          }}
        />
      )}
      {error && <p className="text-sm text-red-600 dark:text-red-400">{error}</p>}
      <button type="submit" className="btn-primary w-full" disabled={busy || !name.trim()}>
        {busy ? 'Connecting…' : 'Connect'}
      </button>
    </form>
  )
}

function ToolGroup({ title, tools, open = false }) {
  const [show, setShow] = useState(open)
  return (
    <div className="mb-2">
      <button
        type="button"
        onClick={() => setShow((v) => !v)}
        aria-expanded={show}
        className="text-xs text-muted hover:text-text"
      >
        {show ? '▾' : '▸'} {title} ({tools.length})
      </button>
      {show && (
        <div className="flex flex-wrap gap-1 mt-1">
          {tools.length === 0 && <span className="text-xs text-muted">Nothing</span>}
          {tools.map((t) => (
            <code key={t} className="text-[11px] bg-surface-muted rounded px-1.5 py-px">
              {t}
            </code>
          ))}
        </div>
      )}
    </div>
  )
}

function pct(used, max) {
  if (max == null || max <= 0) return 0
  return Math.min(100, Math.round((Number(used) / Number(max)) * 100))
}

function formatUsd(value) {
  const n = Number(value)
  if (!Number.isFinite(n)) return '$0.00'
  return `$${n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
}

function BudgetBar({ label, used, max, currency, alwaysShow = false }) {
  if (max == null && !alwaysShow) return null
  if (max == null) {
    return (
      <li className="space-y-1">
        <div className="flex justify-between gap-2 text-xs">
          <span className="text-muted">{label}</span>
          <span className="tabular-nums text-muted">
            {used}
            {currency ? ` ${currency}` : ''} this month
          </span>
        </div>
      </li>
    )
  }
  const p = pct(used, max)
  const hot = p >= 80
  return (
    <li className="space-y-1">
      <div className="flex justify-between gap-2 text-xs">
        <span className="text-muted">{label}</span>
        <span className="tabular-nums text-muted">
          {used} / {max}
          {currency ? ` ${currency}` : ''}
        </span>
      </div>
      <div className="h-1.5 rounded-full bg-surface-muted overflow-hidden" aria-hidden>
        <div
          className={`h-full rounded-full ${hot ? 'bg-amber-500' : 'bg-accent'}`}
          style={{ width: `${p}%` }}
        />
      </div>
    </li>
  )
}

function AgentHeartbeatMonitor({ agent, busy, onSave }) {
  const [role, setRole] = useState(agent.role || '')
  const [intervalHours, setIntervalHours] = useState(() => {
    const sec = agent.heartbeat_interval_sec
    return sec != null && sec > 0 ? String(Math.round(sec / 3600)) : ''
  })

  useEffect(() => {
    setRole(agent.role || '')
    const sec = agent.heartbeat_interval_sec
    setIntervalHours(sec != null && sec > 0 ? String(Math.round(sec / 3600)) : '')
  }, [agent.id, agent.role, agent.heartbeat_interval_sec])

  const save = () => {
    const raw = intervalHours.trim()
    let heartbeat_interval_sec = null
    if (raw !== '') {
      const hours = Number.parseInt(raw, 10)
      if (!Number.isInteger(hours) || hours < 1) {
        return
      }
      heartbeat_interval_sec = hours * 3600
    }
    onSave({ role: role.trim(), heartbeat_interval_sec })
  }

  return (
    <div>
      <h4 className="text-sm font-medium mb-1">Cockpit heartbeat</h4>
      <p className="text-xs text-muted mb-2">
        Optional monitoring in Heartbeats and Needs you (warns after two missed intervals). Leave interval blank to
        disable.
      </p>
      <label className="block text-xs text-muted mb-1">What it does</label>
      <input
        type="text"
        className="input w-full mb-2 text-sm"
        placeholder="Checks Ready column for unclaimed cards"
        value={role}
        onChange={(e) => setRole(e.target.value)}
      />
      <label className="block text-xs text-muted mb-1">Expected poll (hours)</label>
      <input
        type="number"
        min="1"
        className="input w-full mb-2 text-sm"
        placeholder="4"
        value={intervalHours}
        onChange={(e) => setIntervalHours(e.target.value)}
      />
      <button type="button" disabled={busy} className="btn-secondary text-sm min-h-[44px]" onClick={save}>
        Save heartbeat
      </button>
    </div>
  )
}

function AgentMonthlyBudget({ agent, busy, onSave }) {
  const b = agent.budget || {}
  const limits = b.limits || {}
  const used = b.used || {}
  const [draft, setDraft] = useState({
    calls: limits.calls != null ? String(limits.calls) : '',
    operate: limits.operate != null ? String(limits.operate) : '',
    spend: limits.spend != null ? String(limits.spend) : '',
    currency: limits.currency || agent.budget_currency || 'SEK',
  })
  const [dirty, setDirty] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    setDraft({
      calls: limits.calls != null ? String(limits.calls) : '',
      operate: limits.operate != null ? String(limits.operate) : '',
      spend: limits.spend != null ? String(limits.spend) : '',
      currency: limits.currency || agent.budget_currency || 'SEK',
    })
    setDirty(false)
    setError('')
  }, [agent.id, limits.calls, limits.operate, limits.spend, limits.currency, agent.budget_currency])

  const save = () => {
    const payload = { budget_currency: draft.currency || 'SEK' }
    for (const [key, field] of [
      ['monthly_call_limit', 'calls'],
      ['monthly_operate_limit', 'operate'],
      ['monthly_spend_limit', 'spend'],
    ]) {
      const raw = (draft[field] ?? '').trim()
      if (raw === '') {
        payload[key] = null
        continue
      }
      const n = field === 'spend' ? Number(raw) : Number.parseInt(raw, 10)
      if (!Number.isFinite(n) || n < 0 || (field !== 'spend' && !Number.isInteger(n))) {
        setError(`${field} must be a valid number, 0 or more.`)
        return
      }
      payload[key] = n
    }
    setError('')
    onSave(payload)
  }

  return (
    <div>
      <h4 className="text-sm font-medium mb-1">Monthly budget</h4>
      <p className="text-xs text-muted mb-2">
        Off by default. Warns in Discord at 80% and auto-pauses at 100%. Call counts are always shown. Spend includes
        Bigas list-price LLM cost from tools this agent runs (converted to the budget currency). It does not include
        the agent’s own Grok/Cursor/Claude bill, or async Cursor cloud runs started later.
      </p>
      {agent.paused_by_budget ? (
        <p className="text-xs rounded-lg border border-amber-500/40 bg-amber-500/10 px-2 py-1.5 mb-2">
          Paused: monthly budget exhausted.
        </p>
      ) : null}
      <ul className="space-y-2 mb-3">
        <BudgetBar label="Tool calls" used={used.calls ?? 0} max={limits.calls} alwaysShow />
        <BudgetBar
          label="Operate-tier calls"
          used={used.operate ?? 0}
          max={limits.operate}
          alwaysShow={(used.operate ?? 0) > 0 || limits.operate != null}
        />
        <BudgetBar
          label="Bigas list-price"
          used={formatUsd(used.bigas_usd ?? 0)}
          max={null}
          alwaysShow
        />
        <BudgetBar label="Spend cap" used={used.spend ?? 0} max={limits.spend} currency={limits.currency} />
      </ul>
      <div className="grid gap-2 sm:grid-cols-2">
        <label className="text-xs">
          <span className="text-muted block mb-0.5">Monthly call cap</span>
          <input
            type="number"
            min={0}
            step={1}
            inputMode="numeric"
            className="input-field w-full min-h-[44px] text-sm"
            value={draft.calls}
            disabled={busy}
            onChange={(e) => {
              setDraft((d) => ({ ...d, calls: e.target.value }))
              setDirty(true)
            }}
          />
        </label>
        <label className="text-xs">
          <span className="text-muted block mb-0.5">Operate call cap</span>
          <input
            type="number"
            min={0}
            step={1}
            inputMode="numeric"
            className="input-field w-full min-h-[44px] text-sm"
            value={draft.operate}
            disabled={busy}
            onChange={(e) => {
              setDraft((d) => ({ ...d, operate: e.target.value }))
              setDirty(true)
            }}
          />
        </label>
        <label className="text-xs sm:col-span-2">
          <span className="text-muted block mb-0.5">Spend cap</span>
          <div className="flex flex-col sm:flex-row gap-2">
            <input
              type="number"
              min={0}
              step="any"
              inputMode="decimal"
              className="input-field w-full min-h-[44px] text-sm flex-1"
              value={draft.spend}
              disabled={busy}
              onChange={(e) => {
                setDraft((d) => ({ ...d, spend: e.target.value }))
                setDirty(true)
              }}
            />
            <select
              className="input-field min-h-[44px] text-sm w-full sm:w-28"
              value={draft.currency}
              disabled={busy}
              onChange={(e) => {
                setDraft((d) => ({ ...d, currency: e.target.value }))
                setDirty(true)
              }}
            >
              <option value="SEK">SEK</option>
              <option value="USD">USD</option>
            </select>
          </div>
        </label>
      </div>
      {error ? <p className="text-sm text-red-600 dark:text-red-400 mt-2">{error}</p> : null}
      {dirty ? (
        <button type="button" className="btn-secondary text-sm mt-2 min-h-[44px]" disabled={busy} onClick={save}>
          Save monthly budget
        </button>
      ) : null}
    </div>
  )
}

function formatBoostUntil(until) {
  if (until == null || !Number.isFinite(Number(until))) return ''
  const d = new Date(Number(until) * 1000)
  if (Number.isNaN(d.getTime())) return ''
  const time = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  const today = new Date()
  if (d.toDateString() === today.toDateString()) return `until ${time}`
  return `until ${d.toLocaleDateString([], { month: 'short', day: 'numeric' })} ${time}`
}

function AgentLimits({ limits, busy, onSave, onBoost }) {
  const [draft, setDraft] = useState(() =>
    Object.fromEntries((limits || []).map((l) => [l.key, String(l.max)]))
  )
  const [dirty, setDirty] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    setDraft(Object.fromEntries((limits || []).map((l) => [l.key, String(l.max)])))
    setDirty(false)
    setError('')
  }, [limits])

  if (!limits?.length) return null

  const setValue = (key, value) => {
    setDraft((prev) => ({ ...prev, [key]: value }))
    setDirty(true)
    setError('')
  }

  const parseDraft = () => {
    const values = {}
    for (const row of limits) {
      const raw = (draft[row.key] ?? '').trim()
      if (raw === '') continue
      const n = Number(raw)
      if (!Number.isInteger(n) || n < 0) {
        setError(`${row.label} must be a whole number, 0 or more.`)
        return null
      }
      values[row.key] = n
    }
    return values
  }

  const save = () => {
    const values = parseDraft()
    if (!values) return
    const payload = {}
    for (const row of limits) {
      if (values[row.key] === undefined) continue
      // Only send overrides that differ from the level default; omit = use default.
      if (values[row.key] !== row.default) payload[row.key] = values[row.key]
    }
    setError('')
    onSave(payload)
  }

  const boost = () => {
    const values = parseDraft()
    if (!values) return
    const payload = {}
    for (const row of limits) {
      if (values[row.key] === undefined) continue
      const permanent = row.permanent_max ?? row.default
      // Raise only keys that differ from the saved permanent baseline (not the temp max).
      if (values[row.key] !== permanent) payload[row.key] = values[row.key]
    }
    if (!Object.keys(payload).length) {
      setError('Change a max above the saved permanent value to raise it for 24 hours.')
      return
    }
    setError('')
    onBoost(payload)
  }

  return (
    <div>
      <h4 className="text-sm font-medium mb-1">Today&apos;s limits</h4>
      <p className="text-xs text-muted mb-2">
        Defaults follow the access level. Save permanently, or raise for 24 hours without changing the
        saved custom/default.
      </p>
      <ul className="text-sm space-y-2">
        {limits.map((l) => (
          <li key={l.key} className="flex flex-wrap items-center gap-2 justify-between">
            <span className="text-muted min-w-[10rem]">
              {l.label}
              {l.overridden ? (
                <span className="ml-1 text-[11px] text-amber-700 dark:text-amber-300">(custom)</span>
              ) : null}
              {l.boosted ? (
                <span
                  className="ml-1 text-[11px] text-sky-700 dark:text-sky-300"
                  title={formatBoostUntil(l.boost_until)}
                >
                  (24h{l.boost_until ? ` ${formatBoostUntil(l.boost_until)}` : ''})
                </span>
              ) : null}
            </span>
            <span className="flex items-center gap-2">
              <span className="tabular-nums text-muted">{l.used} /</span>
              <input
                type="number"
                min={0}
                step={1}
                inputMode="numeric"
                aria-label={`Max ${l.label}`}
                className="w-20 rounded-lg border border-border bg-bg px-2 py-1 text-sm tabular-nums"
                value={draft[l.key] ?? ''}
                disabled={busy}
                onChange={(e) => setValue(l.key, e.target.value)}
              />
              <button
                type="button"
                className="btn-ghost text-xs px-1.5 py-1"
                disabled={busy || Number(draft[l.key]) === l.default}
                title={`Reset to level default (${l.default})`}
                onClick={() => setValue(l.key, String(l.default))}
              >
                Default {l.default}
              </button>
            </span>
          </li>
        ))}
      </ul>
      {error ? <p className="text-sm text-red-600 dark:text-red-400 mt-2">{error}</p> : null}
      {dirty ? (
        <div className="flex flex-wrap gap-2 mt-2">
          <button type="button" className="btn-secondary text-sm" disabled={busy} onClick={save}>
            Save limits
          </button>
          <button type="button" className="btn-ghost text-sm" disabled={busy} onClick={boost}>
            Raise for 24 hours
          </button>
        </div>
      ) : null}
    </div>
  )
}

function AgentManager({ agentId, levels, catalog, onChanged, onRemoved, showToast }) {
  const [detail, setDetail] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [token, setToken] = useState(null)
  const [confirmRemove, setConfirmRemove] = useState(false)

  const load = useCallback(async () => {
    try {
      setDetail(await fetchGatewayAgent(agentId))
      setError('')
    } catch (err) {
      setError(err.message)
    }
  }, [agentId])

  useEffect(() => {
    load()
  }, [load])

  const change = async (payload, message) => {
    setBusy(true)
    try {
      await updateGatewayAgent(agentId, payload)
      showToast?.(message)
      await load()
      onChanged()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  if (error && !detail) return <p className="text-sm text-red-600 dark:text-red-400">{error}</p>
  if (!detail) return <p className="text-sm text-muted">Loading…</p>
  const { agent, activity } = detail
  const tools = agent.tools || { runs: [], needs_approval: [] }

  const visibleCount =
    (tools.runs?.length || 0) + (tools.needs_approval?.length || 0)

  return (
    <div className="space-y-5">
      {error && <p className="text-sm text-red-600 dark:text-red-400">{error}</p>}
      {agent.needs_project_confirmation ? (
        <p className="text-xs rounded-lg border border-amber-500/40 bg-amber-500/10 px-2 py-2">
          Confirm which projects this agent may use, then save.
        </p>
      ) : null}
      <LevelPicker
        levels={levels}
        value={agent.level}
        name="gw-change-level"
        onChange={(lvl) => change({ level: lvl }, `${agent.name} now has ${lvl} access`)}
      />

      <AgentLimits
        limits={agent.limits || []}
        busy={busy}
        onSave={(limits) => change({ limits }, `Limits updated for ${agent.name}`)}
        onBoost={(limit_boosts) =>
          change({ limit_boosts }, `24h limit raise set for ${agent.name}`)
        }
      />

      <AgentMonthlyBudget
        agent={agent}
        busy={busy}
        onSave={(payload) => change(payload, `Monthly budget updated for ${agent.name}`)}
      />

      <AgentHeartbeatMonitor
        agent={agent}
        busy={busy}
        onSave={(payload) => change(payload, `Heartbeat settings updated for ${agent.name}`)}
      />

      <AgentPolicyEditor
        catalog={{
          ...(catalog || {}),
          outbound_channels: agent.outbound_channels || catalog?.outbound_channels || [],
        }}
        projects={agent.projects}
        services={agent.services}
        outbound={agent.outbound}
        level={agent.level}
        busy={busy}
        onSave={(payload) => change(payload, `Access updated for ${agent.name}`)}
      />

      <div>
        <h4 className="text-sm font-medium mb-1">Effective tools ({visibleCount})</h4>
        <ToolGroup title="Asks you first" tools={tools.needs_approval} open />
        <ToolGroup title="Runs without asking" tools={tools.runs} />
        <p className="text-xs text-muted mt-1">{(tools.not_available || []).length} other tools are off for this level.</p>
      </div>

      <div>
        <h4 className="text-sm font-medium mb-1">Recent activity</h4>
        {activity.length === 0 && <p className="text-xs text-muted">No calls yet.</p>}
        <ul className="text-xs space-y-1">
          {activity.slice(0, 15).map((row, i) => (
            <li key={`${row.ts}-${i}`} className="flex gap-2">
              <span className="text-muted w-20 shrink-0">{ago(row.ts)}</span>
              <code className="truncate flex-1">{row.tool}</code>
              <span
                className={
                  row.decision === 'denied'
                    ? 'text-red-600 dark:text-red-400'
                    : row.decision === 'held'
                      ? 'text-amber-600 dark:text-amber-400'
                      : 'text-muted'
                }
              >
                {row.decision}
              </span>
            </li>
          ))}
        </ul>
      </div>

      {token ? (
        <div>
          <h4 className="text-sm font-medium mb-1">New token</h4>
          <p className="text-xs text-muted mb-2">The old token stopped working.</p>
          <TokenAndSetup token={token.token} instructions={token.instructions} />
        </div>
      ) : null}

      <div className="flex flex-wrap gap-2 pt-2 border-t border-border">
        {agent.paused_by_budget ? (
          <button
            type="button"
            disabled={busy}
            className="btn-secondary text-sm min-h-[44px]"
            onClick={() => change({ resume_budget: true, paused: false }, `${agent.name} resumed after budget pause`)}
          >
            Unpause budget
          </button>
        ) : null}
        <button
          type="button"
          disabled={busy}
          className="btn-secondary text-sm min-h-[44px]"
          onClick={() =>
            change({ paused: !agent.paused }, agent.paused ? `${agent.name} resumed` : `${agent.name} paused`)
          }
        >
          {agent.paused ? 'Resume' : 'Pause'}
        </button>
        <button
          type="button"
          disabled={busy}
          className="btn-secondary text-sm"
          onClick={async () => {
            setBusy(true)
            try {
              setToken(await newGatewayToken(agentId))
            } catch (err) {
              setError(err.message)
            } finally {
              setBusy(false)
            }
          }}
        >
          New token
        </button>
        {confirmRemove ? (
          <button
            type="button"
            disabled={busy}
            className="btn-secondary text-sm text-red-600 dark:text-red-400"
            onClick={async () => {
              setBusy(true)
              try {
                await removeGatewayAgent(agentId)
                showToast?.(`${agent.name} removed`)
                onRemoved()
              } catch (err) {
                setError(err.message)
                setBusy(false)
              }
            }}
          >
            Remove for good
          </button>
        ) : (
          <button type="button" className="btn-ghost text-sm" onClick={() => setConfirmRemove(true)}>
            Remove…
          </button>
        )}
      </div>
    </div>
  )
}

export function useGateway(showToast) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(() => new Set())

  const load = useCallback(async () => {
    try {
      setData(await fetchGateway())
      setError('')
    } catch (err) {
      setError(err.message)
    }
  }, [])

  useEffect(() => {
    load()
    const id = setInterval(load, REFRESH_MS)
    return () => clearInterval(id)
  }, [load])

  const withBusy = useCallback(async (id, fn) => {
    setBusy((s) => new Set(s).add(id))
    try {
      await fn()
    } finally {
      setBusy((s) => {
        const next = new Set(s)
        next.delete(id)
        return next
      })
    }
  }, [])

  const approve = useCallback(
    (item) =>
      withBusy(item.id, async () => {
        try {
          const res = await approveGatewayRequest(item.id)
          const ok = res.approval?.status === 'succeeded'
          showToast?.(ok ? `${item.tool} ran for ${item.agent_name}` : `${item.tool} failed. The agent can see why.`)
        } catch (err) {
          showToast?.(err.message)
        }
        await load()
      }),
    [load, showToast, withBusy],
  )

  const deny = useCallback(
    (item, note) =>
      withBusy(item.id, async () => {
        try {
          await denyGatewayRequest(item.id, note)
          showToast?.(`Denied ${item.tool} for ${item.agent_name}`)
        } catch (err) {
          showToast?.(err.message)
        }
        await load()
      }),
    [load, showToast, withBusy],
  )

  const enabled = Boolean(data?.enabled)
  return {
    enabled,
    data: enabled ? data : null,
    approvals: enabled ? data.approvals || [] : [],
    error,
    busy,
    load,
    approve,
    deny,
    withBusy,
  }
}

// Agent requests waiting for the owner. Shown at the top of Needs you.
export function GatewayApprovals({ gateway, className = '' }) {
  if (!gateway.approvals.length) return null
  return (
    <div className={className}>
      <p className="text-xs text-muted mb-2">Outside agents ask to run</p>
      <div className="grid gap-3 grid-cols-1 sm:grid-cols-[repeat(auto-fill,minmax(min(100%,18rem),1fr))]">
        {gateway.approvals.map((item) => (
          <ApprovalCard
            key={item.id}
            item={item}
            busy={gateway.busy.has(item.id)}
            onApprove={gateway.approve}
            onDeny={gateway.deny}
          />
        ))}
      </div>
    </div>
  )
}

export default function OutsideAgents({ gateway, Section, Drawer, mobileTab, showToast }) {
  const [drawer, setDrawer] = useState(null)
  const { data, load, busy, withBusy, error } = gateway
  if (!data) return null
  const agents = data.agents || []
  const waiting = gateway.approvals.length

  const togglePause = () =>
    withBusy('pause', async () => {
      try {
        const res = await pauseGateway(!data.paused)
        showToast?.(res.paused ? 'Outside agents paused' : 'Outside agents resumed')
      } catch (err) {
        showToast?.(err.message)
      }
      await load()
    })

  return (
    <>
      <Section
        id="outside-agents"
        pane="needs"
        title="Outside agents"
        count={agents.length}
        mobileTab={mobileTab}
        right={
          <>
            <button
              type="button"
              onClick={togglePause}
              disabled={busy.has('pause')}
              className={`text-xs px-2.5 py-1 min-h-[32px] whitespace-nowrap ${data.paused ? 'btn-accent' : 'btn-ghost'}`}
            >
              {data.paused ? 'Resume all' : 'Pause all'}
            </button>
            <button
              type="button"
              onClick={() => setDrawer({ type: 'connect' })}
              className="btn-secondary text-xs px-2.5 py-1 min-h-[32px] whitespace-nowrap"
            >
              Connect
            </button>
          </>
        }
      >
        {error && <p className="text-sm text-red-600 dark:text-red-400 mb-2">{error}</p>}
        {data.paused && (
          <p className="text-sm rounded-lg bg-amber-500/10 border border-amber-500/30 px-3 py-2 mb-3">
            All outside agents are paused. Your own Cursor and Claude still work.
          </p>
        )}
        {waiting > 0 && (
          <p className="text-sm text-muted mb-2">
            {waiting} request{waiting === 1 ? '' : 's'} waiting for you in Needs you.
          </p>
        )}

        {agents.length === 0 ? (
          <div className="py-4 text-center">
            <p className="font-semibold">No outside agents yet</p>
            <p className="text-sm text-muted">
              Connect Grok Bot or another limited MCP client. Your own Cursor Desktop and Claude keep full access via the
              owner access key — do not paste an Outside Agents token into that Cursor MCP config.
            </p>
          </div>
        ) : (
          <ul className="divide-y divide-border">
            {agents.map((a) => (
              <li key={a.id}>
                <button
                  type="button"
                  className="w-full text-left py-2.5 flex items-center gap-2 hover:bg-surface rounded-lg px-1"
                  onClick={() => setDrawer({ type: 'agent', id: a.id, name: a.name })}
                >
                  <span className="font-medium truncate min-w-0">{a.name}</span>
                  <LevelTag level={a.level} label={a.level_label} />
                  {a.paused_by_budget ? (
                    <span className="text-[11px] text-amber-700 dark:text-amber-300">budget</span>
                  ) : a.paused ? (
                    <span className="text-[11px] text-muted">paused</span>
                  ) : null}
                  {a.budget?.limits?.calls != null ? (
                    <span className="text-[11px] text-muted tabular-nums hidden sm:inline">
                      {a.budget.used?.calls ?? 0}/{a.budget.limits.calls}
                    </span>
                  ) : null}
                  <span className="ml-auto text-xs text-muted truncate hidden sm:inline">
                    {a.last_used_at ? `${a.last_tool} · ${ago(a.last_used_at)}` : 'not used yet'}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Drawer
        open={drawer?.type === 'connect'}
        title="Connect an agent"
        onClose={() => {
          setDrawer(null)
          load()
        }}
      >
        {drawer?.type === 'connect' && (
          <ConnectForm
            levels={data.levels || []}
            catalog={data.catalog}
            showToast={showToast}
            onDone={() => {
              setDrawer(null)
              load()
            }}
          />
        )}
      </Drawer>

      <Drawer open={drawer?.type === 'agent'} title={drawer?.name || 'Agent'} onClose={() => setDrawer(null)}>
        {drawer?.type === 'agent' && (
          <AgentManager
            agentId={drawer.id}
            levels={data.levels || []}
            catalog={data.catalog}
            showToast={showToast}
            onChanged={load}
            onRemoved={() => {
              setDrawer(null)
              load()
            }}
          />
        )}
      </Drawer>
    </>
  )
}
