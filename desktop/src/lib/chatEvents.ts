import { normalizeUsage } from './backend';
import type {
  ApprovalCard,
  ApprovalStatus,
  Message,
  ToolActivity,
  WireEvent,
} from './backend';

/** Unix seconds from the wire event timestamp, falling back to the local clock. */
export function wireEventSeconds(event: WireEvent): number {
  const parsed = Date.parse(event.timestamp);
  return Number.isFinite(parsed) ? Math.floor(parsed / 1000) : Math.floor(Date.now() / 1000);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function mergeByKey<T>(primary: T[], duplicate: T[], key: keyof T): T[] {
  if (duplicate.length === 0) return primary;
  const seen = new Set(primary.map((item) => String(item[key])));
  const merged = [...primary];
  for (const item of duplicate) {
    const id = String(item[key]);
    if (!seen.has(id)) {
      seen.add(id);
      merged.push(item);
    }
  }
  return merged;
}

function mergeAssistant(primary: Message, duplicate: Message): Message {
  const toolCalls = mergeByKey(primary.toolCalls ?? [], duplicate.toolCalls ?? [], 'call_id');
  const approvals = mergeByKey(primary.approvals ?? [], duplicate.approvals ?? [], 'approval_id');
  const merged: Message = {
    ...duplicate,
    ...primary,
    content: primary.content || duplicate.content,
    toolCalls,
    approvals,
    statusText: primary.statusText ?? duplicate.statusText ?? null,
  };
  const turnId = primary.turnId ?? duplicate.turnId;
  if (turnId) merged.turnId = turnId;
  const usage = primary.usage ?? duplicate.usage;
  if (usage) merged.usage = usage;
  return merged;
}

interface ResolvedAssistant {
  messages: Message[];
  index: number;
  message: Message;
}

function resolveAssistant(
  messages: Message[],
  messageId: string | null,
  turnId: string | null,
  timestamp: number,
): ResolvedAssistant {
  let working = messages;
  const idIndex = messageId ? working.findIndex((message) => message.id === messageId) : -1;

  if (idIndex >= 0) {
    const index = idIndex;
    let message = working[index];
    if (turnId) {
      const pendingIndex = working.findIndex(
        (candidate, candidateIndex) =>
          candidateIndex !== index &&
          candidate.role === 'assistant' &&
          candidate.turnId === turnId &&
          candidate.id.startsWith('pending-'),
      );
      if (pendingIndex >= 0) {
        const pending = working[pendingIndex];
        message = mergeAssistant(
          message.turnId === turnId ? message : { ...message, turnId },
          pending,
        );
        const insertAt = Math.min(index, pendingIndex);
        working = working.filter(
          (_, candidateIndex) => candidateIndex !== index && candidateIndex !== pendingIndex,
        );
        working.splice(insertAt, 0, message);
        return { messages: working, index: insertAt, message };
      }
      if (!message.turnId) {
        message = { ...message, turnId };
        working = working.map((candidate, candidateIndex) =>
          candidateIndex === index ? message : candidate,
        );
      }
    }
    return { messages: working, index, message };
  }

  if (turnId) {
    const turnIndex = working.findIndex(
      (candidate) => candidate.role === 'assistant' && candidate.turnId === turnId,
    );
    if (turnIndex >= 0) {
      const existing = working[turnIndex];
      if (messageId && existing.id !== messageId) {
        const renamed = { ...existing, id: messageId };
        working = working.map((candidate, candidateIndex) =>
          candidateIndex === turnIndex ? renamed : candidate,
        );
        return { messages: working, index: turnIndex, message: renamed };
      }
      return { messages: working, index: turnIndex, message: existing };
    }
  }

  const created: Message = {
    id: messageId ?? `pending-${turnId ?? 'turn'}`,
    role: 'assistant',
    content: '',
    status: 'streaming',
    attachments: [],
    created_at: timestamp,
    toolCalls: [],
    approvals: [],
    statusText: null,
  };
  if (turnId) created.turnId = turnId;
  return { messages: [...working, created], index: working.length, message: created };
}

function replaceMessage(messages: Message[], index: number, updated: Message): Message[] {
  if (updated === messages[index]) return messages;
  const next = messages.slice();
  next[index] = updated;
  return next;
}

function cancelPendingApprovals(approvals: ApprovalCard[] | undefined): ApprovalCard[] {
  const list = approvals ?? [];
  if (!list.some((approval) => approval.status === 'pending')) return list;
  return list.map((approval) =>
    approval.status === 'pending'
      ? { ...approval, status: 'cancelled' as const, submitting: false }
      : approval,
  );
}

function toApprovalStatus(decision: unknown): ApprovalStatus | null {
  if (decision === 'allow' || decision === 'deny' || decision === 'expired') return decision;
  if (decision === 'cancelled' || decision === 'canceled') return 'cancelled';
  return null;
}

/**
 * Pure reducer for one conversation's messages from a frozen v1 wire event.
 *
 * Returns the original array when the event changes nothing so React can keep
 * all untouched message objects (and their memoized markdown bodies) intact.
 */
export function applyWireEvent(messages: Message[], event: WireEvent): Message[] {
  const data = isRecord(event.data) ? event.data : {};
  const messageId = typeof data.message_id === 'string' && data.message_id ? data.message_id : null;
  const turnId = typeof event.turn_id === 'string' && event.turn_id ? event.turn_id : null;
  const timestamp = wireEventSeconds(event);

  switch (event.type) {
    case 'message.delta': {
      const target = resolveAssistant(messages, messageId, turnId, timestamp);
      const text = typeof data.text === 'string' ? data.text : '';
      if (!text || target.message.status !== 'streaming') return target.messages;
      const updated: Message = {
        ...target.message,
        content: target.message.content + text,
        status: 'streaming',
      };
      return replaceMessage(target.messages, target.index, updated);
    }

    case 'message.status': {
      const target = resolveAssistant(messages, messageId, turnId, timestamp);
      if (target.message.status !== 'streaming') return target.messages;
      const statusText =
        typeof data.text === 'string' && data.text.trim() ? data.text : null;
      if (target.message.statusText === statusText) return target.messages;
      const updated: Message = { ...target.message, statusText };
      return replaceMessage(target.messages, target.index, updated);
    }

    case 'message.done': {
      const target = resolveAssistant(messages, messageId, turnId, timestamp);
      const reply =
        typeof data.reply === 'string' ? data.reply : target.message.content;
      const { error: _previousError, ...base } = target.message;
      const updated: Message = {
        ...base,
        content: reply,
        status: 'done',
        statusText: null,
        approvals: cancelPendingApprovals(target.message.approvals),
      };
      const usage = normalizeUsage(data.usage);
      if (usage) updated.usage = usage;
      return replaceMessage(target.messages, target.index, updated);
    }

    case 'message.error': {
      const target = resolveAssistant(messages, messageId, turnId, timestamp);
      const errorText =
        typeof data.error === 'string'
          ? data.error
          : typeof data.detail === 'string'
            ? data.detail
            : 'The runtime reported an error.';
      const updated: Message = {
        ...target.message,
        error: errorText,
        status: 'error',
        statusText: null,
        approvals: cancelPendingApprovals(target.message.approvals),
      };
      return replaceMessage(target.messages, target.index, updated);
    }

    case 'turn.cancelled': {
      const target = resolveAssistant(messages, messageId, turnId, timestamp);
      const reason = typeof data.reason === 'string' ? data.reason : '';
      const updated: Message = {
        ...target.message,
        status: 'stopped',
        statusText:
          reason === 'user_cancelled'
            ? 'Stopped by user.'
            : 'Cancelled before finishing.',
        approvals: cancelPendingApprovals(target.message.approvals),
      };
      return replaceMessage(target.messages, target.index, updated);
    }

    case 'turn.uncertain': {
      const target = resolveAssistant(messages, messageId, turnId, timestamp);
      const detail =
        typeof data.detail === 'string' && data.detail
          ? data.detail
          : 'uncertain outcome';
      const warning = `Uncertain outcome: ${detail}. Review what happened before retrying.`;
      const updated: Message = {
        ...target.message,
        error: warning,
        status: 'error',
        statusText: null,
        approvals: cancelPendingApprovals(target.message.approvals),
      };
      return replaceMessage(target.messages, target.index, updated);
    }

    case 'tool.call': {
      const callId = typeof data.call_id === 'string' ? data.call_id : '';
      if (!callId) return messages;
      const target = resolveAssistant(messages, null, turnId, timestamp);
      const name = typeof data.name === 'string' ? data.name : '';
      const args = isRecord(data.args) ? data.args : {};
      const status =
        typeof data.status === 'string' && data.status ? data.status : 'running';
      const calls = target.message.toolCalls ?? [];
      const existing = calls.find((call) => call.call_id === callId);
      const toolCalls: ToolActivity[] = existing
        ? calls.map((call) =>
            call.call_id === callId
              ? { ...call, name: name || call.name, args, status }
              : call,
          )
        : [...calls, { call_id: callId, name, args, status, summary: null }];
      const updated: Message = { ...target.message, toolCalls };
      return replaceMessage(target.messages, target.index, updated);
    }

    case 'tool.result': {
      const callId = typeof data.call_id === 'string' ? data.call_id : '';
      if (!callId) return messages;
      const target = resolveAssistant(messages, null, turnId, timestamp);
      const name = typeof data.name === 'string' ? data.name : '';
      const status =
        typeof data.status === 'string' && data.status ? data.status : 'done';
      const summary =
        typeof data.summary === 'string' && data.summary ? data.summary : null;
      const calls = target.message.toolCalls ?? [];
      const existing = calls.find((call) => call.call_id === callId);
      const toolCalls: ToolActivity[] = existing
        ? calls.map((call) =>
            call.call_id === callId
              ? {
                  ...call,
                  name: name || call.name,
                  status,
                  summary: summary ?? call.summary,
                }
              : call,
          )
        : [...calls, { call_id: callId, name, args: {}, status, summary }];
      const updated: Message = { ...target.message, toolCalls };
      return replaceMessage(target.messages, target.index, updated);
    }

    case 'approval.request': {
      const approvalId =
        typeof data.approval_id === 'string' ? data.approval_id : '';
      if (!approvalId) return messages;
      const target = resolveAssistant(messages, null, turnId, timestamp);
      const command = typeof data.command === 'string' ? data.command : '';
      const risk = typeof data.risk === 'string' && data.risk ? data.risk : 'medium';
      const expiresAt =
        typeof data.expires_at === 'string' ? data.expires_at : null;
      const callId = typeof data.call_id === 'string' ? data.call_id : null;
      const approvals = target.message.approvals ?? [];
      const existing = approvals.find((approval) => approval.approval_id === approvalId);
      if (existing) {
        if (existing.status !== 'pending') return target.messages;
        const card: ApprovalCard = {
          ...existing,
          call_id: callId ?? existing.call_id,
          command,
          risk,
          expires_at: expiresAt ?? existing.expires_at,
        };
        const updated: Message = {
          ...target.message,
          approvals: approvals.map((approval) =>
            approval.approval_id === approvalId ? card : approval,
          ),
        };
        return replaceMessage(target.messages, target.index, updated);
      }
      const card: ApprovalCard = {
        approval_id: approvalId,
        call_id: callId,
        command,
        risk,
        expires_at: expiresAt,
        status: 'pending',
      };
      const updated: Message = {
        ...target.message,
        approvals: [...approvals, card],
      };
      return replaceMessage(target.messages, target.index, updated);
    }

    case 'approval.resolved': {
      const approvalId =
        typeof data.approval_id === 'string' ? data.approval_id : '';
      const status = toApprovalStatus(data.decision);
      if (!approvalId || !status) return messages;
      let changed = false;
      const next = messages.map((message) => {
        if (!message.approvals?.some((approval) => approval.approval_id === approvalId)) {
          return message;
        }
        changed = true;
        return {
          ...message,
          approvals: message.approvals.map((approval) => {
            if (approval.approval_id !== approvalId) return approval;
            const { error: _error, ...rest } = approval;
            return { ...rest, status, submitting: false };
          }),
        };
      });
      return changed ? next : messages;
    }

    default:
      return messages;
  }
}
