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

  const copyButton = (label: string, ariaCopiedLabel: string) => (
    <button
      type="button"
      onClick={() => void handleCopy()}
      title={label}
      aria-label={copyState === 'copied' ? ariaCopiedLabel : label}
      className={`grid h-6 w-6 place-items-center rounded-md text-ink-3 opacity-0 transition-all duration-200 hover:bg-surface-2 hover:text-ink focus-visible:opacity-100 group-hover:opacity-100 group-focus-within:opacity-100 ${
        copyState === 'copied' ? 'text-ok opacity-100' : ''
      }`}
    >
      {copyState === 'copied' ? (
        <Check className="h-3.5 w-3.5" />
      ) : (
        <Copy className="h-3.5 w-3.5" />
      )}
    </button>
  );

  if (message.role === 'user') {
    return (
      <div className="msg-enter group flex flex-col items-end">
        <div className="user-bubble max-w-[80%] whitespace-pre-wrap break-words rounded-[20px] rounded-br-md px-4 py-2.5 text-[14px] leading-[1.65] text-ink">
          {message.content}
        </div>
        <div className="mt-0.5 flex h-6 items-center gap-1 pr-0.5">
          <span className="px-1 text-[10.5px] tabular-nums text-ink-3 opacity-0 transition-opacity duration-200 group-hover:opacity-100 group-focus-within:opacity-100">
            {formatClockTime(message.created_at)}
          </span>
          {message.content && copyButton('Copy message', 'Message copied')}
        </div>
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

  const thinkingLabel = message.statusText || (message.content ? 'Writing…' : 'Thinking…');

  return (
    <div className="msg-enter group flex gap-3.5">
      <div className="shrink-0 pt-0.5">
        <AgentAvatar agent={agent} size="md" />
      </div>

      <div className="min-w-0 flex-1">
        <div className="mb-1.5 flex min-h-6 flex-wrap items-center gap-x-2 gap-y-1">
          <span className={`flex items-center gap-1.5 text-[13px] font-semibold ${accentText}`}>
            <span className={`h-1.5 w-1.5 rounded-full ${accentDot}`} />
            {meta.name}
          </span>
          {isStreaming ? (
            <span className="inline-flex min-w-0 items-center gap-1.5 text-[11px] text-ink-3">
              <span className="truncate" title={thinkingLabel}>
                {thinkingLabel}
              </span>
            </span>
          ) : (
            <span className="ml-auto flex items-center gap-1.5">
              {message.status === 'stopped' && (
                <span className="text-[10.5px] text-ink-3">Stopped</span>
              )}
              <span className="px-1 text-[10.5px] tabular-nums text-ink-3 opacity-0 transition-opacity duration-200 group-hover:opacity-100 group-focus-within:opacity-100">
                {formatClockTime(message.created_at)}
              </span>
              {message.content && !isStreaming && copyButton('Copy reply', 'Reply copied')}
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
              <MarkdownRenderer text={message.content} streaming={isStreaming} />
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
