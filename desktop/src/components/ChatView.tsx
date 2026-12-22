import { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowDown,
  BookOpen,
  Info,
  Loader2,
  RotateCw,
  WifiOff,
  X,
} from 'lucide-react';
import { AGENTS, type AgentId } from '../lib/agents';
import type {
  Attachment,
  AttachmentUploadResult,
  ConnectionStatus,
  Conversation,
  RuntimeHealth,
  VoiceStatus,
  VoiceTranscription,
} from '../lib/backend';
import type { StudyController } from '../lib/useStudy';
import type { VoiceSpeechState } from '../lib/useVoice';
import { Composer } from './Composer';
import { ContextMeter, latestContextUsage } from './ContextMeter';
import { EmptyState } from './EmptyState';
import { MessageItem } from './MessageItem';
import { StudyPanel } from './StudyPanel';

interface ChatViewProps {
  agent: AgentId;
  conversation: Conversation | null;
  status: ConnectionStatus;
  connectionError: string | null;
  sendError: string | null;
  notice: string | null;
  hydrating: boolean;
  isMock: boolean;
  health: RuntimeHealth | null;
  stoppingMessageIds: Set<string>;
  onDismissSendError: () => void;
  onDismissNotice: () => void;
  onSend: (text: string, attachments?: Attachment[]) => Promise<void> | void;
  onAttachFile?: (file: File) => Promise<AttachmentUploadResult>;
  onStop: () => void;
  onResolveApproval: (approvalId: string, decision: 'allow' | 'deny') => void;
  onRetryConnection: () => void;
  onOpenSettings: () => void;
  study?: StudyController;
  voiceStatus: VoiceStatus | null;
  voiceSpeech: VoiceSpeechState | null;
  speechError: string | null;
  onTranscribe: (pcm: ArrayBuffer) => Promise<VoiceTranscription>;
  onSpeak: (messageId: string, content: string) => void;
  onStopSpeaking: () => void;
  onDismissSpeechError: () => void;
}

export function ChatView({
  agent,
  conversation,
  status,
  connectionError,
  sendError,
  notice,
  hydrating,
  isMock,
  health,
  stoppingMessageIds,
  onDismissSendError,
  onDismissNotice,
  onSend,
  onAttachFile,
  onStop,
  onResolveApproval,
  onRetryConnection,
  onOpenSettings,
  study,
  voiceStatus,
  voiceSpeech,
  speechError,
  onTranscribe,
  onSpeak,
  onStopSpeaking,
  onDismissSpeechError,
}: ChatViewProps) {
  const meta = AGENTS[agent];
  const isParth = agent === 'parth';
  const messages = conversation?.messages ?? [];
  const contextUsage = latestContextUsage(messages);
  const isStreaming = messages.some((message) => message.status === 'streaming');
  const isStopping = messages.some(
    (message) => message.status === 'streaming' && stoppingMessageIds.has(message.id),
  );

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

  const connectionChip = (() => {
    if (status === 'error') return { dot: 'bg-danger', label: 'Runtime offline' };
    if (status === 'loading') return { dot: 'bg-ink-3', label: 'Connecting…' };
    if (isMock) return { dot: 'bg-gold', label: 'Preview mock' };
    if (health && !health.turns_available) return { dot: 'bg-danger', label: 'Agents unavailable' };
    return { dot: 'bg-ok', label: 'Local runtime' };
  })();

  const composer = (streaming: boolean, stopping: boolean) => (
    <Composer
      key={`${agent}:${conversation?.id ?? 'new'}`}
      agent={agent}
      isStreaming={streaming}
      isStopping={stopping}
      onSend={onSend}
      onStop={onStop}
      isMock={isMock}
      onAttachFile={onAttachFile}
      voiceStatus={voiceStatus}
      onTranscribe={onTranscribe}
      onOpenVoiceSettings={onOpenSettings}
    />
  );

  return (
    <main
      className={`relative flex h-full min-w-0 flex-1 flex-col ${
        isParth ? 'chat-canvas-parth' : 'chat-canvas-nala'
      }`}
    >
      {/* Top bar */}
      <header className="chat-topbar flex h-[56px] shrink-0 items-center justify-between gap-4 border-b border-line/80 px-5">
        <div className="flex min-w-0 items-center gap-2.5">
          <h1 className="truncate font-display text-[14px] font-semibold tracking-[-0.01em] text-ink">
            {conversation ? conversation.title : 'New conversation'}
          </h1>
          <span
            className={`hidden shrink-0 items-center gap-1.5 rounded-full border px-2 py-[3px] text-[9.5px] font-semibold uppercase tracking-[0.12em] sm:inline-flex ${agentChip}`}
          >
            <span className={`h-1.5 w-1.5 rounded-full ${agentDot}`} />
            {meta.name}
          </span>
        </div>

        <div className="flex shrink-0 items-center gap-2">
          {contextUsage && <ContextMeter usage={contextUsage} />}
          {study && (
            <button
              type="button"
              onClick={() => study.setOpen(!study.open)}
              aria-expanded={study.open}
              title="Open study mode"
              className={`flex shrink-0 items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium backdrop-blur transition-colors duration-200 ${
                study.open
                  ? isParth
                    ? 'border-gold/40 bg-gold/10 text-gold'
                    : 'border-teal/40 bg-teal/10 text-teal'
                  : 'border-line/80 bg-surface-2/60 text-ink-2 hover:border-line-strong hover:bg-surface-2 hover:text-ink'
              }`}
            >
              <BookOpen className="h-3.5 w-3.5" />
              Study
              {(study.state?.due_total ?? 0) > 0 && (
                <span
                  className={`ml-0.5 rounded-full px-1.5 py-[1px] text-[9.5px] font-semibold tabular-nums ${
                    isParth ? 'bg-gold/20 text-gold' : 'bg-teal/20 text-teal'
                  }`}
                  title={`${study.state?.due_total} concept${
                    study.state?.due_total === 1 ? '' : 's'
                  } due for review`}
                >
                  {study.state?.due_total}
                </span>
              )}
            </button>
          )}
          <button
            type="button"
            onClick={onOpenSettings}
            title="Open runtime settings"
            className="flex shrink-0 items-center gap-2 rounded-full border border-line/80 bg-surface-2/60 px-2.5 py-1 text-[11px] font-medium text-ink-2 backdrop-blur transition-colors duration-200 hover:border-line-strong hover:bg-surface-2 hover:text-ink"
          >
            <span className={`h-1.5 w-1.5 rounded-full ${connectionChip.dot}`} />
            {connectionChip.label}
          </button>
        </div>
      </header>

      {sendError && (
        <div className="shrink-0 border-b border-danger/20 bg-danger/10 px-6 py-2.5">
          <div className="mx-auto flex w-full max-w-[760px] items-center gap-2.5 text-[12px] text-danger">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
            <span className="min-w-0 flex-1 truncate" title={sendError}>
              {sendError}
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

      {speechError && (
        <div className="shrink-0 border-b border-danger/20 bg-danger/10 px-6 py-2.5">
          <div className="mx-auto flex w-full max-w-[760px] items-center gap-2.5 text-[12px] text-danger">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
            <span className="min-w-0 flex-1 truncate" title={speechError}>
              {speechError}
            </span>
            <button
              type="button"
              onClick={onDismissSpeechError}
              aria-label="Dismiss speech error"
              className="rounded-md p-1 transition-colors hover:bg-danger/10"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      )}

      {notice && (
        <div className="shrink-0 border-b border-gold/20 bg-gold/[0.08] px-6 py-2.5">
          <div className="mx-auto flex w-full max-w-[760px] items-center gap-2.5 text-[12px] text-ink-2">
            <Info className="h-3.5 w-3.5 shrink-0 text-gold" />
            <span className="min-w-0 flex-1 truncate" title={notice}>
              {notice}
            </span>
            <button
              type="button"
              onClick={onDismissNotice}
              aria-label="Dismiss notice"
              className="rounded-md p-1 transition-colors hover:bg-gold/10"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      )}

      {status === 'loading' ? (
        <div className="flex flex-1 items-center justify-center px-6">
          <div className="flex flex-col items-center gap-4 text-center">
            <div
              className={`grid h-11 w-11 place-items-center rounded-2xl border border-line bg-surface-2/70 shadow-inner ${
                isParth ? 'text-gold' : 'text-teal'
              }`}
            >
              <Loader2 className="h-[18px] w-[18px] animate-spin" />
            </div>
            <div>
              <p className="text-[13.5px] font-medium text-ink">Starting YUKTEVA</p>
              <p className="mt-1 text-[11.5px] text-ink-3">
                {isMock
                  ? 'Loading the browser preview adapter…'
                  : 'Connecting to the local runtime…'}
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
              {isMock
                ? 'The preview adapter did not answer. Nothing was sent, and no message was faked.'
                : 'The desktop shell is running, but the local runtime did not answer. Nothing was sent, and no message was faked.'}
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
      ) : conversation && hydrating && !hasMessages ? (
        <>
          <div className="flex flex-1 items-center justify-center px-6">
            <div className="flex flex-col items-center gap-3 text-center">
              <Loader2
                className={`h-5 w-5 animate-spin ${isParth ? 'text-gold' : 'text-teal'}`}
              />
              <p className="text-[12.5px] text-ink-2">Loading conversation…</p>
            </div>
          </div>
          {composer(false, false)}
        </>
      ) : conversation && hasMessages ? (
        <>
          <div className="relative min-h-0 flex-1">
            <div
              ref={scrollRef}
              onScroll={handleScroll}
              className="scroll-stable h-full overflow-y-auto"
              aria-label={`Conversation with ${meta.name}`}
            >
              <div className="mx-auto w-full max-w-[760px] space-y-6 px-6 py-7">
                {messages.map((message) => (
                  <MessageItem
                    key={message.id}
                    message={message}
                    agent={agent}
                    onResolveApproval={onResolveApproval}
                    onSpeak={onSpeak}
                    onStopSpeaking={onStopSpeaking}
                    speechPhase={
                      voiceSpeech?.messageId === message.id ? voiceSpeech.phase : undefined
                    }
                  />
                ))}
              </div>
            </div>

            {!atBottom && (
              <button
                type="button"
                onClick={scrollToLatest}
                className="absolute bottom-4 left-1/2 flex -translate-x-1/2 items-center gap-1.5 rounded-full border border-line-strong bg-surface-2/95 px-3 py-1.5 text-[11.5px] font-medium text-ink shadow-xl backdrop-blur transition-all duration-200 hover:bg-surface-3 active:scale-95"
              >
                <ArrowDown className="h-3.5 w-3.5" />
                Latest
              </button>
            )}
          </div>

          {composer(isStreaming, isStopping)}
        </>
      ) : (
        <>
          <div className="scroll-stable min-h-0 flex-1 overflow-y-auto">
            <EmptyState
              agent={agent}
              isMock={isMock}
              onSuggestion={(prompt) => void onSend(prompt)}
            />
          </div>
          {composer(false, false)}
        </>
      )}

      {study?.open && <StudyPanel study={study} agent={agent} isMock={isMock} />}
    </main>
  );
}
