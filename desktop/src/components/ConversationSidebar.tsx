import { useDeferredValue, useMemo, useState } from 'react';
import {
  ChevronRight,
  Loader2,
  MessageSquare,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Search,
  Trash2,
  X,
} from 'lucide-react';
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
  collapsed?: boolean;
  onToggleCollapse?: () => void;
  onSelect: (id: string) => void;
  onNew: () => void;
  onDelete?: (id: string) => Promise<void> | void;
  onOpenSettings: () => void;
}

export function ConversationSidebar({
  agent,
  conversations,
  activeId,
  status,
  isMock = true,
  health = null,
  collapsed = false,
  onToggleCollapse,
  onSelect,
  onNew,
  onDelete,
  onOpenSettings,
}: ConversationSidebarProps) {
  const meta = AGENTS[agent];
  const [query, setQuery] = useState('');
  const [confirmingId, setConfirmingId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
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

  const confirmDelete = async (id: string) => {
    if (deletingId) return;
    setDeletingId(id);
    try {
      await onDelete?.(id);
      setConfirmingId((current) => (current === id ? null : current));
    } finally {
      setDeletingId(null);
    }
  };

  if (collapsed) {
    return (
      <aside
        aria-label="Conversations"
        className="flex w-11 shrink-0 flex-col items-center gap-2 border-r border-line bg-surface py-3"
      >
        {onToggleCollapse && (
          <button
            type="button"
            onClick={onToggleCollapse}
            aria-label="Expand sidebar"
            title="Show conversations"
            className="grid h-8 w-8 place-items-center rounded-lg text-ink-3 transition-colors hover:bg-surface-2 hover:text-ink active:scale-95"
          >
            <PanelLeftOpen className="h-4 w-4" />
          </button>
        )}
        <button
          type="button"
          onClick={onNew}
          aria-label="New conversation"
          title="New conversation"
          className="grid h-8 w-8 place-items-center rounded-lg border border-line-strong/70 bg-surface-2 text-ink transition-colors hover:bg-surface-3 active:scale-95"
        >
          <Plus className="h-4 w-4" />
        </button>
        {conversations.length > 0 && (
          <span
            className="mt-1 rounded-full border border-line bg-surface-2 px-1.5 py-0.5 text-[9.5px] tabular-nums text-ink-3"
            title={`${conversations.length} conversations`}
          >
            {conversations.length}
          </span>
        )}
      </aside>
    );
  }

  return (
    <aside
      aria-label="Conversations"
      className="flex w-[292px] shrink-0 flex-col border-r border-line bg-surface"
    >
      {/* Agent identity */}
      <div className="px-3.5 pb-1 pt-3.5">
        {onToggleCollapse && (
          <div className="mb-2 flex items-center justify-between px-0.5">
            <span className="text-[10px] font-semibold uppercase tracking-[0.16em] text-ink-3">
              Workspace
            </span>
            <button
              type="button"
              onClick={onToggleCollapse}
              aria-label="Collapse sidebar"
              title="Hide conversations"
              className="grid h-7 w-7 place-items-center rounded-lg text-ink-3 transition-colors hover:bg-surface-2 hover:text-ink active:scale-95"
            >
              <PanelLeftClose className="h-4 w-4" />
            </button>
          </div>
        )}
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
                const confirming = confirmingId === conversation.id;
                const deleting = deletingId === conversation.id;
                return (
                  <div key={conversation.id}>
                    <div
                      className={`group relative flex items-stretch rounded-xl border transition-all duration-200 ${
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
                      <button
                        type="button"
                        onClick={() => {
                          setConfirmingId(null);
                          onSelect(conversation.id);
                        }}
                        aria-current={active ? 'true' : undefined}
                        className="min-w-0 flex-1 rounded-xl px-3 py-2.5 text-left"
                      >
                        <div className="flex items-baseline justify-between gap-2">
                          <span
                            className="truncate text-[13px] font-medium text-ink"
                            title={conversation.title}
                          >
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
                      {onDelete && (
                        <button
                          type="button"
                          onClick={(event) => {
                            event.stopPropagation();
                            setConfirmingId((current) =>
                              current === conversation.id ? null : conversation.id,
                            );
                          }}
                          disabled={deleting}
                          aria-label={`Delete conversation: ${conversation.title}`}
                          title="Delete conversation"
                          className={`my-auto mr-1.5 grid h-7 w-7 shrink-0 place-items-center rounded-lg text-ink-3 transition-all duration-200 hover:bg-danger/10 hover:text-danger focus-visible:opacity-100 disabled:cursor-not-allowed disabled:opacity-50 ${
                            active || confirming
                              ? 'opacity-70'
                              : 'opacity-0 group-hover:opacity-100 group-focus-within:opacity-100'
                          }`}
                        >
                          {deleting ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <Trash2 className="h-3.5 w-3.5" />
                          )}
                        </button>
                      )}
                    </div>
                    {confirming && (
                      <div
                        role="group"
                        aria-label={`Confirm deleting ${conversation.title}`}
                        className="mt-1 flex items-center justify-between gap-2 rounded-lg border border-danger/25 bg-danger/[0.08] px-2.5 py-2"
                      >
                        <span className="min-w-0 truncate text-[11px] text-danger">
                          Delete this conversation?
                        </span>
                        <span className="flex shrink-0 items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => setConfirmingId(null)}
                            disabled={deleting}
                            className="rounded-md px-2 py-1 text-[11px] font-medium text-ink-2 transition-colors hover:bg-surface-2 disabled:opacity-50"
                          >
                            Cancel
                          </button>
                          <button
                            type="button"
                            onClick={() => void confirmDelete(conversation.id)}
                            disabled={deleting}
                            className="inline-flex items-center gap-1 rounded-md bg-danger px-2 py-1 text-[11px] font-medium text-white transition-opacity hover:opacity-90 disabled:opacity-50"
                          >
                            {deleting ? (
                              <Loader2 className="h-3 w-3 animate-spin" />
                            ) : (
                              <Trash2 className="h-3 w-3" />
                            )}
                            {deleting ? 'Deleting…' : 'Delete'}
                          </button>
                        </span>
                      </div>
                    )}
                  </div>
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
