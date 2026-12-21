import { describe, expect, it } from 'vitest';
import type { Message, WireEvent } from './backend';
import { applyWireEvent } from './chatEvents';

const TIMESTAMP = '2026-12-18T00:00:00Z';
const CREATED_AT = 1797552000;

function wire(
  type: string,
  data: Record<string, unknown>,
  turnId: string | null = 'turn-1',
): WireEvent {
  return {
    event_id: null,
    seq: null,
    conversation_id: 'conv-1',
    turn_id: turnId,
    type,
    timestamp: TIMESTAMP,
    data,
  };
}

function emptyAssistant(id = 'a-1', turnId?: string): Message {
  const message: Message = {
    id,
    role: 'assistant',
    content: '',
    status: 'streaming',
    attachments: [],
    created_at: CREATED_AT,
    toolCalls: [],
    approvals: [],
    statusText: null,
  };
  if (turnId) message.turnId = turnId;
  return message;
}

function userMessage(): Message {
  return {
    id: 'u-1',
    role: 'user',
    content: 'hello',
    status: 'done',
    attachments: [],
    created_at: CREATED_AT,
  };
}

describe('applyWireEvent', () => {
  it('streams deltas into an optimistic assistant message and completes authoritatively', () => {
    const start = [userMessage(), emptyAssistant()];
    const first = applyWireEvent(start, wire('message.delta', { message_id: 'a-1', text: 'Hel' }));
    const second = applyWireEvent(first, wire('message.delta', { message_id: 'a-1', text: 'lo' }));

    expect(second[1].content).toBe('Hello');
    expect(second[1].status).toBe('streaming');

    const done = applyWireEvent(
      second,
      wire('message.done', { message_id: 'a-1', reply: 'Hello, complete reply.' }),
    );
    expect(done[1].content).toBe('Hello, complete reply.');
    expect(done[1].status).toBe('done');
  });

  it('creates a streaming assistant placeholder when an event arrives before any local message', () => {
    const messages = applyWireEvent(
      [userMessage()],
      wire('message.delta', { message_id: 'a-live', text: 'Hi' }),
    );

    expect(messages).toHaveLength(2);
    expect(messages[1]).toMatchObject({
      id: 'a-live',
      role: 'assistant',
      content: 'Hi',
      status: 'streaming',
      turnId: 'turn-1',
      created_at: CREATED_AT,
    });
  });

  it('updates progress text and discovers the real message id through a turn-id placeholder', () => {
    const withTool = applyWireEvent(
      [userMessage()],
      wire('tool.call', { call_id: 'c-1', name: 'run_command', args: { command: 'dir' }, status: 'running' }),
    );
    expect(withTool[1].id).toBe('pending-turn-1');
    expect(withTool[1].toolCalls?.[0]).toMatchObject({ call_id: 'c-1', name: 'run_command' });

    const withStatus = applyWireEvent(
      withTool,
      wire('message.status', { message_id: 'a-real', text: 'Running tests…' }),
    );
    expect(withStatus[1].id).toBe('a-real');
    expect(withStatus[1].statusText).toBe('Running tests…');
    expect(withStatus[1].toolCalls?.[0].call_id).toBe('c-1');
    expect(withStatus).toHaveLength(2);
  });

  it('merges a turn-id placeholder into the optimistic assistant message', () => {
    const optimistic = [userMessage(), emptyAssistant('a-real')];
    const pending = applyWireEvent(
      optimistic,
      wire('tool.call', { call_id: 'c-1', name: 'read_file', args: { path: 'a.ts' }, status: 'running' }),
    );
    expect(pending).toHaveLength(3);

    const withDelta = applyWireEvent(
      pending,
      wire('message.delta', { message_id: 'a-real', text: 'Working' }),
    );
    expect(withDelta).toHaveLength(2);
    expect(withDelta[1]).toMatchObject({ id: 'a-real', turnId: 'turn-1', content: 'Working' });
    expect(withDelta[1].toolCalls?.[0].call_id).toBe('c-1');
  });

  it('tracks tool call and result activity by call id', () => {
    const called = applyWireEvent(
      [emptyAssistant('a-1', 'turn-1')],
      wire('tool.call', {
        call_id: 'c-1',
        name: 'run_command',
        args: { command: 'pytest -q' },
        status: 'running',
      }),
    );
    const finished = applyWireEvent(
      called,
      wire('tool.result', {
        call_id: 'c-1',
        name: 'run_command',
        status: 'ok',
        summary: '10 passed',
      }),
    );

    expect(finished[0].toolCalls).toEqual([
      {
        call_id: 'c-1',
        name: 'run_command',
        args: { command: 'pytest -q' },
        status: 'ok',
        summary: '10 passed',
      },
    ]);
  });

  it('adds approval requests and resolves them without reopening non-pending cards', () => {
    const requested = applyWireEvent(
      [emptyAssistant('a-1', 'turn-1')],
      wire('approval.request', {
        approval_id: 'ap-1',
        call_id: 'c-1',
        command: 'npm run build',
        risk: 'medium',
        expires_at: '2026-12-18T00:01:00Z',
      }),
    );
    expect(requested[0].approvals?.[0]).toMatchObject({
      approval_id: 'ap-1',
      status: 'pending',
      command: 'npm run build',
      risk: 'medium',
    });

    const allowed = applyWireEvent(
      requested,
      wire('approval.resolved', { approval_id: 'ap-1', decision: 'allow' }),
    );
    expect(allowed[0].approvals?.[0]).toMatchObject({ status: 'allow', submitting: false });

    const duplicateRequest = applyWireEvent(
      allowed,
      wire('approval.request', {
        approval_id: 'ap-1',
        call_id: 'c-1',
        command: 'npm run build',
        risk: 'high',
      }),
    );
    expect(duplicateRequest[0].approvals?.[0]).toMatchObject({
      status: 'allow',
      risk: 'medium',
    });
  });

  it('maps expired and cancelled approval decisions', () => {
    let messages = applyWireEvent(
      [emptyAssistant('a-1', 'turn-1')],
      wire('approval.request', {
        approval_id: 'ap-1',
        call_id: null,
        command: 'git push',
        risk: 'high',
        expires_at: null,
      }),
    );
    messages = applyWireEvent(
      messages,
      wire('approval.resolved', { approval_id: 'ap-1', decision: 'expired' }),
    );
    expect(messages[0].approvals?.[0].status).toBe('expired');

    messages = applyWireEvent(
      messages,
      wire('approval.request', {
        approval_id: 'ap-2',
        call_id: null,
        command: 'git push',
        risk: 'high',
        expires_at: null,
      }),
    );
    messages = applyWireEvent(
      messages,
      wire('approval.resolved', { approval_id: 'ap-2', decision: 'cancelled' }),
    );
    expect(messages[0].approvals?.[1].status).toBe('cancelled');
  });

  it('keeps partial text on cancel and cancels pending approvals', () => {
    let messages = applyWireEvent(
      [userMessage(), emptyAssistant()],
      wire('message.delta', { message_id: 'a-1', text: 'Partial' }),
    );
    messages = applyWireEvent(
      messages,
      wire('approval.request', {
        approval_id: 'ap-1',
        call_id: null,
        command: 'npm test',
        risk: 'medium',
        expires_at: null,
      }),
    );
    const stopped = applyWireEvent(
      messages,
      wire('turn.cancelled', { message_id: 'a-1', reason: 'user_cancelled' }),
    );

    expect(stopped[1].status).toBe('stopped');
    expect(stopped[1].content).toBe('Partial');
    expect(stopped[1].statusText).toBe('Stopped by user.');
    expect(stopped[1].approvals?.[0].status).toBe('cancelled');
  });

  it('reports an error without pretending the turn completed', () => {
    const failed = applyWireEvent(
      [userMessage(), emptyAssistant()],
      wire('message.error', { message_id: 'a-1', error: 'Ollama is not running', code: 'runtime_error' }),
    );
    expect(failed[1]).toMatchObject({
      status: 'error',
      content: '',
      error: 'Ollama is not running',
      statusText: null,
    });
  });

  it('keeps partial reply text when an error arrives mid-stream', () => {
    let messages = applyWireEvent(
      [userMessage(), emptyAssistant()],
      wire('message.delta', { message_id: 'a-1', text: 'Partial answer' }),
    );
    messages = applyWireEvent(
      messages,
      wire('message.error', {
        message_id: 'a-1',
        error: 'Connection lost',
        code: 'runtime_error',
      }),
    );
    expect(messages[1].status).toBe('error');
    expect(messages[1].content).toBe('Partial answer');
    expect(messages[1].error).toBe('Connection lost');
  });

  it('marks uncertain outcomes as errors and preserves partial content', () => {
    let messages = applyWireEvent(
      [userMessage(), emptyAssistant()],
      wire('message.delta', { message_id: 'a-1', text: 'Started a write.' }),
    );
    messages = applyWireEvent(
      messages,
      wire('turn.uncertain', { message_id: 'a-1', detail: 'disk write interrupted' }),
    );

    expect(messages[1].status).toBe('error');
    expect(messages[1].content).toBe('Started a write.');
    expect(messages[1].error).toContain('disk write interrupted');
  });

  it('ignores late deltas after a terminal state', () => {
    const done = applyWireEvent(
      [userMessage(), emptyAssistant()],
      wire('message.done', { message_id: 'a-1', reply: 'Final' }),
    );
    const late = applyWireEvent(
      done,
      wire('message.delta', { message_id: 'a-1', text: ' late' }),
    );
    expect(late[1].content).toBe('Final');
    expect(late[1].status).toBe('done');
  });

  it('attaches reported usage on message.done and leaves it absent when unreported', () => {
    const usage = {
      prompt_tokens: 6200,
      completion_tokens: 340,
      context_limit: 32768,
      remaining_tokens: 26568,
      percent: 18.9,
      estimated: false,
      model: 'qwen3.5-9b-text',
    };
    const done = applyWireEvent(
      [userMessage(), emptyAssistant()],
      wire('message.done', { message_id: 'a-1', reply: 'Final', usage }),
    );
    expect(done[1].usage).toEqual(usage);

    const legacyDone = applyWireEvent(
      [userMessage(), emptyAssistant()],
      wire('message.done', { message_id: 'a-1', reply: 'Final' }),
    );
    expect(legacyDone[1].usage).toBeUndefined();

    const invalidDone = applyWireEvent(
      [userMessage(), emptyAssistant()],
      wire('message.done', { message_id: 'a-1', reply: 'Final', usage: { percent: 50 } }),
    );
    expect(invalidDone[1].usage).toBeUndefined();
  });

  it('returns the same array reference for unrelated events', () => {
    const messages = [userMessage(), emptyAssistant()];
    expect(applyWireEvent(messages, wire('turn.start', { agent: 'parth' }))).toBe(messages);
    expect(
      applyWireEvent(messages, wire('session.info', { status: 'history_expired', message: 'x' })),
    ).toBe(messages);
  });
});
