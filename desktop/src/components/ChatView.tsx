import { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowDown,
  Loader2,
  RotateCw,
  WifiOff,
  X,
} from 'lucide-react';
import { AGENTS, type AgentId } from '../lib/agents';
import type { ConnectionStatus, Conversation } from '../lib/backend';
import { Composer } from './Composer';
import { EmptyState } from './EmptyState';
import { MessageItem } from './MessageItem';

interface ChatViewProps {
  agent: AgentId;
  conversation: Conversation | null;
  status: ConnectionStatus;
  connectionError: string | null;
  sendError: string | null;
  onDismissSendError: () => void;
  onSend: (text: string) => Promise<void>;
  onRetryConnection: () => void;
  onOpenSettings: () => void;
}

export function ChatView({
  agent,
  conversation,
  status,
  connectionError,
  sendError,
  onDismissSendError,
  onSend,
  onRetryConnection,
  onOpenSettings,
}: ChatViewProps) {
  const meta = AGENTS[agent];
  const isParth = agent === 'parth';
  const messages = conversation?.messages ?? [];
  const isStreaming = messages.some((message) => message.status === 'streaming');

  const scrollRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);
  const [atBottom, setAtBottom] = useState(true);
  const hasMessages = messages.length > 0;

  useEffect(() => {
    stickRef.current = true;
    setAtBottom(true);
    const element = scrollRef.current;
    if (element) element.scrollTop = element.scrollHeight;
  }, [agent, conversation?.id]);

  useEffect(() => {
    if (!stickRef.current) return;
    const element = scrollRef.current;
    if (element) element.scrollTop = element.scrollHeight;
  }, [messages, status]);

  const handleScroll = () => {
    const element = scrollRef.current;
    if (!element) return;
    const distance = element.scrollHeight - element.scrollTop - element.clientHeight;
    const stuck = distance < 90;
    stickRef.current = stuck;
    setAtBottom(stuck);
  };

  const scrollToLatest = () => {
    stickRef.current = true;
    setAtBottom(true);
    const element = scrollRef.current;
    if (element) element.scrollTo({ top: element.scrollHeight, behavior: 'smooth' });
  };

  const agentChip = isParth
    ? 'border-gold/25 bg-gold/10 text-gold'
    : 'border-teal/25 bg-teal/10 text-teal';
  const agentDot = isParth ? 'bg-gold' : 'bg-teal';

  return (
    <main
      className={`flex h-full min-w-0 flex-1 flex-col ${
        isParth ? 'chat-canvas-parth' : 'chat-canvas-nala'
      }`}
    >
      {/* Top bar */}
      <header className="flex h-[60px] shrink-0 items-center justify-between gap-4 border-b border-line bg-bg px-6">
        <div className="flex min-w-0 items-center gap-3">
          <h1 className="truncate font-display text-[14.5px] font-medium tracking-[-0.01em] text-ink">
            {conversation ? conversation.title : 'New conversation'}
          </h1>
          <span
            className={`hidden shrink-0 items-center gap-1.5 rounded-full border px-2 py-0.5 text-[9.5px] font-semibold uppercase tracking-[0.12em] sm:inline-flex ${agentChip}`}
          >
            <span className={`h-1.5 w-1.5 rounded-full ${agentDot}`} />
            {meta.name}
          </span>
        </div>

        <button
          type="button"
          onClick={onOpenSettings}
          title="Open runtime settings"
          className="flex shrink-0 items-center gap-2 rounded-full border border-line bg-surface-2/70 px-2.5 py-1 text-[11px] font-medium text-ink-2 transition-colors duration-200 hover:border-line-strong hover:text-ink"
        >
          <span className={`h-1.5 w-1.5 rounded-full ${status === 'error' ? 'bg-danger' : 'bg-gold'}`} />
          {status === 'error' ? 'Runtime offline' : status === 'loading' ? 'Connecting…' : 'Development mock'}
        </button>
      </header>

      {sendError && (
        <div className="shrink-0 border-b border-danger/20 bg-danger/10 px-6 py-2.5">
          <div className="mx-auto flex w-full max-w-[760px] items-center gap-2.5 text-[12px] text-danger">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
            <span className="min-w-0 flex-1 truncate" title={sendError}>
              Couldn&apos;t send message: {sendError}
            </span>
            <button
              type="button"
              onClick={onDismissSendError}
              aria-label="Dismiss error"
              className="rounded-md p-1 transition-colors hover:bg-danger/10"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      )}

      {status === 'loading' ? (
        <div className="flex flex-1 items-center justify-center px-6">
          <div className="flex flex-col items-center gap-3 text-center">
            <Loader2 className={`h-5 w-5 animate-spin ${isParth ? 'text-gold' : 'text-teal'}`} />
            <div>
              <p className="text-[13px] font-medium text-ink">Starting YUKTEVA</p>
              <p className="mt-1 text-[11.5px] text-ink-3">
                Connecting to the development runtime…
              </p>
            </div>
          </div>
        </div>
      ) : status === 'error' ? (
        <div className="flex flex-1 items-center justify-center px-6 py-10">
          <div className="view-enter w-full max-w-[420px] rounded-2xl border border-danger/20 bg-surface/70 p-6 text-center shadow-2xl">
            <div className="mx-auto mb-4 grid h-12 w-12 place-items-center rounded-2xl border border-danger/25 bg-danger/10 text-danger">
              <WifiOff className="h-5 w-5" />
            </div>
            <h2 className="font-display text-[17px] font-semibold text-ink">
              Couldn&apos;t reach the local runtime
            </h2>
            <p className="mt-2 text-[12.5px] leading-relaxed text-ink-2">
              The desktop shell is running, but the backend boundary did not answer. Nothing was
              sent, and no message was faked.
            </p>
            {connectionError && (
              <pre className="mt-3 max-h-28 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-line bg-bg/60 px-3 py-2 text-left font-mono text-[11px] leading-relaxed text-ink-3">
                {connectionError}
              </pre>
            )}
            <button
              type="button"
              onClick={onRetryConnection}
              className="mt-4 inline-flex h-9 items-center gap-2 rounded-xl bg-ink px-4 text-[12.5px] font-medium text-bg transition-opacity duration-200 hover:opacity-90 active:scale-[0.98]"
            >
              <RotateCw className="h-3.5 w-3.5" />
              Retry connection
            </button>
          </div>
        </div>
      ) : conversation && hasMessages ? (
        <>
          <div className="relative min-h-0 flex-1">
            <div
              ref={scrollRef}
              onScroll={handleScroll}
              className="scroll-stable h-full overflow-y-auto"
              aria-label={`Conversation with ${meta.name}`}
            >
              <div className="mx-auto w-full max-w-[760px] space-y-7 px-6 py-8">
                {messages.map((message) => (
                  <MessageItem key={message.id} message={message} agent={agent} />
                ))}
              </div>
            </div>

            {!atBottom && (
              <button
                type="button"
                onClick={scrollToLatest}
                className="absolute bottom-4 left-1/2 flex -translate-x-1/2 items-center gap-1.5 rounded-full border border-line-strong bg-surface-3 px-3 py-1.5 text-[11.5px] font-medium text-ink shadow-xl transition-all duration-200 hover:bg-surface-2 active:scale-95"
              >
                <ArrowDown className="h-3.5 w-3.5" />
                Latest
              </button>
            )}
          </div>

          <Composer
            key={`${agent}:${conversation.id}`}
            agent={agent}
            isStreaming={isStreaming}
            onSend={onSend}
          />
        </>
      ) : (
        <>
          <div className="scroll-stable min-h-0 flex-1 overflow-y-auto">
            <EmptyState agent={agent} onSuggestion={(prompt) => void onSend(prompt)} />
          </div>
          <Composer
            key={`${agent}:new`}
            agent={agent}
            isStreaming={false}
            onSend={onSend}
          />
        </>
      )}
    </main>
  );
}
