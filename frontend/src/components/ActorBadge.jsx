import { actorInitials, actorLabel, isActor } from '../lib/actors'

export default function ActorBadge({ actor, compact = false, className = '' }) {
  if (!isActor(actor)) return null
  const label = actorLabel(actor)
  const agent = actor.type === 'agent'
  if (compact) {
    return (
      <span
        title={label}
        className={`inline-flex items-center justify-center rounded-full text-[10px] font-semibold min-w-[24px] min-h-[24px] px-1.5 ${
          agent ? 'bg-accent/15 text-accent' : 'bg-surface border border-border text-text'
        } ${className}`}
      >
        {agent ? 'AI' : actorInitials(actor)}
      </span>
    )
  }
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full text-xs px-2 py-0.5 max-w-full ${
        agent ? 'bg-accent/10 text-accent' : 'bg-surface border border-border text-text'
      } ${className}`}
      title={label}
    >
      <span
        className={`inline-flex items-center justify-center rounded-full text-[10px] font-semibold min-w-[20px] min-h-[20px] ${
          agent ? 'bg-accent text-white' : 'bg-elevated border border-border'
        }`}
      >
        {agent ? 'AI' : actorInitials(actor)}
      </span>
      <span className="truncate">{label}</span>
    </span>
  )
}