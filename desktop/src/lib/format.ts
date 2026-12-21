import type { Conversation, Message } from './backend';

export function relativeTime(seconds: number, nowMs = Date.now()): string {
  const now = Math.floor(nowMs / 1000);
  const diff = Math.max(0, now - seconds);
  if (diff < 45) return 'now';
  if (diff < 3600) return `${Math.round(diff / 60)}m`;
  if (diff < 86_400) return `${Math.round(diff / 3600)}h`;
  if (diff < 172_800) return 'Yesterday';
  if (diff < 604_800) return `${Math.round(diff / 86_400)}d`;

  const date = new Date(seconds * 1000);
  const sameYear = date.getFullYear() === new Date(nowMs).getFullYear();
  return date.toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
    ...(sameYear ? {} : { year: 'numeric' }),
  });
}

export function formatClockTime(seconds: number): string {
  return new Date(seconds * 1000).toLocaleTimeString(undefined, {
    hour: 'numeric',
    minute: '2-digit',
  });
}

export function deriveTitle(text: string): string {
  const firstLine =
    text
      .split('\n')
      .map((line) => line.trim())
      .find((line) => line.length > 0) ?? 'New conversation';
  const chars = Array.from(firstLine);
  return chars.length > 48 ? `${chars.slice(0, 48).join('').trimEnd()}…` : firstLine;
}

/** A plain-text preview for the conversation list, stripped of markdown noise. */
export function conversationPreview(conversation: Conversation): string {
  const last = [...conversation.messages].reverse().find((m) => m.content.trim().length > 0);
  if (last) return stripMarkdown(last.content).slice(0, 96) || 'No messages yet';
  // The runtime list endpoint returns metadata only (message bodies load
  // lazily), so fall back to the server-provided preview for unopened chats.
  if (conversation.preview && conversation.preview.trim()) {
    return stripMarkdown(conversation.preview).slice(0, 96) || 'No messages yet';
  }
  return 'No messages yet';
}

function stripMarkdown(source: string): string {
  return source
    .replace(/```[\s\S]*?```/g, ' code ')
    .replace(/`([^`]*)`/g, '$1')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, '')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/^\s*>\s?/gm, '')
    .replace(/^\s*[-*+]\s+/gm, '')
    .replace(/^\s*\d+[.)]\s+/gm, '')
    .replace(/[*_~]{1,3}/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

/** Compact token count for tight UI, e.g. 999, 6.2k, 33k, 1.2M. */
export function formatTokenCount(tokens: number): string {
  const value = Math.max(0, Number.isFinite(tokens) ? tokens : 0);
  if (value < 1000) return String(Math.round(value));
  if (value < 1_000_000) {
    const thousands = value / 1000;
    const digits = thousands < 100 ? 1 : 0;
    return `${thousands.toFixed(digits).replace(/\.0$/, '')}k`;
  }
  const millions = value / 1_000_000;
  return `${millions.toFixed(millions < 100 ? 1 : 0).replace(/\.0$/, '')}M`;
}

export function lastMessage(conversation: Conversation): Message | undefined {
  return conversation.messages[conversation.messages.length - 1];
}

export function toErrorMessage(error: unknown): string {
  if (typeof error === 'string') return error;
  if (error instanceof Error) return error.message;
  if (error && typeof error === 'object' && 'message' in error) {
    const message = (error as { message?: unknown }).message;
    if (typeof message === 'string') return message;
  }
  return 'Unknown error';
}
