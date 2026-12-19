import { useDeferredValue, useMemo, useState } from 'react';
import { ChevronRight, MessageSquare, Plus, Search, X } from 'lucide-react';
import { AGENTS, type AgentId } from '../lib/agents';
import type { ConnectionStatus, Conversation, RuntimeHealth } from '../lib/backend';
import { conversationPreview, relativeTime } from '../lib/format';
import { AgentAvatar } from './Logo';

interface ConversationSidebarProps {
  agent: AgentId;
  conversations: Conversation[];
  activeId: string | null;
  status: ConnectionStatus;
  isMock?: boolean;
  health?: RuntimeHealth | null;
  onSelect: (id: string) => void;
  onNew: () => void;
  onOpenSettings: () => void;
}

export function ConversationSidebar({
  agent,
  conversations,
  activeId,
  status,
  isMock = true,
  health = null,
  onSelect,
  onNew,
  onOpenSettings,
}: ConversationSidebarProps) {
  const meta = AGENTS[agent];
  const [query, setQuery] = useState('');
  const deferredQuery = useDeferredValue(query);

  const filtered = useMemo(() => {
    const needle = deferredQuery.trim().toLowerCase();
    if (!needle) return conversations;
    return conversations.filter(
      (conversation) =>
        conversation.title.toLowerCase().includes(needle) ||
        (conversation.preview ?? '').toLowerCase().includes(needle) ||
        conversation.messages.some((message) => message.content.toLowerCase().includes(needle)),
    );
  }, [conversations, deferredQuery]);

  const isParth = agent === 'parth';
  const accentBg = isParth ? 'bg-gold' : 'bg-teal';
  const accentGlow = isParth ? 'ambient-glow-gold' : 'ambient-glow-teal';
  const roleChip = isParth
    ? 'border-gold/25 bg-gold/10 text-gold'
    : 'border-teal/25 bg-teal/10 text-teal';

  const statusMeta =
    status === 'error'
      ? { dot: 'bg-danger text-danger', label: 'Runtime offline', sub: 'Open chat to retry' }
      : status === 'loading'
        ? {
            dot: 'bg-ink-3 text-ink-3',
            label: 'Connecting…',
            sub: isMock ? 'Starting preview adapter' : 'Starting local runtime',
          }
        : isMock
          ? {
              dot: 'bg-gold text-gold',
              label: 'Preview mock',
              sub: 'Simulated replies · not connected',
            }
          : health && !health.turns_available
            ? {
                dot: 'bg-danger text-danger',
                label: 'Agents unavailable',
                sub: 'Open settings for details',
              }
            : {
                dot: 'bg-ok text-ok',
                label: 'Local runtime',
                sub: 'PARTH + NALA on loopback',
              };

  return (
    <aside
      aria-label="Conversations"
      className="flex w-[292px] shrink-0 flex-col border-r border-line bg-surface"
    >
      {/* Agent identity */}
      <div className="px-3.5 pb-1 pt-3.5">
        <div className="relative overflow-hidden rounded-2xl border border-line bg-surface-2/65 p-3">
          <div
            aria-hidden="true"
            className={`pointer-events-none absolute -right-8 -top-12 h-28 w-28 rounded-full opacity-25 blur-2xl ${accentGlow}`}
          />
          <div className="relative flex items-center gap-3">
            <AgentAvatar agent={agent} size="lg" />
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <span className="font-display text-[15px] font-semibold tracking-[0.08em] text-ink">
                  {meta.name}
                </span>
                <span
                  className={`rounded-full border px-1.5 py-[1px] text-[9px] font-semibold uppercase tracking-[0.12em] ${roleChip}`}
                >
                  {meta.tagline}
                </span>
              </div>
              <p className="mt-0.5 truncate text-[11.5px] text-ink-3">{meta.role}</p>
            </div>
          </div>
        </div>

        <button
          type="button"
          onClick={onNew}
          className="mt-3 flex h-10 w-full items-center justify-between gap-2 rounded-xl border border-line-strong/70 bg-surface-2 px-3 text-[13px] font-medium text-ink shadow-[inset_0_1px_0_rgba(255,255,255,0.03)] transition-all duration-200 hover:border-line-strong hover:bg-surface-3 active:scale-[0.99]"
        >
          <span className="flex items-center gap-2">
            <Plus className="h-4 w-4" />
            New conversation
          </span>
          <span className="kbd border-line bg-surface/60 text-[9.5px] text-ink-3">Ctrl N</span>
        </button>

        <div className="relative mt-3">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-3" />
          <input
            type="text"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search conversations"
            aria-label="Search conversations"
            className="h-9 w-full rounded-xl border border-line bg-bg/50 pl-9 pr-8 text-[12.5px] text-ink outline-none transition-colors placeholder:text-ink-3/70 focus:border-line-strong focus:ring-2 focus:ring-ink/5"
          />
          {query && (
            <button
              type="button"
              onClick={() => setQuery('')}
              aria-label="Clear search"
              className="absolute right-2.5 top-1/2 grid h-5 w-5 -translate-y-1/2 place-items-center rounded-md text-ink-3 transition-colors hover:bg-surface-3 hover:text-ink"
            >
              <X className="h-3 w-3" />
            </button>
          )}
        </div>
      </div>

      {/* History */}
      <div className="flex min-h-0 flex-1 flex-col pt-4">
        <div className="flex items-center justify-between px-4 pb-2">
          <span className="text-[10px] font-semibold uppercase tracking-[0.16em] text-ink-3">
            Conversations
          </span>
          {status === 'ready' && (
            <span className="text-[10.5px] tabular-nums text-ink-3">{filtered.length}</span>
          )}
        </div>

        <div className="scroll-stable min-h-0 flex-1 overflow-y-auto px-2.5 pb-3">
          {status === 'loading' ? (
            <div className="space-y-2 px-1 pt-1" aria-label="Loading conversations">
              {[72, 56, 64, 48].map((width, index) => (
                <div
                  key={index}
                  className="animate-pulse rounded-xl border border-line/60 bg-surface-2/50 px-3 py-3"
                >
                  <div className="h-3 rounded bg-surface-3" style={{ width: `${width}%` }} />
                  <div className="mt-2 h-2.5 w-11/12 rounded bg-surface-3/70" />
                </div>
              ))}
            </div>
          ) : filtered.length === 0 ? (
            query.trim() ? (
              <div className="px-4 py-8 text-center">
                <p className="text-[12.5px] font-medium text-ink-2">No matches</p>
                <p className="mt-1 text-[11.5px] leading-relaxed text-ink-3">
                  Nothing in {meta.name}&apos;s history matches “{query.trim()}”.
                </p>
              </div>
            ) : (
              <div className="mx-1 mt-1 rounded-xl border border-dashed border-line-strong/70 px-4 py-7 text-center">
                <MessageSquare className="mx-auto h-5 w-5 text-ink-3" />
                <p className="mt-2.5 text-[12.5px] font-medium text-ink-2">No conversations yet</p>
                <p className="mt-1 text-[11.5px] leading-relaxed text-ink-3">
                  Start one with the composer, or pick a suggestion to see {meta.name} in action.
                </p>
              </div>
            )
          ) : (
            <div className="space-y-0.5">
              {filtered.map((conversation) => {
                const active = conversation.id === activeId;
                return (
                  <button
                    key={conversation.id}
                    type="button"
                    onClick={() => onSelect(conversation.id)}
                    aria-current={active ? 'true' : undefined}
                    className={`group relative block w-full rounded-xl border px-3 py-2.5 text-left transition-all duration-200 ${
                      active
                        ? 'border-line-strong bg-surface-3/85 shadow-[inset_0_1px_0_rgba(255,255,255,0.03)]'
                        : 'border-transparent hover:border-line hover:bg-surface-2/70'
                    }`}
                  >
                    {active && (
                      <span
                        aria-hidden="true"
                        className={`absolute left-0 top-1/2 h-5 w-[2.5px] -translate-y-1/2 rounded-r-full ${accentBg}`}
                      />
                    )}
                    <div className="flex items-baseline justify-between gap-2">
                      <span className="truncate text-[13px] font-medium text-ink" title={conversation.title}>
                        {conversation.title}
                      </span>
                      <span className="shrink-0 text-[10.5px] tabular-nums text-ink-3">
                        {relativeTime(conversation.updated_at)}
                      </span>
                    </div>
                    <p className="mt-1 truncate text-[11.5px] leading-relaxed text-ink-3">
                      {conversationPreview(conversation)}
                    </p>
                  </button>
                );
              })}
            </div>
          )}
        </div>
      </div>

      {/* Runtime status */}
      <div className="border-t border-line p-3">
        <button
          type="button"
          onClick={onOpenSettings}
          title="Open runtime settings"
          className="group flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-left transition-colors duration-200 hover:bg-surface-2"
        >
          <span
            className={`h-2 w-2 shrink-0 rounded-full ring-4 ring-current/10 ${statusMeta.dot}`}
          />
          <span className="min-w-0 flex-1">
            <span className="block truncate text-[12px] font-medium text-ink-2">
              {statusMeta.label}
            </span>
            <span className="block truncate text-[10.5px] text-ink-3">{statusMeta.sub}</span>
          </span>
          <ChevronRight className="h-3.5 w-3.5 shrink-0 text-ink-3 opacity-0 transition-all duration-200 group-hover:translate-x-0.5 group-hover:opacity-100" />
        </button>
      </div>
    </aside>
  );
}
