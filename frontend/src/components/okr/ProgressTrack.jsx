import { percentLabel } from '../../lib/okr'

export default function ProgressTrack({ value, expected, label, footer }) {
  const pct = Math.max(0, Math.min(100, Math.round((value || 0) * 100)))
  const exp = Math.max(0, Math.min(100, Math.round((expected || 0) * 100)))
  return (
    <div>
      <div className="flex justify-between text-[11px] text-muted mb-1 gap-2">
        <span className="min-w-0 truncate">{label}</span>
        <span className="flex-shrink-0">
          {percentLabel(value)}
          {expected != null ? ` · expected ${percentLabel(expected)}` : ''}
        </span>
      </div>
      <div className="progress-track">
        <div className="progress-fill" style={{ width: `${pct}%` }} />
        {expected != null && (
          <div
            className="absolute top-0 bottom-0 w-px bg-black/50 dark:bg-white/40"
            style={{ left: `${exp}%` }}
            title="Expected pace"
          />
        )}
      </div>
      {footer ? <p className="text-[11px] text-muted mt-1">{footer}</p> : null}
    </div>
  )
}

export function MiniProgress({ value }) {
  const pct = Math.max(0, Math.min(100, Math.round((value || 0) * 100)))
  return (
    <div className="progress-track h-1.5">
      <div className="progress-fill" style={{ width: `${pct}%` }} />
    </div>
  )
}