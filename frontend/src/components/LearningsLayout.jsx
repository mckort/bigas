import { useCallback, useEffect, useState } from 'react'
import { apiFetch } from '../lib/api'
import { SettingsButton } from './AgentSettings'
import ThemeToggle from './ThemeToggle'

function verdictClass(verdict) {
  const v = (verdict || '').toLowerCase()
  if (v === 'keep') return 'bg-emerald-50 text-emerald-800 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-200'
  if (v === 'kill') return 'bg-red-50 text-red-800 border-red-200 dark:bg-red-950/40 dark:text-red-200'
  return 'bg-amber-50 text-amber-900 border-amber-200 dark:bg-amber-950/40 dark:text-amber-100'
}

function LearningCard({ item, onSaved }) {
  const [overrideVerdict, setOverrideVerdict] = useState(item.override_verdict || '')
  const [overrideReason, setOverrideReason] = useState(item.override_reason || '')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  const effective = item.effective_verdict || item.verdict || 'unclear'

  const save = async () => {
    setSaving(true)
    setError('')
    try {
      const body = {
        override_verdict: overrideVerdict,
        override_reason: overrideReason,
      }
      const data = await apiFetch(`/api/okr/learnings/${item.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      onSaved(data.learning)
    } catch (e) {
      setError(e.message || 'Could not save')
    } finally {
      setSaving(false)
    }
  }

  return (
    <article className="rounded-xl border border-border bg-elevated p-3 sm:p-4 flex flex-col gap-2 min-w-0">
      <div className="flex flex-wrap items-start gap-2 justify-between min-w-0">
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium text-text break-words">{item.card_title || item.card_key}</p>
          <p className="text-xs text-muted break-words">
            {item.project_key && <span>{item.project_key} · </span>}
            {item.objective_key && <span>{item.objective_key} · </span>}
            metric: {item.metric || '—'}
          </p>
        </div>
        <span className={`shrink-0 px-2 py-1 rounded-md border text-xs font-medium uppercase ${verdictClass(effective)}`}>
          {effective}
        </span>
      </div>
      <p className="text-sm text-text break-words">{item.override_reason || item.reason}</p>
      {item.suggest_cross_project && effective === 'keep' && (
        <p className="text-xs text-muted">Consider similar tactics on comparable OKRs in other projects.</p>
      )}
      <details className="text-xs text-muted">
        <summary className="cursor-pointer min-h-[44px] flex items-center">Override verdict</summary>
        <div className="mt-2 flex flex-col gap-2">
          <select
            className="w-full rounded-lg border border-border bg-bg px-3 py-2 text-sm min-h-[44px]"
            value={overrideVerdict}
            onChange={(e) => setOverrideVerdict(e.target.value)}
          >
            <option value="">Use automated verdict</option>
            <option value="keep">keep</option>
            <option value="kill">kill</option>
            <option value="unclear">unclear</option>
          </select>
          <textarea
            className="w-full rounded-lg border border-border bg-bg px-3 py-2 text-sm min-h-[80px]"
            placeholder="Why you disagree (optional)"
            value={overrideReason}
            onChange={(e) => setOverrideReason(e.target.value)}
          />
          {error && <p className="text-red-600 text-xs">{error}</p>}
          <button
            type="button"
            onClick={save}
            disabled={saving}
            className="self-start px-4 py-2 rounded-lg bg-accent text-white text-sm font-medium min-h-[44px] min-w-[44px] disabled:opacity-50"
          >
            {saving ? 'Saving…' : 'Save override'}
          </button>
        </div>
      </details>
    </article>
  )
}

export default function LearningsLayout({ onLogout, onSwitchView, onOpenSettings }) {
  const [items, setItems] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [filter, setFilter] = useState('all')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const data = await apiFetch('/api/okr/learnings')
      setItems(data.learnings || [])
    } catch (e) {
      setError(e.message || 'Failed to load')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  const onSaved = (learning) => {
    setItems((prev) => prev.map((row) => (row.id === learning.id ? learning : row)))
  }

  const filtered = items.filter((item) => {
    if (filter === 'all') return true
    const v = (item.effective_verdict || item.verdict || '').toLowerCase()
    return v === filter
  })

  return (
    <div className="min-h-screen-safe bg-bg text-text flex flex-col mobile-nav-offset">
      <header className="header-bar px-4 py-3 flex items-center gap-2">
        <SettingsButton onClick={onOpenSettings} />
        <ThemeToggle />
        <div className="flex-1 min-w-0">
          <p className="text-[11px] uppercase tracking-wide text-muted">OKR prototype</p>
          <h1 className="font-bold truncate">OKR learnings</h1>
        </div>
        <button
          type="button"
          onClick={() => onSwitchView?.('cockpit')}
          className="text-sm btn-secondary px-3 py-2 hidden lg:inline-flex"
        >
          Cockpit
        </button>
        <button
          type="button"
          onClick={() => onSwitchView?.('chat')}
          className="text-sm btn-secondary px-3 py-2 hidden lg:inline-flex"
        >
          Chat
        </button>
        <button
          type="button"
          onClick={() => onSwitchView?.('board')}
          className="text-sm btn-secondary px-3 py-2 hidden lg:inline-flex"
        >
          Board
        </button>
        <button
          type="button"
          onClick={() => onSwitchView?.('objectives')}
          className="text-sm btn-secondary px-3 py-2 min-h-[44px]"
        >
          Objectives
        </button>
        <button type="button" onClick={onLogout} className="text-sm text-muted px-2 min-h-[44px]">
          Log out
        </button>
      </header>
      <main className="flex-1 overflow-y-auto">
        <div className="min-h-0 flex flex-col gap-4 p-4 pb-24 lg:pb-6 max-w-3xl mx-auto w-full">
          <div className="flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
            <p className="text-sm text-muted max-w-prose">
              Automated impact reviews after Done cards mature. Override when the metric story is wrong.
            </p>
            <select
              className="rounded-lg border border-border bg-bg px-3 py-2 text-sm min-h-[44px] w-full sm:w-auto"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              aria-label="Filter by verdict"
            >
              <option value="all">All verdicts</option>
              <option value="keep">Keep</option>
              <option value="kill">Kill</option>
              <option value="unclear">Unclear</option>
            </select>
          </div>
          {loading && <p className="text-sm text-muted">Loading…</p>}
          {error && <p className="text-sm text-red-600">{error}</p>}
          {!loading && !error && filtered.length === 0 && (
            <p className="text-sm text-muted">No learnings yet. Done OKR cards get reviewed after the observation window.</p>
          )}
          <div className="grid gap-3">
            {filtered.map((item) => (
              <LearningCard key={item.id} item={item} onSaved={onSaved} />
            ))}
          </div>
        </div>
      </main>
    </div>
  )
}