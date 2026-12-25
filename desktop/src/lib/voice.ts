import type { VoiceStatus } from './backend';

export const AUTO_READ_STORAGE_KEY = 'yukteva.voice.autoRead';

export interface SpeechText {
  text: string;
  truncated: boolean;
}

/**
 * Convert a Markdown reply into something worth speaking aloud and report
 * whether the runtime text limit cut it short.
 *
 * Code fences, tables, link targets and formatting markers are removed so the
 * local text-to-speech model reads prose instead of punctuation. The result is
 * capped at the runtime's text limit; when a reply is truncated we end on a
 * word boundary and add an ASCII ellipsis. Text at or below the limit is
 * returned unchanged with truncated=false.
 */
export function speechTextForSpeech(markdown: string, maxChars = 4000): SpeechText {
  let text = markdown.replace(/\r\n?/g, '\n');
  text = text.replace(/```[\s\S]*?```/g, ' ');
  text = text.replace(/~~~[\s\S]*?~~~/g, ' ');
  text = text.replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1');
  text = text.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1');
  text = text.replace(/<[^>]+>/g, ' ');
  text = text.replace(/^#{1,6}\s+/gm, '');
  text = text.replace(/^\s{0,3}>\s?/gm, '');
  text = text.replace(/^\s{0,3}(?:[-*+]|\d+[.)])\s+/gm, '');
  text = text.replace(/^\s*([-*_])\1{2,}\s*$/gm, ' ');
  text = text.replace(/^\s*\|.*\|\s*$/gm, ' ');
  text = text.replace(/`([^`]+)`/g, '$1');
  text = text.replace(/(\*\*|__)(.*?)\1/g, '$2');
  text = text.replace(/~~(.*?)~~/g, '$1');
  text = text.replace(/(\*|_)(.*?)\1/g, '$2');
  text = text.replace(/[ \t]+/g, ' ');
  text = text.replace(/\n{3,}/g, '\n\n');
  text = text.trim();

  const chars = Array.from(text);
  if (chars.length <= maxChars) return { text, truncated: false };
  const clipped = chars.slice(0, maxChars).join('');
  const lastSpace = clipped.search(/\s+\S*$/);
  const body = (lastSpace > 0 ? clipped.slice(0, lastSpace) : clipped).trimEnd();
  return { text: `${body} ...`, truncated: true };
}

/** Plain speech text (kept for callers that only need the spoken string). */
export function plainTextForSpeech(markdown: string, maxChars = 4000): string {
  return speechTextForSpeech(markdown, maxChars).text;
}

/** User-facing notice when a reply was cut off by the speech text limit. */
export function speechTruncatedNotice(maxChars: number): string {
  return `This reply is longer than the ${maxChars}-character speech limit; only the beginning was read aloud.`;
}

export function formatVoiceBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 MB';
  const mb = bytes / (1024 * 1024);
  if (mb >= 10) return `${Math.round(mb)} MB`;
  if (mb >= 1) return `${mb.toFixed(1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

/** Honest, user-facing reason why a voice action cannot run yet. */
export function voiceUnavailableMessage(
  status: VoiceStatus | null,
  component: 'stt' | 'tts',
): string {
  if (!status) {
    return 'Voice is still starting. Try again in a moment.';
  }
  if (!status.engine.available) {
    if (status.engine.reason === 'mock_preview') {
      return 'Voice is only available in the desktop app with the local runtime.';
    }
    const detail = status.engine.detail ?? status.engine.reason;
    return `The local speech engine is unavailable: ${detail}`;
  }
  const info = status[component];
  if (info.available) return '';
  if (!info.installed) {
    return component === 'stt'
      ? 'The speech-to-text model is not installed. Open Settings → Voice to download it.'
      : 'The text-to-speech model is not installed. Open Settings → Voice to download it.';
  }
  return `Voice is not ready yet (${info.reason}). Open Settings → Voice for details.`;
}

export function readAutoReadPreference(): boolean {
  try {
    return window.localStorage.getItem(AUTO_READ_STORAGE_KEY) === 'true';
  } catch {
    return false;
  }
}

export function writeAutoReadPreference(value: boolean): void {
  try {
    window.localStorage.setItem(AUTO_READ_STORAGE_KEY, value ? 'true' : 'false');
  } catch {
    // The preference still applies for this session.
  }
}
