import type { Message, MessageUsage } from '../lib/backend';
import { formatTokenCount } from '../lib/format';

/** Context occupancy from the most recent assistant reply that reported usage. */
export function latestContextUsage(messages: Message[]): MessageUsage | null {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message.role === 'assistant' && message.usage) return message.usage;
  }
  return null;
}

function formatPercent(percent: number): string {
  if (percent > 0 && percent < 1) return '<1%';
  return `${Math.round(percent)}%`;
}

/**
 * Compact OpenCode-style context occupancy pill for the chat top bar.
 * Shows used tokens against the context window; the title exposes remaining
 * tokens, reply tokens, model and whether the count was estimated.
 */
export function ContextMeter({ usage }: { usage: MessageUsage }) {
  const percent = Math.max(0, Math.min(100, usage.percent));
  const tone = percent >= 95 ? 'danger' : percent >= 80 ? 'warn' : 'normal';
  const approximate = usage.estimated ? '~' : '';
  const barTone =
    tone === 'danger' ? 'bg-danger' : tone === 'warn' ? 'bg-gold' : 'bg-ink-3/70';
  const textTone =
    tone === 'danger' ? 'text-danger' : tone === 'warn' ? 'text-gold' : 'text-ink-2';

  const percentLabel = formatPercent(percent);
  const usedLabel = `${approximate}${formatTokenCount(usage.prompt_tokens)} / ${formatTokenCount(usage.context_limit)}`;
  const summary = `Context ${approximate}${percentLabel} used: ${usage.prompt_tokens.toLocaleString()} of ${usage.context_limit.toLocaleString()} tokens, ${usage.remaining_tokens.toLocaleString()} remaining${usage.estimated ? ' (estimated)' : ''}`;
  const detail = [
    summary,
    `Reply generated: ${usage.completion_tokens.toLocaleString()} tokens`,
    usage.model ? `Model: ${usage.model}` : null,
  ]
    .filter(Boolean)
    .join('\n');

  return (
    <div
      role="meter"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(percent)}
      aria-label={summary}
      title={detail}
      data-tone={tone}
      className={`inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full border border-line/80 bg-surface-2/50 px-2.5 text-[10.5px] font-medium tabular-nums ${textTone}`}
    >
      <span
        aria-hidden="true"
        className="relative h-1.5 w-8 overflow-hidden rounded-full bg-line"
      >
        <span
          className={`absolute inset-y-0 left-0 rounded-full ${barTone}`}
          style={{ width: `${percent > 0 ? Math.max(percent, 4) : 0}%` }}
        />
      </span>
      <span>{approximate}{percentLabel}</span>
      <span className="hidden text-ink-3 sm:inline">{usedLabel}</span>
    </div>
  );
}
