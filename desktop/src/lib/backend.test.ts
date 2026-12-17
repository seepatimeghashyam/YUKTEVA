import { afterEach, describe, expect, it, vi } from 'vitest';
import { backend, makeId } from './backend';

afterEach(() => {
  vi.useRealTimers();
});

describe('browser development adapter', () => {
  it('is clearly labeled as a browser mock', () => {
    expect(backend.kind).toBe('browser');
    expect(backend.transportLabel).toMatch(/mock|preview/i);
  });

  it('lists seeded conversations', async () => {
    const conversations = await backend.listConversations();
    expect(conversations.length).toBeGreaterThanOrEqual(2);
    expect(conversations.some((c) => c.agent === 'parth')).toBe(true);
    expect(conversations.some((c) => c.agent === 'nala')).toBe(true);
  });

  it('creates conversations and rejects messages to unknown ones', async () => {
    const created = await backend.createConversation('  ', 'nala');
    expect(created.title).toBe('New conversation');
    expect(created.agent).toBe('nala');
    await expect(
      backend.sendMessage({
        conversationId: 'missing-conversation',
        text: 'hello',
        userMessageId: makeId('u'),
        assistantMessageId: makeId('a'),
      }),
    ).rejects.toThrow('Conversation not found');
  });

  it('streams deltas and finishes with the full labeled mock reply', async () => {
    vi.useFakeTimers();
    const conversation = await backend.createConversation('New conversation', 'parth');
    const userMessageId = makeId('u');
    const assistantMessageId = makeId('a');

    const deltas: string[] = [];
    let doneReply: string | null = null;
    const offDelta = await backend.onDelta((event) => {
      if (event.messageId === assistantMessageId) deltas.push(event.text);
    });
    const offDone = await backend.onDone((event) => {
      if (event.messageId === assistantMessageId) doneReply = event.reply;
    });

    const first = await backend.sendMessage({
      conversationId: conversation.id,
      text: '  Explain the architecture  ',
      userMessageId,
      assistantMessageId,
    });
    expect(first.status).toBe('streaming');
    expect(first.content).toBe('');

    await vi.advanceTimersByTimeAsync(10_000);
    offDelta();
    offDone();

    expect(deltas.length).toBeGreaterThan(1);
    expect(doneReply).toContain('mock reply from PARTH');
    const [stored] = await backend.listConversations();
    const current = (await backend.listConversations()).find((c) => c.id === conversation.id);
    expect(current?.title).toBe('Explain the architecture');
    expect(current?.messages[0]?.content).toBe('Explain the architecture');
    expect(current?.messages[1]?.status).toBe('done');
    expect(current?.messages[1]?.content).toBe(doneReply);
    expect(stored).toBeDefined();
  });
});
