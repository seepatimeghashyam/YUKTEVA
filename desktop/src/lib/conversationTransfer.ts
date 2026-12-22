import type { ConversationExportBundle } from './backend';

export const CONVERSATION_EXPORT_VERSION = 1;

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

export function conversationExportFileName(date = new Date()): string {
  const stamp = date.toISOString().slice(0, 10);
  return `yukteva-conversations-${stamp}.json`;
}

/**
 * Validate just enough of an imported file to give an honest, local error
 * before the runtime sees it. The runtime still performs full validation and
 * ignores tool calls/approvals/streaming state.
 */
export function parseConversationBundle(text: string): ConversationExportBundle {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new Error('That file is not valid JSON.');
  }
  if (!isRecord(parsed) || !Array.isArray(parsed.conversations)) {
    throw new Error('That file is not a YUKTEVA conversation export.');
  }
  if (parsed.conversations.length === 0) {
    throw new Error('That export contains no conversations.');
  }
  if (parsed.conversations.length > 200) {
    throw new Error('That export has too many conversations (maximum 200).');
  }
  for (const [index, entry] of parsed.conversations.entries()) {
    if (!isRecord(entry)) {
      throw new Error(`Conversation ${index + 1} in that file is not an object.`);
    }
    if (entry.agent !== 'parth' && entry.agent !== 'nala') {
      throw new Error(`Conversation ${index + 1} has an unknown agent.`);
    }
    if (entry.messages !== undefined && !Array.isArray(entry.messages)) {
      throw new Error(`Conversation ${index + 1} has an invalid message list.`);
    }
  }
  return {
    version:
      typeof parsed.version === 'number' && Number.isFinite(parsed.version)
        ? parsed.version
        : CONVERSATION_EXPORT_VERSION,
    ...(typeof parsed.exported_at === 'number' && Number.isFinite(parsed.exported_at)
      ? { exported_at: parsed.exported_at }
      : {}),
    conversations: parsed.conversations as ConversationExportBundle['conversations'],
  };
}

/** Download an export bundle without leaving an object URL behind. */
export function downloadConversationBundle(
  bundle: ConversationExportBundle,
  fileName = conversationExportFileName(),
): void {
  if (typeof document === 'undefined' || typeof URL.createObjectURL !== 'function') {
    throw new Error('File downloads are unavailable in this environment.');
  }
  const blob = new Blob([JSON.stringify(bundle, null, 2)], {
    type: 'application/json',
  });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = fileName;
  anchor.rel = 'noopener';
  anchor.style.display = 'none';
  document.body.appendChild(anchor);
  try {
    anchor.click();
  } finally {
    anchor.remove();
    window.setTimeout(() => {
      if (typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(url);
    }, 1000);
  }
}
