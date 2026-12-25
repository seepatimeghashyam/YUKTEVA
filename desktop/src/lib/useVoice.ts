import { useCallback, useEffect, useRef, useState } from 'react';
import {
  backend,
  type VoiceComponent,
  type VoiceInstallStatus,
  type VoiceStatus,
  type VoiceTranscription,
} from './backend';
import { toErrorMessage } from './format';
import {
  readAutoReadPreference,
  speechTextForSpeech,
  speechTruncatedNotice,
  voiceUnavailableMessage,
  writeAutoReadPreference,
} from './voice';

export type VoiceSpeechPhase = 'loading' | 'playing';

export interface VoiceSpeechState {
  messageId: string;
  phase: VoiceSpeechPhase;
}

export interface UseVoiceOptions {
  /** Voice is only queried once the runtime answers. */
  enabled: boolean;
  /** Changes when the runtime restarts so status is re-read. */
  resetKey: string | null;
}

export interface VoiceController {
  status: VoiceStatus | null;
  error: string | null;
  loading: boolean;
  install: VoiceInstallStatus | null;
  installing: boolean;
  autoRead: boolean;
  setAutoRead: (value: boolean) => void;
  refresh: () => Promise<void>;
  installModels: (component: VoiceComponent) => Promise<void>;
  transcribe: (pcm: ArrayBuffer) => Promise<VoiceTranscription>;
  speakMessage: (messageId: string, markdown: string) => Promise<void>;
  stopSpeaking: () => void;
  speech: VoiceSpeechState | null;
  speechError: string | null;
  speechNotice: string | null;
  clearSpeechError: () => void;
  clearSpeechNotice: () => void;
  canTranscribe: boolean;
  canSpeak: boolean;
}

const INSTALL_POLL_MS = 1200;

/**
 * Owns the local voice tier for the chat UI: runtime status, on-demand model
 * install, dictation and spoken replies. Every operation is delegated to the
 * backend adapter, so the browser preview stays an honest mock and the desktop
 * app talks to the local runtime through the Rust bridge.
 */
export function useVoice({ enabled, resetKey }: UseVoiceOptions): VoiceController {
  const [status, setStatus] = useState<VoiceStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [speech, setSpeech] = useState<VoiceSpeechState | null>(null);
  const [speechError, setSpeechError] = useState<string | null>(null);
  const [speechNotice, setSpeechNotice] = useState<string | null>(null);
  const [autoRead, setAutoReadState] = useState(() => readAutoReadPreference());

  const requestRef = useRef(0);
  const speechRequestRef = useRef(0);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const audioUrlRef = useRef<string | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      speechRequestRef.current += 1;
      const audio = audioRef.current;
      if (audio) {
        audio.onended = null;
        audio.onerror = null;
        audio.pause();
        audio.src = '';
      }
      if (audioUrlRef.current) {
        URL.revokeObjectURL(audioUrlRef.current);
        audioUrlRef.current = null;
      }
    };
  }, []);

  const stopSpeaking = useCallback(() => {
    speechRequestRef.current += 1;
    const audio = audioRef.current;
    audioRef.current = null;
    if (audio) {
      audio.onended = null;
      audio.onerror = null;
      audio.pause();
      audio.src = '';
    }
    if (audioUrlRef.current) {
      URL.revokeObjectURL(audioUrlRef.current);
      audioUrlRef.current = null;
    }
    setSpeech(null);
  }, []);

  const refresh = useCallback(async () => {
    if (!enabled) return;
    const requestId = ++requestRef.current;
    try {
      const next = await backend.voiceStatus();
      if (requestRef.current !== requestId || !mountedRef.current) return;
      setStatus(next);
      setError(null);
    } catch (cause) {
      if (requestRef.current !== requestId || !mountedRef.current) return;
      setError(toErrorMessage(cause));
    }
  }, [enabled]);

  useEffect(() => {
    if (!enabled) {
      requestRef.current += 1;
      setStatus(null);
      setError(null);
      return;
    }
    void refresh();
  }, [enabled, resetKey, refresh]);

  const installing = status?.install.active === true;
  useEffect(() => {
    if (!enabled || !installing) return;
    const timer = window.setInterval(() => {
      void refresh();
    }, INSTALL_POLL_MS);
    return () => window.clearInterval(timer);
  }, [enabled, installing, refresh]);

  const installModels = useCallback(async (component: VoiceComponent) => {
    setError(null);
    try {
      const next = await backend.voiceInstall(component);
      if (mountedRef.current) setStatus(next);
    } catch (cause) {
      if (mountedRef.current) setError(toErrorMessage(cause));
    }
  }, []);

  const transcribe = useCallback(
    async (pcm: ArrayBuffer): Promise<VoiceTranscription> => {
      if (!enabled) {
        throw new Error('Voice is not available until the local runtime is ready.');
      }
      if (status && !status.stt.available) {
        throw new Error(voiceUnavailableMessage(status, 'stt'));
      }
      return backend.voiceTranscribe(pcm);
    },
    [enabled, status],
  );

  const speakMessage = useCallback(
    async (messageId: string, markdown: string) => {
      const limit = status?.limits.max_text_chars ?? 4000;
      const { text, truncated } = speechTextForSpeech(markdown, limit);
      setSpeechNotice(null);
      if (!text) {
        setSpeechError('There is nothing to read aloud in this reply.');
        return;
      }
      if (status && !status.tts.available) {
        setSpeechError(voiceUnavailableMessage(status, 'tts'));
        return;
      }

      stopSpeaking();
      setSpeechError(null);
      if (truncated) setSpeechNotice(speechTruncatedNotice(limit));
      const requestId = ++speechRequestRef.current;
      setSpeech({ messageId, phase: 'loading' });

      let url: string | null = null;
      try {
        const spoken = await backend.voiceSpeak(text);
        if (speechRequestRef.current !== requestId || !mountedRef.current) return;

        url = URL.createObjectURL(spoken.blob);
        const audio = new Audio(url);
        audioRef.current = audio;
        audioUrlRef.current = url;

        const release = () => {
          audio.onended = null;
          audio.onerror = null;
          audio.pause();
          audio.src = '';
          if (audioUrlRef.current === url) {
            URL.revokeObjectURL(url as string);
            audioUrlRef.current = null;
          }
        };
        audio.onended = () => {
          release();
          if (mountedRef.current && speechRequestRef.current === requestId) {
            setSpeech(null);
          }
        };
        audio.onerror = () => {
          release();
          if (mountedRef.current && speechRequestRef.current === requestId) {
            setSpeech(null);
            setSpeechError('The reply audio could not be played.');
          }
        };

        setSpeech({ messageId, phase: 'playing' });
        try {
          await audio.play();
        } catch {
          release();
          if (mountedRef.current && speechRequestRef.current === requestId) {
            setSpeech(null);
            setSpeechError('The reply audio could not be played.');
          }
        }
      } catch (cause) {
        if (url) URL.revokeObjectURL(url);
        if (speechRequestRef.current !== requestId || !mountedRef.current) return;
        setSpeech(null);
        setSpeechError(toErrorMessage(cause));
      }
    },
    [status, stopSpeaking],
  );

  const setAutoRead = useCallback((value: boolean) => {
    setAutoReadState(value);
    writeAutoReadPreference(value);
  }, []);

  const clearSpeechError = useCallback(() => setSpeechError(null), []);
  const clearSpeechNotice = useCallback(() => setSpeechNotice(null), []);

  return {
    status,
    error,
    loading: enabled && status === null && error === null,
    install: status?.install ?? null,
    installing,
    autoRead,
    setAutoRead,
    refresh,
    installModels,
    transcribe,
    speakMessage,
    stopSpeaking,
    speech,
    speechError,
    speechNotice,
    clearSpeechError,
    clearSpeechNotice,
    canTranscribe: status?.stt.available === true,
    canSpeak: status?.tts.available === true,
  };
}
