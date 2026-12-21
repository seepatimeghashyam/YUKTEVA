import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { AlertTriangle, ArrowUp, Loader2, Mic, Square, X } from 'lucide-react';
import { AGENTS, type AgentId } from '../lib/agents';
import type { VoiceStatus, VoiceTranscription } from '../lib/backend';
import { toErrorMessage } from '../lib/format';
import { voiceUnavailableMessage } from '../lib/voice';
import {
  isVoiceCaptureSupported,
  MAX_RECORD_SECONDS,
  pcm16DurationSeconds,
  VoiceRecorder,
} from '../lib/voiceCapture';

interface ComposerProps {
  agent: AgentId;
  isStreaming: boolean;
  isStopping?: boolean;
  onSend: (text: string) => Promise<void> | void;
  onStop?: () => void;
  isMock?: boolean;
  voiceStatus?: VoiceStatus | null;
  onTranscribe?: (pcm: ArrayBuffer) => Promise<VoiceTranscription>;
  onOpenVoiceSettings?: () => void;
}

const MAX_TEXTAREA_HEIGHT = 168;

function formatElapsed(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds));
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`;
}

export function Composer({
  agent,
  isStreaming,
  isStopping = false,
  onSend,
  onStop,
  isMock = true,
  voiceStatus = null,
  onTranscribe,
  onOpenVoiceSettings,
}: ComposerProps) {
  const meta = AGENTS[agent];
  const isParth = agent === 'parth';
  const [value, setValue] = useState('');
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const [voiceError, setVoiceError] = useState<string | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const lockRef = useRef(false);
  const recorderRef = useRef<VoiceRecorder | null>(null);
  const timerRef = useRef<number | null>(null);
  const stopRecordingRef = useRef<() => Promise<void>>(async () => {});

  useEffect(() => {
    const element = textareaRef.current;
    if (!element) return;
    element.focus();
    element.style.height = 'auto';
    element.style.height = `${Math.min(element.scrollHeight, MAX_TEXTAREA_HEIGHT)}px`;
  }, []);

  useEffect(
    () => () => {
      if (timerRef.current !== null) window.clearInterval(timerRef.current);
      recorderRef.current?.cancel();
      recorderRef.current = null;
    },
    [],
  );

  const resize = (element: HTMLTextAreaElement) => {
    element.style.height = 'auto';
    element.style.height = `${Math.min(element.scrollHeight, MAX_TEXTAREA_HEIGHT)}px`;
  };

  const canSend = value.trim().length > 0 && !isStreaming;

  const clearTimer = () => {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
  };

  const insertTranscript = (text: string) => {
    setValue((previous) => {
      const trimmed = previous.replace(/\s+$/, '');
      return trimmed ? `${trimmed} ${text}` : text;
    });
    window.setTimeout(() => {
      const element = textareaRef.current;
      if (!element) return;
      element.focus();
      resize(element);
    }, 0);
  };

  const stopRecording = async () => {
    const recorder = recorderRef.current;
    if (!recorder) return;
    recorderRef.current = null;
    clearTimer();
    setRecording(false);
    setElapsed(0);

    let pcm: ArrayBuffer;
    try {
      pcm = await recorder.stop();
    } catch (cause) {
      setVoiceError(toErrorMessage(cause));
      return;
    }
    if (pcm.byteLength === 0 || pcm16DurationSeconds(pcm.byteLength) < 0.35) {
      setVoiceError('That recording was too short. Tap the mic, speak, then stop.');
      return;
    }

    setTranscribing(true);
    try {
      const result = await onTranscribe?.(pcm);
      const text = (result?.text ?? '').trim();
      if (!text) {
        setVoiceError('No speech was detected. Try again a little closer to the mic.');
        return;
      }
      insertTranscript(text);
    } catch (cause) {
      setVoiceError(toErrorMessage(cause));
    } finally {
      setTranscribing(false);
    }
  };
  stopRecordingRef.current = stopRecording;

  const startRecording = async () => {
    if (isStreaming || transcribing || recording) return;
    setVoiceError(null);
    if (!onTranscribe) {
      setVoiceError('Voice input is not available in this view.');
      return;
    }
    if (!voiceStatus || !voiceStatus.stt.available) {
      setVoiceError(voiceUnavailableMessage(voiceStatus, 'stt'));
      return;
    }
    if (!isVoiceCaptureSupported()) {
      setVoiceError('Microphone capture is not supported in this environment.');
      return;
    }

    const recorder = new VoiceRecorder();
    recorderRef.current = recorder;
    try {
      await recorder.start();
    } catch (cause) {
      recorderRef.current = null;
      setVoiceError(toErrorMessage(cause));
      return;
    }
    setRecording(true);
    setElapsed(0);
    timerRef.current = window.setInterval(() => {
      const active = recorderRef.current;
      if (!active) return;
      const seconds = active.seconds;
      setElapsed(seconds);
      if (seconds >= MAX_RECORD_SECONDS) void stopRecordingRef.current();
    }, 200);
  };

  const cancelRecording = () => {
    const recorder = recorderRef.current;
    recorderRef.current = null;
    clearTimer();
    setRecording(false);
    setElapsed(0);
    recorder?.cancel();
  };

  const submit = async () => {
    const text = value.trim();
    if (!text || isStreaming || lockRef.current) return;
    lockRef.current = true;
    setVoiceError(null);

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

  const micTitle = recording
    ? 'Stop recording and transcribe'
    : voiceStatus?.stt.available
      ? 'Dictate a message'
      : 'Voice input needs the desktop app and the local speech model';

  return (
    <div className="shrink-0 px-6 pb-4 pt-1.5">
      <div className="mx-auto w-full max-w-[760px]">
        <div
          className={`composer-shell rounded-[22px] ${
            isParth ? 'composer-parth' : 'composer-nala'
          }`}
        >
          {voiceError && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-t-[21px] border-b border-danger/20 bg-danger/10 px-3.5 py-2 text-[11.5px] leading-snug text-danger"
            >
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span className="min-w-0 flex-1 break-words">{voiceError}</span>
              {onOpenVoiceSettings && (
                <button
                  type="button"
                  onClick={onOpenVoiceSettings}
                  className="shrink-0 rounded-md border border-danger/25 px-2 py-0.5 text-[10.5px] font-medium transition-colors hover:bg-danger/10"
                >
                  Voice settings
                </button>
              )}
              <button
                type="button"
                onClick={() => setVoiceError(null)}
                aria-label="Dismiss voice message"
                className="shrink-0 rounded-md p-0.5 transition-colors hover:bg-danger/10"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          )}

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
              ) : recording ? (
                <>
                  <span className="h-2 w-2 shrink-0 animate-pulse rounded-full bg-danger" />
                  <span className="truncate tabular-nums">Listening… {formatElapsed(elapsed)}</span>
                  <span className="hidden text-line-strong sm:inline">·</span>
                  <span className="hidden truncate sm:inline">stop to transcribe</span>
                </>
              ) : transcribing ? (
                <>
                  <Loader2 className="h-3 w-3 shrink-0 animate-spin" />
                  <span className="truncate">Transcribing on this device…</span>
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

            <div className="flex shrink-0 items-center gap-1.5">
              {!isStreaming &&
                (recording ? (
                  <>
                    <button
                      type="button"
                      onClick={cancelRecording}
                      aria-label="Cancel recording"
                      title="Cancel recording"
                      className="grid h-9 w-9 place-items-center rounded-full border border-line-strong bg-surface-2 text-ink-3 transition-colors duration-200 hover:text-ink active:scale-95"
                    >
                      <X className="h-4 w-4" />
                    </button>
                    <button
                      type="button"
                      onClick={() => void stopRecording()}
                      aria-label="Stop recording and transcribe"
                      title="Stop recording and transcribe"
                      className="grid h-9 w-9 place-items-center rounded-full border border-danger/40 bg-danger/10 text-danger transition-all duration-200 hover:bg-danger/20 active:scale-95"
                    >
                      <Square className="h-3.5 w-3.5 fill-current" />
                    </button>
                  </>
                ) : (
                  <button
                    type="button"
                    onClick={() => void startRecording()}
                    disabled={transcribing}
                    aria-label={micTitle}
                    title={micTitle}
                    className={`grid h-9 w-9 place-items-center rounded-full border transition-all duration-200 disabled:cursor-not-allowed ${
                      voiceStatus?.stt.available
                        ? isParth
                          ? 'border-gold/30 bg-gold/[0.08] text-gold hover:bg-gold/15 active:scale-95'
                          : 'border-teal/30 bg-teal/[0.08] text-teal hover:bg-teal/15 active:scale-95'
                        : 'border-line bg-surface-2 text-ink-3/70 hover:text-ink-2 active:scale-95'
                    }`}
                  >
                    {transcribing ? (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    ) : (
                      <Mic className="h-[17px] w-[17px]" />
                    )}
                  </button>
                ))}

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
        </div>

        <p className="mt-2 text-center text-[10.5px] text-ink-3/75">
          {isMock
            ? 'Browser preview mock — replies are simulated and never leave your machine.'
            : `Local runtime — ${meta.name} replies stream from this device. Voice stays on this device.`}
        </p>
      </div>
    </div>
  );
}
