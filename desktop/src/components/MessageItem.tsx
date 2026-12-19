import { memo, useEffect, useRef, useState } from 'react';
import { AlertTriangle, Check, CircleSlash, Copy } from 'lucide-react';
import { AGENTS, type AgentId } from '../lib/agents';
import type { Message } from '../lib/backend';
import { copyTextToClipboard } from '../lib/clipboard';
import { formatClockTime } from '../lib/format';
import { ApprovalCardView, ToolActivityList } from './Activity';
import { AgentAvatar } from './Logo';
import { MarkdownRenderer } from './MarkdownRenderer';

interface MessageItemProps {
  message: Message;
  agent: AgentId;
  onResolveApproval?: (approvalId: string, decision: 'allow' | 'deny') => void;
}

export const MessageItem = memo(function MessageItem({
  message,
  agent,
  onResolveApproval,
}: MessageItemProps) {
  const meta = AGENTS[agent];
  const isParth = agent === 'parth';
  const accentText = isParth ? 'text-gold' : 'text-teal';
  const accentDot = isParth ? 'bg-gold' : 'bg-teal';

  const [copyState, setCopyState] = useState<'idle' | 'copied' | 'failed'>('idle');
  const copyTimer = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
    },
    [],
  );

  if (message.role === 'user') {
    return (
      <div className="msg-enter group flex flex-col items-end">
        <div className="max-w-[84%] whitespace-pre-wrap break-words rounded-2xl rounded-br-md border border-line-strong/70 bg-surface-3 px-4 py-2.5 text-[14px] leading-[1.65] text-ink shadow-[inset_0_1px_0_rgba(255,255,255,0.04)]">
          {message.content}
        </div>
        <span className="mt-1.5 px-1 text-[10.5px] tabular-nums text-ink-3 opacity-0 transition-opacity duration-200 group-hover:opacity-100">
          {formatClockTime(message.created_at)}
        </span>
      </div>
    );
  }

  const isStreaming = message.status === 'streaming';
  const toolCalls = message.toolCalls ?? [];
  const approvals = message.approvals ?? [];
  const pendingApprovals = approvals.filter((approval) => approval.status === 'pending');
  const resolvedApprovals = approvals.filter((approval) => approval.status !== 'pending');
  const hasActivity =
    pendingApprovals.length > 0 || resolvedApprovals.length > 0 || toolCalls.length > 0;

  const handleCopy = async () => {
    try {
      await copyTextToClipboard(message.content);
      setCopyState('copied');
    } catch {
      setCopyState('failed');
    }
    if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
    copyTimer.current = window.setTimeout(() => setCopyState('idle'), 1600);
  };

  const thinkingLabel = message.statusText || (message.content ? 'Writing…' : 'Thinking…');

  return (
    <div className="msg-enter group flex gap-3.5">
      <div className="shrink-0 pt-0.5">
        <AgentAvatar agent={agent} size="md" />
      </div>

      <div className="min-w-0 flex-1">
        <div className="mb-1.5 flex flex-wrap items-center gap-x-2 gap-y-1">
          <span className={`text-[12.5px] font-semibold tracking-[0.08em] ${accentText}`}>
            {meta.name}
          </span>
          <span className="text-[9.5px] font-semibold uppercase tracking-[0.16em] text-ink-3">
            {meta.tagline}
          </span>
          {isStreaming ? (
            <span className="inline-flex min-w-0 items-center gap-1.5 text-[10.5px] text-ink-3">
              <span className={`soft-pulse h-1 w-1 shrink-0 rounded-full ${accentDot}`} />
              <span className="truncate" title={thinkingLabel}>
                {thinkingLabel}
              </span>
            </span>
          ) : (
            <span className="ml-auto flex items-center gap-1.5">
              {message.status === 'stopped' && (
                <span className="text-[10.5px] text-ink-3">Stopped</span>
              )}
              <span className="text-[10.5px] tabular-nums text-ink-3 opacity-0 transition-opacity duration-200 group-hover:opacity-100">
                {formatClockTime(message.created_at)}
              </span>
              {message.content && !isStreaming && (
                <button
                  type="button"
                  onClick={() => void handleCopy()}
                  title="Copy reply"
                  aria-label={copyState === 'copied' ? 'Reply copied' : 'Copy reply'}
                  className={`grid h-6 w-6 place-items-center rounded-md text-ink-3 opacity-0 transition-all duration-200 hover:bg-surface-3 hover:text-ink focus-visible:opacity-100 group-hover:opacity-100 ${
                    copyState === 'copied' ? 'text-ok opacity-100' : ''
                  }`}
                >
                  {copyState === 'copied' ? (
                    <Check className="h-3.5 w-3.5" />
                  ) : (
                    <Copy className="h-3.5 w-3.5" />
                  )}
                </button>
              )}
            </span>
          )}
        </div>

        {hasActivity && (
          <div className="mb-3 space-y-2">
            {pendingApprovals.map((approval) => (
              <ApprovalCardView
                key={approval.approval_id}
                approval={approval}
                onResolve={onResolveApproval}
              />
            ))}
            <ToolActivityList calls={toolCalls} />
            {resolvedApprovals.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5">
                {resolvedApprovals.map((approval) => (
                  <ApprovalCardView key={approval.approval_id} approval={approval} />
                ))}
              </div>
            )}
          </div>
        )}

        {message.content && (
          <div>
            <div className="markdown-body">
              <MarkdownRenderer text={message.content} />
            </div>
            {isStreaming && (
              <span
                aria-hidden="true"
                className={`stream-caret ${isParth ? 'stream-caret-gold' : 'stream-caret-teal'}`}
              />
            )}
          </div>
        )}

        {message.status === 'error' && (
          <div
            role="alert"
            className={`flex items-start gap-2.5 rounded-xl border border-danger/25 bg-danger/10 px-3.5 py-3 text-[13px] leading-relaxed text-danger ${
              message.content ? 'mt-2.5' : ''
            }`}
          >
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
            <div className="min-w-0 break-words">
              {message.error || 'This reply failed before it started.'}
            </div>
          </div>
        )}

        {message.status === 'stopped' && (
          <div
            className={`flex items-center gap-2 rounded-xl border border-line bg-surface-2/60 px-3.5 py-2.5 text-[12px] text-ink-3 ${
              message.content ? 'mt-2.5' : ''
            }`}
          >
            <CircleSlash className="h-3.5 w-3.5 shrink-0" />
            {message.statusText || 'Stopped before finishing.'}
          </div>
        )}

        {!message.content && message.status !== 'error' && message.status !== 'stopped' && (
          <div
            className={`flex h-6 items-center ${accentText}`}
            role="status"
            aria-label={`${meta.name} is thinking`}
          >
            <span className="typing-dots">
              <span />
              <span />
              <span />
            </span>
          </div>
        )}
      </div>
    </div>
  );
});
