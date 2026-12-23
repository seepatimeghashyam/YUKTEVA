import { memo, useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  CircleSlash,
  Copy,
  Image as ImageIcon,
  Loader2,
  Square,
  Volume2,
  X,
} from 'lucide-react';
import { AGENTS, type AgentId } from '../lib/agents';
import { getCachedAttachmentUrl } from '../lib/attachmentCache';
import { backend, type Attachment, type Message } from '../lib/backend';
import { copyTextToClipboard } from '../lib/clipboard';
import { formatClockTime, formatTokenCount } from '../lib/format';
import { ApprovalCardView, ToolActivityList } from './Activity';
import { AgentAvatar } from './Logo';
import { MarkdownRenderer } from './MarkdownRenderer';

interface MessageItemProps {
  message: Message;
  agent: AgentId;
  onResolveApproval?: (approvalId: string, decision: 'allow' | 'deny') => void;
  onSpeak?: (messageId: string, content: string) => void;
  onStopSpeaking?: () => void;
  speechPhase?: 'loading' | 'playing';
}

function MessageAttachment({ attachment }: { attachment: Attachment }) {
  const [src, setSrc] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setSrc(null);
    setFailed(false);
    if (attachment.kind !== 'image') {
      setFailed(true);
      return;
    }
    void getCachedAttachmentUrl(attachment.id, (attachmentId) =>
      backend.getAttachment(attachmentId).then((result) => result.blob),
    )
      .then((url) => {
        if (cancelled) return;
        if (!url) {
          setFailed(true);
          return;
        }
        setSrc(url);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
      // The bounded attachment cache owns and revokes blob URLs.
    };
  }, [attachment.id, attachment.kind]);

  useEffect(() => {
    if (!open) return;
    const handleKey = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    window.addEventListener('keydown', handleKey);
    return () => window.removeEventListener('keydown', handleKey);
  }, [open]);

  if (failed) {
    return (
      <span
        title="Image preview is not available here; the attachment is still part of the message."
        className="inline-flex max-w-[260px] items-center gap-1.5 rounded-xl border border-line bg-surface-2/70 px-2.5 py-1.5 text-[11.5px] text-ink-2"
      >
        <ImageIcon className="h-3.5 w-3.5 shrink-0 text-ink-3" />
        <span className="truncate">{attachment.name}</span>
      </span>
    );
  }

  if (!src) {
    return (
      <span
        role="status"
        aria-label={`Loading ${attachment.name}`}
        className="grid h-28 w-28 place-items-center rounded-xl border border-line bg-surface-2/60 text-ink-3"
      >
        <Loader2 className="h-4 w-4 animate-spin" />
      </span>
    );
  }

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label={`Open image ${attachment.name}`}
        className="group/thumb relative overflow-hidden rounded-xl border border-line bg-surface-2 shadow-sm transition-all duration-200 hover:border-line-strong active:scale-[0.98]"
      >
        <img
          src={src}
          alt={attachment.name}
          className="h-28 w-28 object-cover"
          loading="lazy"
        />
      </button>
      {open && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={`Image preview: ${attachment.name}`}
          onClick={() => setOpen(false)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-6"
        >
          <div
            className="relative max-h-full max-w-full"
            onClick={(event) => event.stopPropagation()}
          >
            <img
              src={src}
              alt={attachment.name}
              className="max-h-[85vh] max-w-[90vw] rounded-xl border border-white/10 object-contain shadow-2xl"
            />
            <div className="mt-2 flex items-center justify-between gap-3 text-[11.5px] text-white/80">
              <span className="truncate">{attachment.name}</span>
              <button
                type="button"
                onClick={() => setOpen(false)}
                aria-label="Close image preview"
                className="inline-flex items-center gap-1 rounded-full border border-white/20 bg-black/40 px-2.5 py-1 text-white transition-colors hover:bg-black/60"
              >
                <X className="h-3 w-3" />
                Close
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}

export const MessageItem = memo(function MessageItem({
  message,
  agent,
  onResolveApproval,
  onSpeak,
  onStopSpeaking,
  speechPhase,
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
      className={`grid h-6 w-6 place-items-center rounded-md text-ink-3 opacity-0 transition-colors duration-150 hover:bg-surface-2 hover:text-ink focus-visible:opacity-100 group-hover:opacity-100 group-focus-within:opacity-100 ${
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
    const attachments = message.attachments ?? [];
    return (
      <div className="msg-enter group flex flex-col items-end">
        <div className="flex max-w-[80%] flex-col items-end gap-2">
          {attachments.length > 0 && (
            <div className="flex flex-wrap justify-end gap-2">
              {attachments.map((attachment) => (
                <MessageAttachment key={attachment.id} attachment={attachment} />
              ))}
            </div>
          )}
          {message.content && (
            <div className="user-bubble max-w-full whitespace-pre-wrap break-words rounded-[20px] rounded-br-md px-4 py-2.5 text-[14px] leading-[1.65] text-ink">
              {message.content}
            </div>
          )}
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
    <div className="msg-enter group flex gap-3">
      <div className="shrink-0 pt-0.5">
        <AgentAvatar agent={agent} size="md" />
      </div>

      <div className="min-w-0 flex-1">
        <div className="mb-1 flex min-h-6 flex-wrap items-center gap-x-2 gap-y-1">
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
              {message.usage && !isStreaming && (
                <span
                  className="px-1 text-[10.5px] tabular-nums text-ink-3"
                  title={`Context used: ${message.usage.prompt_tokens.toLocaleString()} tokens (${message.usage.percent.toFixed(1)}% of ${message.usage.context_limit.toLocaleString()}, ${message.usage.remaining_tokens.toLocaleString()} remaining) · reply generated: ${message.usage.completion_tokens.toLocaleString()} tokens${message.usage.estimated ? ' · estimated' : ''}${message.usage.tokens_per_second ? ` · ${message.usage.tokens_per_second.toFixed(1)} tok/s` : ''}`}
                >
                  {message.usage.estimated ? '~' : ''}
                  {formatTokenCount(message.usage.prompt_tokens)} in ·{' '}
                  {formatTokenCount(message.usage.completion_tokens)} out
                </span>
              )}
              <span className="px-1 text-[10.5px] tabular-nums text-ink-3 opacity-0 transition-opacity duration-200 group-hover:opacity-100 group-focus-within:opacity-100">
                {formatClockTime(message.created_at)}
              </span>
              {message.content && !isStreaming && onSpeak && (
                <button
                  type="button"
                  onClick={() =>
                    speechPhase
                      ? onStopSpeaking?.()
                      : onSpeak(message.id, message.content)
                  }
                  title={speechPhase ? 'Stop reading aloud' : 'Read reply aloud'}
                  aria-label={
                    speechPhase === 'loading'
                      ? 'Preparing spoken reply'
                      : speechPhase === 'playing'
                        ? 'Stop reading aloud'
                        : 'Read reply aloud'
                  }
                  className={`grid h-6 w-6 place-items-center rounded-md transition-colors duration-200 hover:bg-surface-2 hover:text-ink focus-visible:opacity-100 ${
                    speechPhase ? `bg-surface-2 opacity-100 ${accentText}` : 'text-ink-3'
                  }`}
                >
                  {speechPhase === 'loading' ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : speechPhase === 'playing' ? (
                    <Square className="h-3 w-3 fill-current" />
                  ) : (
                    <Volume2 className="h-3.5 w-3.5" />
                  )}
                </button>
              )}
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
            className={`flex items-start gap-2.5 rounded-xl border border-danger/20 bg-danger/[0.08] px-3 py-2.5 text-[12.5px] leading-relaxed text-danger ${
              message.content ? 'mt-2' : ''
            }`}
          >
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <div className="min-w-0 break-words">
              {message.error || 'This reply failed before it started.'}
            </div>
          </div>
        )}

        {message.status === 'stopped' && (
          <div
            className={`inline-flex items-center gap-1.5 rounded-lg border border-line/80 bg-surface-2/45 px-2.5 py-1.5 text-[11.5px] text-ink-3 ${
              message.content ? 'mt-2' : ''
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
