import { afterEach, describe, expect, it, vi } from 'vitest';
import { backend, makeId, normalizeMessage, normalizeUsage, type WireEvent } from './backend';

afterEach(() => {
  vi.useRealTimers();
});

describe('browser development adapter', () => {
  it('is clearly labeled as a browser mock', async () => {
    expect(backend.kind).toBe('browser');
    expect(backend.isMock).toBe(true);
    expect(backend.transportLabel).toMatch(/mock|preview/i);
    const health = await backend.health();
    expect(health.mock).toBe(true);
    expect(health.turns_available).toBe(true);
    expect(health.agents.parth.available).toBe(true);
    expect(health.agents.parth.model).toMatch(/simulated/i);
  });

  it('reports voice unavailable in the preview and never fakes audio', async () => {
    const voice = await backend.voiceStatus();
    expect(voice.engine.available).toBe(false);
    expect(voice.engine.reason).toBe('mock_preview');
    expect(voice.stt.available).toBe(false);
    expect(voice.tts.available).toBe(false);
    expect(voice.tier).toBe('lightweight');
    await expect(backend.voiceTranscribe(new ArrayBuffer(2))).rejects.toMatchObject({
      code: 'mock_preview',
    });
    await expect(backend.voiceSpeak('hello')).rejects.toMatchObject({ code: 'mock_preview' });
    await expect(backend.voiceInstall('all')).rejects.toMatchObject({ code: 'mock_preview' });
  });

  it('lists seeded conversations and loads messages separately', async () => {
    const conversations = await backend.listConversations();
    expect(conversations.length).toBeGreaterThanOrEqual(2);
    expect(conversations.some((c) => c.agent === 'parth')).toBe(true);
    expect(conversations.some((c) => c.agent === 'nala')).toBe(true);

    const page = await backend.listMessages('conv-browser-arch');
    expect(page.conversation_id).toBe('conv-browser-arch');
    expect(page.messages.length).toBeGreaterThanOrEqual(2);
    expect(page.last_event_id).toBeNull();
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

  it('streams wire events through onEvent and finishes with the full labeled mock reply', async () => {
    vi.useFakeTimers();
    const conversation = await backend.createConversation('New conversation', 'parth');
    const userMessageId = makeId('u');
    const assistantMessageId = makeId('a');

    const events: WireEvent[] = [];
    const off = await backend.onEvent((event) => {
      if (event.type === 'wire') events.push(event.event);
    });

    const first = await backend.sendMessage({
      conversationId: conversation.id,
      text: '  Explain the architecture  ',
      userMessageId,
      assistantMessageId,
    });
    expect(first.accepted).toBe(true);
    expect(first.turn_id).toBeDefined();
    expect(first.assistant_message_id).toBe(assistantMessageId);

    await vi.advanceTimersByTimeAsync(10_000);
    off();

    expect(events[0]?.type).toBe('turn.start');
    const deltas = events.filter((event) => event.type === 'message.delta');
    expect(deltas.length).toBeGreaterThan(1);
    expect(
      deltas.every(
        (event) =>
          event.data.message_id === assistantMessageId && typeof event.data.text === 'string',
      ),
    ).toBe(true);
    const done = events.find((event) => event.type === 'message.done');
    expect(done?.data.message_id).toBe(assistantMessageId);
    expect(done?.data.reply).toContain('mock reply from PARTH');
    const doneUsage = done?.data.usage as Record<string, unknown> | undefined;
    expect(doneUsage?.estimated).toBe(true);
    expect(doneUsage?.context_limit).toBe(32768);
    expect(doneUsage?.model).toMatch(/simulated/i);
    expect(doneUsage?.prompt_tokens).toBeGreaterThan(0);
    expect(doneUsage?.remaining_tokens).toBe(
      32768 - (doneUsage?.prompt_tokens as number),
    );

    const current = (await backend.listConversations()).find((c) => c.id === conversation.id);
    expect(current?.title).toBe('Explain the architecture');
    expect(current?.messages[0]?.content).toBe('Explain the architecture');
    expect(current?.messages[1]?.status).toBe('done');
    expect(current?.messages[1]?.content).toBe(done?.data.reply);
    expect(current?.messages[1]?.usage).toMatchObject({
      context_limit: 32768,
      estimated: true,
    });
  });

  it('deletes a conversation and stops its active mock turn', async () => {
    vi.useFakeTimers();
    const conversation = await backend.createConversation('Delete me', 'parth');
    const events: WireEvent[] = [];
    const off = await backend.onEvent((event) => {
      if (event.type === 'wire') events.push(event.event);
    });
    await backend.sendMessage({
      conversationId: conversation.id,
      text: 'Hello',
      userMessageId: makeId('u'),
      assistantMessageId: makeId('a'),
    });
    await backend.deleteConversation(conversation.id);
    await vi.advanceTimersByTimeAsync(10_000);
    off();

    expect(events.some((event) => event.type === 'message.done')).toBe(false);
    expect((await backend.listConversations()).some((c) => c.id === conversation.id)).toBe(false);
    await expect(backend.deleteConversation(conversation.id)).rejects.toMatchObject({
      code: 'conversation_not_found',
    });
  });

  it('keeps parity features honest in the browser preview', async () => {
    await expect(backend.uploadAttachment('photo.png', 'aGk=')).rejects.toMatchObject({
      code: 'mock_preview',
    });
    await expect(backend.getAttachment('img-1')).rejects.toMatchObject({
      code: 'mock_preview',
    });
    const study = await backend.studyState();
    expect(study.subjects).toEqual([]);
    expect(study.active).toBeNull();
    expect(study.status).toMatch(/desktop app/i);
    await expect(backend.studyAction('start', { path: 'notes' })).rejects.toMatchObject({
      code: 'mock_preview',
    });

    const models = await backend.listModels();
    expect(models.models).toEqual([]);
    expect(models.current).toMatch(/simulated/i);
    await expect(backend.setModel('qwen')).rejects.toMatchObject({ code: 'mock_preview' });
    const unloaded = await backend.unloadModel();
    expect(unloaded.message).toMatch(/nothing to unload/i);

    const initial = await backend.getSettings();
    expect(initial.tools).toBe(true);
    const updated = await backend.updateSettings({ tools: false, think: true });
    expect(updated).toMatchObject({ tools: false, think: true });
    expect(await backend.getSettings()).toMatchObject({ tools: false, think: true });
    await backend.updateSettings({ tools: true, think: false });
  });

  it('keeps mock image messages labeled and never claims to see the image', async () => {
    vi.useFakeTimers();
    const conversation = await backend.createConversation('New conversation', 'parth');
    const attachment = { id: 'img-mock', kind: 'image', name: 'photo.png' };
    await backend.sendMessage({
      conversationId: conversation.id,
      text: '',
      userMessageId: makeId('u'),
      assistantMessageId: makeId('a'),
      attachments: [attachment],
    });
    await vi.advanceTimersByTimeAsync(10_000);
    const stored = (await backend.listConversations()).find((c) => c.id === conversation.id);
    expect(stored?.messages[0]?.attachments).toEqual([attachment]);
    expect(stored?.title).toBe('Image: photo.png');
    expect(stored?.messages[1]?.content).toMatch(/not uploaded or read in the browser preview mock/i);
  });

  it('cancels an active mock turn and emits turn.cancelled instead of done', async () => {
    vi.useFakeTimers();
    const conversation = await backend.createConversation('Cancel me', 'nala');
    const userMessageId = makeId('u');
    const assistantMessageId = makeId('a');
    const events: WireEvent[] = [];
    const off = await backend.onEvent((event) => {
      if (event.type === 'wire') events.push(event.event);
    });

    const accepted = await backend.sendMessage({
      conversationId: conversation.id,
      text: 'Write a long answer',
      userMessageId,
      assistantMessageId,
    });
    await vi.advanceTimersByTimeAsync(300);
    await backend.cancelTurn(accepted.turn_id);
    await vi.advanceTimersByTimeAsync(10_000);
    off();

    expect(events.some((event) => event.type === 'turn.cancelled')).toBe(true);
    expect(events.some((event) => event.type === 'message.done')).toBe(false);
    const page = await backend.listMessages(conversation.id);
    expect(page.messages[1]?.status).toBe('stopped');
  });
});

describe('normalizeMessage history fidelity', () => {
  it('hydrates persisted tool calls, approvals, status and turn id', () => {
    const message = normalizeMessage({
      id: 'a-1',
      role: 'assistant',
      content: 'Partial',
      status: 'error',
      error: 'boom',
      status_text: 'reading file',
      turn_id: 'turn-1',
      attachments: [],
      created_at: 100,
      tool_calls: [
        {
          call_id: 'call-1',
          name: 'read_file',
          args: { path: 'a.ts' },
          status: 'running',
          summary: null,
        },
      ],
      approvals: [
        {
          approval_id: 'app-1',
          call_id: 'call-1',
          command: 'rm -rf build',
          risk: 'high',
          expires_at: '2026-12-18T00:01:00Z',
          status: 'deny',
        },
      ],
    });
    expect(message).toMatchObject({
      status: 'error',
      content: 'Partial',
      error: 'boom',
      statusText: 'reading file',
      turnId: 'turn-1',
    });
    expect(message.toolCalls).toEqual([
      {
        call_id: 'call-1',
        name: 'read_file',
        args: { path: 'a.ts' },
        status: 'running',
        summary: null,
      },
    ]);
    expect(message.approvals).toEqual([
      {
        approval_id: 'app-1',
        call_id: 'call-1',
        command: 'rm -rf build',
        risk: 'high',
        expires_at: '2026-12-18T00:01:00Z',
        status: 'deny',
      },
    ]);
  });

  it('hydrates persisted usage and rejects malformed usage honestly', () => {
    expect(
      normalizeUsage({
        prompt_tokens: 6200,
        completion_tokens: 340,
        context_limit: 32768,
        remaining_tokens: 26568,
        percent: 18.9,
        estimated: false,
        model: 'qwen3.5-9b-text',
      }),
    ).toEqual({
      prompt_tokens: 6200,
      completion_tokens: 340,
      context_limit: 32768,
      remaining_tokens: 26568,
      percent: 18.9,
      estimated: false,
      model: 'qwen3.5-9b-text',
    });
    expect(normalizeUsage({ prompt_tokens: 10 })).toBeNull();
    expect(normalizeUsage(null)).toBeNull();
    expect(normalizeUsage([])).toBeNull();
    expect(
      normalizeUsage({
        prompt_tokens: 100,
        context_limit: 1000,
      }),
    ).toMatchObject({
      completion_tokens: 0,
      remaining_tokens: 900,
      percent: 10,
      estimated: false,
    });

    const message = normalizeMessage({
      id: 'a-9',
      role: 'assistant',
      content: 'Hi',
      status: 'done',
      usage: {
        prompt_tokens: 6200,
        completion_tokens: 340,
        context_limit: 32768,
        remaining_tokens: 26568,
        percent: 18.9,
        estimated: false,
        model: 'qwen3.5-9b-text',
      },
    });
    expect(message.usage?.prompt_tokens).toBe(6200);
    expect(message.usage?.context_limit).toBe(32768);

    const noUsage = normalizeMessage({
      id: 'a-10',
      role: 'assistant',
      content: 'Hi',
      status: 'done',
      usage: { bogus: true },
    });
    expect(noUsage.usage).toBeUndefined();
  });

  it('converts legacy error/stopped records without losing detail', () => {
    const legacyCancel = normalizeMessage({
      id: 'a-2',
      role: 'assistant',
      content: 'Stopped by user.',
      status: 'error',
    });
    expect(legacyCancel).toMatchObject({
      status: 'stopped',
      content: '',
      statusText: 'Stopped by user.',
    });

    const legacyError = normalizeMessage({
      id: 'a-3',
      role: 'assistant',
      content: 'Ollama is not running',
      status: 'error',
    });
    expect(legacyError).toMatchObject({
      status: 'error',
      content: '',
      error: 'Ollama is not running',
    });
  });
});
