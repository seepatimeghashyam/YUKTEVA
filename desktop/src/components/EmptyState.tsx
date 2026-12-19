import {
  ArrowUpRight,
  Bug,
  Code2,
  FileText,
  Lightbulb,
  ListTree,
  Package,
  Scale,
  Workflow,
  type LucideIcon,
} from 'lucide-react';
import { AGENTS, type AgentId, type SuggestionIcon } from '../lib/agents';

const SUGGESTION_ICONS: Record<SuggestionIcon, LucideIcon> = {
  compare: Scale,
  notes: FileText,
  framework: ListTree,
  challenge: Lightbulb,
  package: Package,
  bug: Bug,
  review: Code2,
  workflow: Workflow,
};

interface EmptyStateProps {
  agent: AgentId;
  isMock?: boolean;
  onSuggestion: (prompt: string) => void;
}

export function EmptyState({ agent, isMock = true, onSuggestion }: EmptyStateProps) {
  const meta = AGENTS[agent];
  const isParth = agent === 'parth';

  const tone = isParth
    ? {
        glow: 'ambient-glow-gold',
        kicker: 'text-gold',
        tile: 'border-gold/30 bg-gradient-to-br from-gold/20 via-gold/[0.04] to-transparent text-gold',
        icon: 'group-hover:border-gold/30 group-hover:bg-gold/10 group-hover:text-gold',
        card: 'hover:border-gold/30 hover:shadow-[0_16px_38px_-24px_rgba(226,163,85,0.5)]',
        arrow: 'group-hover:text-gold',
      }
    : {
        glow: 'ambient-glow-teal',
        kicker: 'text-teal',
        tile: 'border-teal/30 bg-gradient-to-br from-teal/20 via-teal/[0.04] to-transparent text-teal',
        icon: 'group-hover:border-teal/30 group-hover:bg-teal/10 group-hover:text-teal',
        card: 'hover:border-teal/30 hover:shadow-[0_16px_38px_-24px_rgba(88,184,177,0.5)]',
        arrow: 'group-hover:text-teal',
      };

  return (
    <div className="empty-compact view-enter mx-auto flex min-h-full w-full max-w-[660px] flex-col items-center justify-center px-6 py-6 text-center">
      <div className="empty-orb relative mb-4">
        <div
          aria-hidden="true"
          className={`absolute inset-0 -m-6 rounded-full opacity-20 blur-3xl ${tone.glow}`}
        />
        <div
          className={`relative grid h-14 w-14 place-items-center rounded-[18px] border font-display text-[22px] font-semibold tracking-wide shadow-2xl ${tone.tile}`}
        >
          {meta.monogram}
        </div>
      </div>

      <p className={`mb-1.5 text-[10px] font-semibold uppercase tracking-[0.2em] ${tone.kicker}`}>
        {meta.name} · {meta.role}
      </p>
      <h1 className="text-balance font-display text-[24px] font-semibold leading-[1.18] tracking-[-0.022em] text-ink sm:text-[26px]">
        {meta.greeting}
      </h1>
      <p className="empty-sub mt-2.5 max-w-[450px] text-[13px] leading-relaxed text-ink-2">
        {meta.subgreeting}
      </p>

      <div className="empty-suggestions mt-6 grid w-full grid-cols-1 gap-2.5 sm:grid-cols-2">
        {meta.suggestions.map((suggestion) => {
          const Icon = SUGGESTION_ICONS[suggestion.icon];
          return (
            <button
              key={suggestion.title}
              type="button"
              onClick={() => onSuggestion(suggestion.prompt)}
              className={`group flex items-start gap-3 rounded-2xl border border-line bg-surface/55 p-3.5 text-left shadow-[inset_0_1px_0_rgba(255,255,255,0.025)] backdrop-blur-sm transition-all duration-200 hover:-translate-y-0.5 hover:bg-surface-2 focus-visible:-translate-y-0.5 ${tone.card}`}
            >
              <span
                className={`grid h-8 w-8 shrink-0 place-items-center rounded-[10px] border border-line bg-surface-2 text-ink-2 transition-colors duration-200 ${tone.icon}`}
              >
                <Icon className="h-4 w-4" />
              </span>
              <span className="min-w-0 flex-1">
                <span className="flex items-start justify-between gap-1.5">
                  <span className="text-[12.5px] font-medium leading-snug text-ink">
                    {suggestion.title}
                  </span>
                  <ArrowUpRight
                    className={`mt-0.5 h-3.5 w-3.5 shrink-0 text-ink-3 opacity-0 transition-all duration-200 group-hover:opacity-100 ${tone.arrow}`}
                  />
                </span>
                <span className="mt-1 line-clamp-2 block text-[11.5px] leading-snug text-ink-3">
                  {suggestion.description}
                </span>
              </span>
            </button>
          );
        })}
      </div>

      <p className="empty-note mt-4 text-[10.5px] text-ink-3">
        {isMock
          ? `Browser preview mock · replies are simulated until the desktop app is connected to ${meta.name}`
          : `Local runtime · messages stream from ${meta.name} on this device`}
      </p>
    </div>
  );
}
