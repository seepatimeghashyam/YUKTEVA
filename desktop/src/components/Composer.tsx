import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { ArrowUp, Loader2, Square } from 'lucide-react';
import { AGENTS, type AgentId } from '../lib/agents';

interface ComposerProps {
  agent: AgentId;
  isStreaming: boolean;
  isStopping?: boolean;
  onSend: (text: string) => Promise<void> | void;
  onStop?: () => void;
  isMock?: boolean;
}

const MAX_TEXTAREA_HEIGHT = 168;

export function Composer({
  agent,
  isStreaming,
  isStopping = false,
  onSend,
  onStop,
  isMock = true,
}: ComposerProps) {
  const meta = AGENTS[agent];
  const isParth = agent === 'parth';
  const [value, setValue] = useState('');
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const lockRef = useRef(false);

  useEffect(() => {
    const element = textareaRef.current;
    if (!element) return;
    element.focus();
    element.style.height = 'auto';
    element.style.height = `${Math.min(element.scrollHeight, MAX_TEXTAREA_HEIGHT)}px`;
  }, []);

  const resize = (element: HTMLTextAreaElement) => {
    element.style.height = 'auto';
    element.style.height = `${Math.min(element.scrollHeight, MAX_TEXTAREA_HEIGHT)}px`;
  };

  const canSend = value.trim().length > 0 && !isStreaming;

  const submit = async () => {
    const text = value.trim();
    if (!text || isStreaming || lockRef.current) return;
    lockRef.current = true;

    setValue('');
    const element = textareaRef.current;
    if (element) {
      element.value = '';
      element.style.height = 'auto';
    }

    try {
      await onSend(text);
    } finally {
      lockRef.current = false;
      textareaRef.current?.focus();
    }
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void submit();
    }
  };

  const sendButtonClasses = canSend
    ? isParth
      ? 'bg-[#e2a355] text-[#17120a] shadow-[0_6px_18px_-6px_rgba(226,163,85,0.6)] hover:brightness-110 active:scale-95'
      : 'bg-[#58b8b1] text-[#04201e] shadow-[0_6px_18px_-6px_rgba(88,184,177,0.55)] hover:brightness-110 active:scale-95'
    : 'bg-surface-3 text-ink-3/70';

  const stopButtonClasses = isParth
    ? 'border-gold/40 bg-gold/10 text-gold hover:bg-gold/20 active:scale-95'
    : 'border-teal/40 bg-teal/10 text-teal hover:bg-teal/20 active:scale-95';

  return (
    <div className="shrink-0 px-6 pb-4 pt-1.5">
      <div className="mx-auto w-full max-w-[760px]">
        <div
          className={`composer-shell rounded-[22px] ${
            isParth ? 'composer-parth' : 'composer-nala'
          }`}
        >
          <textarea
            ref={textareaRef}
            value={value}
            onChange={(event) => {
              setValue(event.target.value);
              resize(event.target);
            }}
            onKeyDown={handleKeyDown}
            rows={1}
            placeholder={`Message ${meta.name}…`}
            aria-label={`Message ${meta.name}`}
            spellCheck
            className="block max-h-[168px] min-h-[52px] w-full resize-none bg-transparent px-4 pb-1 pt-3.5 text-[14px] leading-relaxed text-ink outline-none placeholder:text-ink-3/80"
          />

          <div className="flex items-center justify-between gap-3 px-3.5 pb-2.5 pt-0.5">
            <div className="flex min-w-0 items-center gap-2 pl-1 text-[11px] text-ink-3">
              {isStreaming ? (
                <>
                  <span className={`typing-dots scale-75 ${isParth ? 'text-gold' : 'text-teal'}`}>
                    <span />
                    <span />
                    <span />
                  </span>
                  <span className="truncate">
                    {meta.name} is {isStopping ? 'stopping…' : 'replying…'}
                  </span>
                </>
              ) : (
                <>
                  <span className="kbd">Enter</span>
                  <span className="hidden sm:inline">to send</span>
                  <span className="hidden text-line-strong sm:inline">·</span>
                  <span className="hidden sm:inline">Shift + Enter for a new line</span>
                </>
              )}
            </div>

            {isStreaming ? (
              <button
                type="button"
                onClick={onStop}
                disabled={isStopping || !onStop}
                aria-label={isStopping ? 'Stopping reply' : 'Stop reply'}
                title={isStopping ? 'Waiting for the runtime to stop…' : 'Stop reply'}
                className={`grid h-9 w-9 shrink-0 place-items-center rounded-full border transition-all duration-200 disabled:cursor-not-allowed disabled:opacity-60 ${stopButtonClasses}`}
              >
                {isStopping ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Square className="h-3.5 w-3.5 fill-current" />
                )}
              </button>
            ) : (
              <button
                type="button"
                onClick={() => void submit()}
                disabled={!canSend}
                aria-label={`Send message to ${meta.name}`}
                className={`grid h-9 w-9 shrink-0 place-items-center rounded-full transition-all duration-200 ${sendButtonClasses}`}
              >
                <ArrowUp className="h-[18px] w-[18px]" strokeWidth={2.4} />
              </button>
            )}
          </div>
        </div>

        <p className="mt-2 text-center text-[10.5px] text-ink-3/75">
          {isMock
            ? 'Browser preview mock — replies are simulated and never leave your machine.'
            : `Local runtime — ${meta.name} replies stream from this device.`}
        </p>
      </div>
    </div>
  );
}
