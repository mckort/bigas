/** Collapsible filter chrome for cockpit list panels. Closed by default. */
export default function PanelFilters({ open, onToggle, summary, children }) {
  return (
    <div className="mb-3">
      <button
        type="button"
        aria-expanded={open}
        onClick={onToggle}
        className="btn-ghost w-full min-h-[36px] flex items-center justify-between gap-2 px-1 text-xs"
      >
        <span className="flex items-center gap-2 min-w-0 text-left">
          <span className="font-medium">Filters</span>
          {!open && summary ? <span className="text-muted truncate">{summary}</span> : null}
        </span>
        <span aria-hidden="true" className="flex-shrink-0 text-muted">
          {open ? '▴' : '▾'}
        </span>
      </button>
      {open ? <div className="mt-2 space-y-3">{children}</div> : null}
    </div>
  )
}
